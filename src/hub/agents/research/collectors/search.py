"""Web search with interchangeable backends.

* ``brave`` — Brave Search API (real web index; needs ``BRAVE_API_KEY``).
* ``tavily`` — Tavily search API built for agents (needs ``TAVILY_API_KEY``).
* ``ddgs``  — DuckDuckGo text + news (no key; links it cannot decode are dropped).
* ``wiki`` — Wikipedia search API (no key, reliable; questions only, added automatically).
* ``hn`` — Hacker News search API (no key; English technical articles and blog posts that
  developers shared; English questions only, added automatically).
* ``so`` — Stack Overflow search API (no key, 300 requests/day; programming questions and error
  messages only, also asked in Vietnamese: the technical words are searched; added automatically).
* ``rss``  — Google News RSS (query based, strong Vietnamese coverage).
* ``vnrss`` — direct RSS feeds from Vietnamese outlets (original URLs,
  reliable publication dates, no aggregator redirect).

The API backends are used automatically, first, when their key is set. The search is
intent-aware: a question (``answer``) searches the web index first and skips the
news-only feeds; a news round-up keeps the news feeds.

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
from .sites import github_search_url

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)
BOT_USER_AGENT = "AgentHubResearch/1.0 (personal research assistant; python-requests)"
RSS_URL = "https://news.google.com/rss/search"
BRAVE_URL = "https://api.search.brave.com/res/v1/web/search"
TAVILY_URL = "https://api.tavily.com/search"
KNOWN_BACKENDS = {"brave", "tavily", "ddgs", "wiki", "hn", "so", "github", "rss", "vnrss"}
NEWS_ONLY_BACKENDS = {"rss", "vnrss"}
ANSWER_ONLY_BACKENDS = {"wiki", "hn", "so", "github"}
_OPEN_SOURCE = re.compile(r"\b(?:frameworks?|librar(?:y|ies)|sdks?|repos?|github|open[- ]source|packages?|starters?|boilerplates?|thư viện|mã nguồn mở)\b", re.I)
HN_URL = "https://hn.algolia.com/api/v1/search"
SO_URL = "https://api.stackexchange.com/2.3/search/advanced"
# Words that make a question a programming one (with code-like tokens: snake_case, f(), a.b, v2, ERR_X).
TECH_WORDS = frozenset("""
python pip conda venv pytest numpy pandas matplotlib torch pytorch tensorflow keras sklearn scikit opencv pygame
django flask fastapi pydantic sqlalchemy celery asyncio langchain langgraph jupyter notebook javascript typescript
node nodejs npm npx pnpm yarn vite webpack react nextjs vue angular svelte tailwind css html dom json yaml regex
java kotlin gradle maven spring golang rust cargo dotnet csharp php laravel ruby rails swift flutter dart android
sql mysql postgres postgresql sqlite mongodb redis docker kubernetes git github nginx linux bash powershell windows
api http https rest graphql websocket oauth jwt cors ssl exception traceback error stacktrace segfault compile
compiler build install import module package dependency library function class method decorator async await thread
gemini openai llm cuda gpu unicode utf encoding
""".split())
_CODE_TOKEN = re.compile(r"\w+\(\)|\w+_\w+|\w+\.\w+|\b[A-Z]{2,}_[A-Z_]+\b|\b[a-z]+[A-Z]\w*|\bv?\d+\.\d+|\bv\d+\b")
_VI_CHARS = re.compile(r"[ăâđêôơưàảãáạằẳẵắặầẩẫấậèẻẽéẹềểễếệìỉĩíịòỏõóọồổỗốộờởỡớợùủũúụừửữứựỳỷỹýỵ]", re.I)


def is_vietnamese(text: str) -> bool:
    return bool(_VI_CHARS.search(text or ""))


def unwrap_result_url(href: str) -> str:
    """Absolute result URL, or "" when a search engine returned a link that cannot be decoded.

    Bing wraps results as ``/ck/a?...&u=a1<base64>``; newer engines return relative ``/go/v1/<token>``
    links that only work inside a browser session (dropped: fetching them would fail anyway).
    """
    import base64
    from urllib.parse import parse_qs

    href = (href or "").strip()
    if "/ck/a" in href:
        token = (parse_qs(urlparse(href).query).get("u") or [""])[0]
        if token.startswith("a1"):
            try:
                return base64.urlsafe_b64decode(token[2:] + "=" * (-len(token[2:]) % 4)).decode("utf-8")
            except (ValueError, UnicodeDecodeError):
                return ""
    if "duckduckgo.com/l/" in href:
        from urllib.parse import unquote

        target = (parse_qs(urlparse(href).query).get("uddg") or [""])[0]
        return unquote(target) if target.startswith("http") else ""
    return href if href.startswith(("http://", "https://")) else ""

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


def _http_json(method: str, url: str, *, params: dict | None = None, headers: dict | None = None,
               body: dict | None = None, timeout: int = 15) -> dict:
    try:
        import requests
    except ImportError as exc:
        raise RuntimeError("Thiếu requests. Cài bằng: pip install -e '.[research]'") from exc
    response = requests.request(method, url, params=params, json=body, timeout=timeout,
                                headers={"User-Agent": USER_AGENT, "Accept": "application/json",
                                         **(headers or {})})
    response.raise_for_status()
    data = response.json()
    return data if isinstance(data, dict) else {}


def _timelimit(recency_days: int | None, letters: tuple[str, str, str, str]) -> str | None:
    """Map a recency window to a backend's day/week/month/year code (None = any time)."""
    if not recency_days or recency_days <= 0:
        return None
    for limit, code in zip((1, 7, 31, 366), letters):
        if recency_days <= limit:
            return code
    return None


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


