"""Web search with interchangeable backends.

* ``ddgs``  — DuckDuckGo news + text.
* ``rss``  — Google News RSS (query based, strong Vietnamese coverage).
* ``vnrss`` — direct RSS feeds from Vietnamese outlets (original URLs,
  reliable publication dates, no aggregator redirect).

Results are merged by canonical URL only. The same story from several
publishers is intentionally kept: the pipeline clusters those rows before
fetching and uses publisher diversity as the "hotness" signal.
"""
from __future__ import annotations

import os
import re
import time
import unicodedata
from email.utils import parsedate_to_datetime
from urllib.parse import urlencode, urlparse

from ..processors.deduplicate import canonical_url
from ..ranking.engine import query_terms

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)
RSS_URL = "https://news.google.com/rss/search"

# Stable Vietnamese technology feeds. Override with HUB_RESEARCH_VN_FEEDS
# (comma-separated); set it to an empty string to disable this backend.
VN_FEEDS = (
    "https://vnexpress.net/rss/so-hoa.rss",
    "https://thanhnien.vn/rss/cong-nghe.rss",
    "https://vietnamnet.vn/rss/cong-nghe.rss",
)
FEED_TTL_SECONDS = 300

_TAG = re.compile(r"<[^>]+>")
_SPACES = re.compile(r"\s+")
_FEED_CACHE: dict[str, tuple[float, bytes]] = {}


def _normalize_title(title: str) -> str:
    folded = unicodedata.normalize("NFD", title or "")
    folded = "".join(ch for ch in folded if unicodedata.category(ch) != "Mn")
    return " ".join(re.findall(r"[\w]+", folded.casefold()))


def _clean_text(value: str) -> str:
    from html import unescape

    return _SPACES.sub(" ", unescape(_TAG.sub(" ", value or ""))).strip()


def _http_get(url: str, params: dict | None = None, timeout: int = 10) -> bytes:
    try:
        import requests
    except ImportError as exc:
        raise RuntimeError("Thiếu requests. Cài bằng: pip install -e '.[research]'") from exc
    target = f"{url}?{urlencode(params)}" if params else url
    response = requests.get(target, headers={"User-Agent": USER_AGENT}, timeout=timeout)
    response.raise_for_status()
    return response.content


def _fetch_rss(url: str, params: dict) -> bytes:
    return _http_get(url, params)


def _parse_rss(payload: bytes | str) -> list[dict]:
    """Parse a Google News / outlet RSS document into search rows."""
    import xml.etree.ElementTree as ET

    if isinstance(payload, str):
        payload = payload.encode("utf-8")
    try:
        root = ET.fromstring(payload)
    except ET.ParseError as exc:
        raise ValueError(f"RSS không hợp lệ: {exc}") from exc

    rows: list[dict] = []
    for item in root.iter("item"):
        link = (item.findtext("link") or "").strip()
        title = _clean_text(item.findtext("title") or "")
        if not link or not title:
            continue
        source_name = (item.findtext("source") or "").strip()
        source_url = ""
        for child in item:
            if child.tag == "source":
                source_url = child.attrib.get("url", "")
                break
        # Google News appends " - Publisher" to every headline.
        if source_name and title.endswith(f" - {source_name}"):
            title = title[: -(len(source_name) + 3)].rstrip()

        published = None
        raw_date = (item.findtext("pubDate") or "").strip()
        if raw_date:
            try:
                published = parsedate_to_datetime(raw_date).isoformat()
            except (TypeError, ValueError, OverflowError):
                published = None

        rows.append({
            "url": link,
            "title": title,
            "snippet": _clean_text(item.findtext("description") or "")[:500],
            "published_at": published,
            "publisher": source_name,
            "publisher_url": source_url,
        })
    return rows


def _merge(rows: list[dict]) -> list[dict]:
    """De-duplicate by canonical URL only, preserving cross-publisher copies."""
    output: list[dict] = []
    seen_urls: set[str] = set()
    for row in rows:
        url = canonical_url(row.get("url", ""))
        if not url or url in seen_urls:
            continue
        seen_urls.add(url)
        output.append({**row, "url": url})
    return output


def _matches_query(row: dict, terms: list[str]) -> bool:
    if not terms:
        return True
    words = set(_normalize_title(f"{row.get('title', '')} {row.get('snippet', '')}").split())
    return any(term in words for term in terms)


def _feed_publisher(feed_url: str) -> str:
    host = (urlparse(feed_url).hostname or "").lower()
    return host.removeprefix("www.")