def looks_technical(query: str) -> bool:
    words = set(re.findall(r"[a-z0-9#+]+", (query or "").casefold()))
    return bool(words & TECH_WORDS) or bool(_CODE_TOKEN.search(query or ""))


def english_terms(query: str) -> str:
    """The searchable part of a mixed question: 'pydantic v2 thay dict() bằng gì' -> 'pydantic v2 dict'.
    Vietnamese words (accented, or the common unaccented ones) are dropped."""
    kept = []
    for token in re.findall(r"[\w.#+-]+", query or ""):
        word = token.strip(".-").replace("()", "")
        if not word or _VI_CHARS.search(word) or not word.isascii():
            continue
        if word.casefold() in _VI_ASCII_WORDS or len(word) < 2 and not word.isdigit():
            continue
        kept.append(word)
    return " ".join(dict.fromkeys(kept))


_VI_ASCII_WORDS = frozenset("""
thay cho cach lam sao nao the khi dung loi sua voi hay chay tim xem nhu con viet them bao nen mot cac nhung toi
ban minh duoc khong co la va o tu de ma thi sau truoc gi giup di nhe nha a oi vay roi luon chua bi khi nay kia
hoi ve tai trong ngoai len xuong ra vao cung con nua moi het
""".split())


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
    """A feed item matches when it shares enough of the query's words: one of 1-2 words, two of 3-4,
    half of longer queries (one shared word let unrelated stories answer technical questions)."""
    if not terms:
        return True
    words = set(_normalize_title(f"{row.get('title', '')} {row.get('snippet', '')}").split())
    needed = 1 if len(terms) <= 2 else 2 if len(terms) <= 4 else (len(terms) + 1) // 2
    return sum(term in words for term in set(terms)) >= needed


def _feed_publisher(feed_url: str) -> str:
    host = (urlparse(feed_url).hostname or "").lower()
    return host.removeprefix("www.")


def api_backends() -> list[str]:
    """Paid/keyed web search APIs that are configured, best first."""
    found = []
    if os.getenv("BRAVE_API_KEY", "").strip():
        found.append("brave")
    if os.getenv("TAVILY_API_KEY", "").strip():
        found.append("tavily")
    return found


class WebSearchClient:
    def __init__(self, max_results: int = 12, backends: list[str] | None = None,
                 region: str | None = None, rss_fetcher=None, feed_fetcher=None,
                 feed_urls: list[str] | None = None, feed_ttl: int | None = None,
                 json_fetcher=None):
        if backends is not None:
            configured = backends
        else:
            configured = [
                part.strip().lower()
                for part in os.getenv("HUB_RESEARCH_SEARCH_BACKENDS", "ddgs,rss,vnrss").split(",")
                if part.strip()
            ]
            configured = [b for b in api_backends() if b not in configured] + configured
            for name in ("wiki", "hn", "so", "github"):   # free, keyless APIs: on unless turned off
                flag = os.getenv(f"HUB_RESEARCH_{name.upper()}", "true").strip().lower()
                if name not in configured and flag not in {"0", "false", "no", "off"}:
                    configured.append(name)
        self.backends = [name for name in configured if name in KNOWN_BACKENDS] or ["ddgs"]
        self.json_fetcher = json_fetcher or _http_json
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
    def _search_ddgs(self, query: str, intent: str | None = None,
                     recency_days: int | None = None) -> list[dict]:
        try:
            from ddgs import DDGS
            from ddgs.exceptions import DDGSException
        except ImportError as exc:
            raise RuntimeError("Thiếu ddgs. Cài bằng: pip install -e '.[research]'") from exc

        rows: list[dict] = []
        # Questions want the web index (docs, references); news round-ups want the news index.
        kinds = ("text", "news") if intent == "answer" else ("news", "text")
        timelimit = _timelimit(recency_days, ("d", "w", "m", "y"))
        region = self._region(query)
        with DDGS() as client:
            for kind in kinds:
                if sum(1 for row in rows if unwrap_result_url(row.get("href") or row.get("url") or "")) >= 5:
                    break
                options = {"region": region, "max_results": self.max_results}
                if timelimit and (kind == "news" or intent != "answer"):
                    options["timelimit"] = timelimit
                try:
                    rows += list(getattr(client, kind)(query, **options) or [])
                except DDGSException:
                    continue
                except TypeError:              # older ddgs without timelimit
                    options.pop("timelimit", None)
                    try:
                        rows += list(getattr(client, kind)(query, **options) or [])
                    except DDGSException:
                        continue
        results = []
        undecodable = 0
        for row in rows:
            url = unwrap_result_url(row.get("href") or row.get("url") or "")
            if not url:
                undecodable += 1
                continue
            results.append({
                "url": url,
                "title": row.get("title") or url,
                "snippet": row.get("body") or row.get("snippet") or "",
                "published_at": row.get("date") or row.get("published") or None,
                "backend": "ddgs",
            })
        if undecodable and not results:
            self.errors.append(f"ddgs trả {undecodable} link không giải mã được (cập nhật: pip install -U ddgs, "
                               "hoặc đặt BRAVE_API_KEY / TAVILY_API_KEY để có kết quả web ổn định)")
        return results

    def _region(self, query: str) -> str:
        """``wt-wt`` (no region) breaks some ddgs engines: pick one from the question's language."""
        if self.region and self.region != "wt-wt":
            return self.region
        return "vn-vi" if is_vietnamese(query) else "us-en"

    def _search_hn(self, query: str, recency_days: int | None = None) -> list[dict]:
        """Hacker News (Algolia) stories: the articles, docs and benchmarks developers link to."""
        params = {"query": query, "tags": "story", "hitsPerPage": min(10, self.max_results)}
        if recency_days and recency_days > 0:
            params["numericFilters"] = f"created_at_i>{int(time.time()) - recency_days * 86400}"
        data = self.json_fetcher("GET", HN_URL, params=params, headers={"User-Agent": BOT_USER_AGENT})
        results = []
        for hit in data.get("hits") or []:
            url = hit.get("url")
            title = _clean_text(hit.get("title") or "")
            if not url or not title:
                continue
            results.append({
                "url": url,
                "title": title,
                "snippet": _clean_text(hit.get("story_text") or "")[:400] or title,
                "published_at": hit.get("created_at") or None,
                "backend": "hn",
            })
        return results

    def _search_so(self, query: str) -> list[dict]:
        """Stack Overflow questions for programming questions and error messages (titles + tags + votes)."""
        terms = english_terms(query)
        if not looks_technical(query) or len(terms.split()) < 1:
            return []
        data = self.json_fetcher("GET", SO_URL, params={
            "order": "desc", "sort": "relevance", "q": terms, "site": "stackoverflow",
            "pagesize": min(8, self.max_results), "filter": "default",
        }, headers={"User-Agent": BOT_USER_AGENT})
        import html
        results = []
        for item in data.get("items") or []:
            url, title = item.get("link"), html.unescape(str(item.get("title") or ""))
            if not url or not title or (item.get("score", 0) < 0 and not item.get("is_answered")):
                continue
            state = "đã có câu trả lời được chấp nhận" if item.get("accepted_answer_id") else (
                f"{item.get('answer_count', 0)} câu trả lời")
            created = item.get("creation_date")
            results.append({
                "url": url, "title": title,
                "snippet": f"{title} ({state}, {item.get('score', 0)} điểm; tags: {', '.join(item.get('tags') or [])})",
                "published_at": (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(created)) if created else None),
                "backend": "so",
            })
        return results

    def _search_github(self, query: str) -> list[dict]:
        """One page: GitHub's own list, most stars first. Only for questions about software to build with."""
        if not _OPEN_SOURCE.search(query) or not (url := github_search_url(english_terms(re.sub(r"\bsite:\S+", " ", query)))):
            return []
        words = english_terms(query)
        return [{"url": url, "title": f"GitHub: {words}, nhiều sao nhất", "snippet": f"Danh sách repo {words} trên GitHub kèm số sao", "published_at": None, "backend": "github"}]

    def _search_wiki(self, query: str) -> list[dict]:
        """Wikipedia search API: Vietnamese and/or English depending on the question."""
        languages = ["vi", "en"] if is_vietnamese(query) else ["en"]
        results: list[dict] = []
        for language in languages:
            # Wikimedia blocks clients that pretend to be a browser: announce an honest bot name.
            data = self.json_fetcher("GET", f"https://{language}.wikipedia.org/w/api.php", params={
                "action": "query", "list": "search", "srsearch": query, "srlimit": 4,
                "format": "json", "utf8": 1,
            }, headers={"User-Agent": BOT_USER_AGENT})
            for row in ((data.get("query") or {}).get("search") or []):
                title = str(row.get("title") or "").strip()
                if not title:
                    continue
                results.append({
                    "url": f"https://{language}.wikipedia.org/wiki/{title.replace(' ', '_')}",
                    "title": title,
                    "snippet": _clean_text(row.get("snippet") or "")[:400],
                    "published_at": None,
                    "backend": "wiki",
                })
        return results

    def _search_brave(self, query: str, intent: str | None = None,
                      recency_days: int | None = None) -> list[dict]:
        params = {"q": query, "count": min(20, self.max_results)}
        freshness = _timelimit(recency_days, ("pd", "pw", "pm", "py"))
        if freshness:
            params["freshness"] = freshness
        data = self.json_fetcher("GET", BRAVE_URL, params=params,
                                 headers={"X-Subscription-Token": os.getenv("BRAVE_API_KEY", "").strip()})
        results = []
        for section in ("news", "web"):
            for row in ((data.get(section) or {}).get("results") or []):
                url = row.get("url")
                if not url:
                    continue
                snippet = _clean_text(" ".join([row.get("description") or ""]
                                               + list(row.get("extra_snippets") or [])[:2]))
                results.append({
                    "url": url,
                    "title": _clean_text(row.get("title") or url),
                    "snippet": snippet[:700],
                    "published_at": row.get("page_age") or row.get("age") or None,
                    "backend": "brave",
                })
        return results

    def _search_tavily(self, query: str, intent: str | None = None,
                       recency_days: int | None = None) -> list[dict]:
        body = {"query": query, "max_results": min(20, self.max_results), "search_depth": "basic",
                "topic": "news" if intent == "digest" else "general"}
        time_range = _timelimit(recency_days, ("day", "week", "month", "year"))
        if time_range:
            body["time_range"] = time_range
        data = self.json_fetcher("POST", TAVILY_URL, body=body,
                                 headers={"Authorization": f"Bearer {os.getenv('TAVILY_API_KEY', '').strip()}"})
        results = []
        for row in data.get("results") or []:
            url = row.get("url")
            if not url:
                continue
            results.append({
                "url": url,
                "title": _clean_text(row.get("title") or url),
                "snippet": _clean_text(row.get("content") or "")[:700],
                "published_at": row.get("published_date") or None,
                "backend": "tavily",
            })
        return results

    def _search_rss(self, query: str, recency_days: int | None = None) -> list[dict]:
        # Google News understands "when:1d" / "when:7d": without it a query such as "AI" returns
        # months-old stories next to today's.
        window = f" when:{recency_days}d" if recency_days and 0 < recency_days <= 90 else ""
        params = {
            "q": query + window,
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
    def _run_backend(self, backend: str, query: str, intent: str | None,
                     recency_days: int | None) -> list[dict]:
        if backend == "ddgs":
            return self._search_ddgs(query, intent, recency_days)
        if backend == "brave":
            return self._search_brave(query, intent, recency_days)
        if backend == "tavily":
            return self._search_tavily(query, intent, recency_days)
        if backend == "wiki":
            # An encyclopedia cannot answer "today/this week" questions; it only adds noise there.
            fresh = recency_days is not None and 0 < recency_days < 365
            return [] if fresh else self._search_wiki(query)
        if backend == "hn":
            return [] if is_vietnamese(query) else self._search_hn(query, recency_days)
        if backend == "so":
            return self._search_so(query)
        if backend == "github":
            return self._search_github(query)
        if backend == "rss":
            return self._search_rss(query, recency_days)
        return self._search_vnrss(query)

    def search(self, query: str, intent: str | None = None,
               recency_days: int | None = None) -> list[dict]:
        self.errors = []
        rows: list[dict] = []
        if intent == "answer":
            # News feeds only help a question when the web index found (almost) nothing.
            primary = [b for b in self.backends if b not in NEWS_ONLY_BACKENDS]
            fallback = [b for b in self.backends if b in NEWS_ONLY_BACKENDS]
        else:
            primary = [b for b in self.backends if b not in ANSWER_ONLY_BACKENDS]
            fallback = []
        for backend in primary:
            try:
                rows += self._run_backend(backend, query, intent, recency_days)
            except Exception as exc:
                self.errors.append(f"Search backend {backend} lỗi: {type(exc).__name__}: {exc}")
        if len(_merge(rows)) < 3:
            for backend in fallback:
                try:
                    rows += self._run_backend(backend, query, intent, recency_days)
                except Exception as exc:
                    self.errors.append(f"Search backend {backend} lỗi: {type(exc).__name__}: {exc}")
        merged = _merge(rows)[: self.max_results * 2]
        for position, row in enumerate(merged):
            row["rank"] = position
        return merged