class WebSearchClient:
    def __init__(self, max_results: int = 12, backends: list[str] | None = None,
                 region: str | None = None, rss_fetcher=None, feed_fetcher=None,
                 feed_urls: list[str] | None = None, feed_ttl: int | None = None):
        configured = backends if backends is not None else [
            part.strip().lower()
            for part in os.getenv("HUB_RESEARCH_SEARCH_BACKENDS", "ddgs,rss,vnrss").split(",")
            if part.strip()
        ]
        self.backends = [name for name in configured
                         if name in {"ddgs", "rss", "vnrss"}] or ["ddgs"]
        self.max_results = max_results
        self.region = region or os.getenv("HUB_RESEARCH_REGION", "wt-wt")
        self.rss_fetcher = rss_fetcher or _fetch_rss
        self.feed_fetcher = feed_fetcher or _http_get
        if feed_urls is None:
            raw = os.getenv("HUB_RESEARCH_VN_FEEDS")
            feed_urls = list(VN_FEEDS) if raw is None else [
                part.strip() for part in raw.split(",") if part.strip()
            ]
        self.feed_urls = feed_urls
        self.feed_ttl = (FEED_TTL_SECONDS if feed_ttl is None
                         else max(0, feed_ttl))
        self.errors: list[str] = []

    # -- backends ---------------------------------------------------------
    def _search_ddgs(self, query: str) -> list[dict]:
        try:
            from ddgs import DDGS
            from ddgs.exceptions import DDGSException
        except ImportError as exc:
            raise RuntimeError("Thiếu ddgs. Cài bằng: pip install -e '.[research]'") from exc

        rows: list[dict] = []
        with DDGS() as client:
            for kind in ("news", "text"):
                if len(rows) >= 5:
                    break
                try:
                    rows += list(getattr(client, kind)(
                        query, region=self.region, max_results=self.max_results) or [])
                except DDGSException:
                    continue
        results = []
        for row in rows:
            url = row.get("href") or row.get("url")
            if not url:
                continue
            results.append({
                "url": url,
                "title": row.get("title") or url,
                "snippet": row.get("body") or row.get("snippet") or "",
                "published_at": row.get("date") or row.get("published") or None,
                "backend": "ddgs",
            })
        return results

    def _search_rss(self, query: str) -> list[dict]:
        params = {
            "q": query,
            "hl": os.getenv("HUB_RESEARCH_RSS_HL", "vi"),
            "gl": os.getenv("HUB_RESEARCH_RSS_GL", "VN"),
            "ceid": os.getenv("HUB_RESEARCH_RSS_CEID", "VN:vi"),
        }
        rows = _parse_rss(self.rss_fetcher(RSS_URL, params))
        for row in rows:
            row["backend"] = "rss"
        return rows

    def _feed_bytes(self, feed_url: str) -> bytes:
        cached = _FEED_CACHE.get(feed_url)
        now = time.time()
        if cached and now - cached[0] < self.feed_ttl:
            return cached[1]
        payload = self.feed_fetcher(feed_url)
        if self.feed_ttl:
            _FEED_CACHE[feed_url] = (now, payload)
        return payload

    def _search_vnrss(self, query: str) -> list[dict]:
        terms = query_terms(query)
        rows: list[dict] = []
        for feed_url in self.feed_urls:
            try:
                parsed = _parse_rss(self._feed_bytes(feed_url))
            except Exception as exc:
                self.errors.append(
                    f"Nguồn {_feed_publisher(feed_url)} lỗi: {type(exc).__name__}")
                continue
            publisher = _feed_publisher(feed_url)
            for row in parsed:
                if not _matches_query(row, terms):
                    continue
                rows.append({
                    **row,
                    "publisher": row.get("publisher") or publisher,
                    "publisher_url": row.get("publisher_url") or f"https://{publisher}",
                    "backend": "vnrss",
                })
        return rows

    # -- public -----------------------------------------------------------
    def search(self, query: str) -> list[dict]:
        self.errors = []
        rows: list[dict] = []
        for backend in self.backends:
            try:
                if backend == "ddgs":
                    rows += self._search_ddgs(query)
                elif backend == "rss":
                    rows += self._search_rss(query)
                else:
                    rows += self._search_vnrss(query)
            except Exception as exc:
                self.errors.append(f"Search backend {backend} lỗi: {type(exc).__name__}: {exc}")
        merged = _merge(rows)[: self.max_results]
        for position, row in enumerate(merged):
            row["rank"] = position
        return merged
