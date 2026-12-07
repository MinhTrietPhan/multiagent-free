"""Research pipeline: plan → search → cluster → fetch → rank → stop → summarize.

The LLM is used at most twice per run (plan and summary); simple digest requests are
planned by Python, so they cost a single request. ``deep`` runs (``/research deep ...``)
force an LLM plan and add one gap-check call after the first fetch round: at most 3.
Every loop decision between them is deterministic and bounded by explicit budgets, so
a bad plan or a flaky network can only make research narrower — never endless or expensive.

Pages (24h) and search results (30 min) are cached on disk, so re-running a question does
not hit publishers again.

Candidates are grouped into *stories* before fetching: a story covered by
several independent publishers is the honest proxy for "hot", and one round
fetches one representative per story instead of five copies.
"""
from __future__ import annotations

import os
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

from ..collectors.fetch import fetch_article_meta
from ..collectors.search import WebSearchClient
from ..processors.deduplicate import (
    canonical_url,
    content_fingerprint,
    deduplicate,
    same_story,
)
from ..processors.source_quality import is_aggregator
from ..processors.stories import (
    is_listing_row,
    publisher_host,
    rank_stories,
    representative_rows,
)
from ..processors.synthesize import ArticleSummarizer, SummaryItem
from ..ranking.engine import coverage, query_terms, rank_articles, tokens
from ..reporting.formatter import format_report
from ..state import Article, ResearchState
from ....progress import report
from ....usage import TTLCache, cache_key
from .planner import ResearchPlan, ResearchPlanner
from .policy import (
    best_story,
    deadline_passed,
    evidence_sufficient,
    finalize_evidence,
    usable_articles,
)

MIN_CONTENT_CHARS = 200


def _int_env(name: str, default: int, low: int, high: int) -> int:
    try:
        return max(low, min(high, int(os.getenv(name, str(default)))))
    except (TypeError, ValueError):
        return default


def _host(url: str) -> str:
    return (urlparse(url).hostname or "").lower().removeprefix("www.")


def _open_cache() -> TTLCache | None:
    try:
        return TTLCache()
    except Exception:                       # read-only data dir, locked file: run uncached
        return None


class CachedFetcher:
    """Wrap a fetcher with a disk cache keyed by canonical URL; only real article text is cached."""

    def __init__(self, fetcher, ttl: int, cache: TTLCache | None = None):
        self.fetcher = fetcher
        self.ttl = ttl
        self.cache = cache if cache is not None else (_open_cache() if ttl > 0 else None)
        self.hits = 0

    def __call__(self, url: str):
        key = cache_key("fetch", canonical_url(url))
        if self.cache is not None:
            try:
                hit = self.cache.get(key)
            except Exception:
                hit = None
            if isinstance(hit, list) and len(hit) == 3:
                self.hits += 1
                return hit[0], hit[1], hit[2]
        result = self.fetcher(url)
        if isinstance(result, tuple) and len(result) == 3:
            text, final_url, published = result
        else:
            (text, final_url), published = result, None
        if self.cache is not None and len((text or "").strip()) >= MIN_CONTENT_CHARS:
            try:
                self.cache.set(key, [text, final_url, published], self.ttl)
            except Exception:
                pass
        return text, final_url, published


class CachedSearcher:
    """Wrap a search client with a short-lived cache; failed or empty searches are never cached."""

    def __init__(self, searcher, ttl: int, cache: TTLCache | None = None):
        self.searcher = searcher
        self.ttl = ttl
        self.cache = cache if cache is not None else (_open_cache() if ttl > 0 else None)
        self.hits = 0
        self._from_cache = False

    @property
    def errors(self) -> list[str]:
        return [] if self._from_cache else list(getattr(self.searcher, "errors", None) or [])

    def search(self, query: str):
        key = cache_key("search", " ".join(query.casefold().split()))
        self._from_cache = False
        if self.cache is not None:
            try:
                hit = self.cache.get(key)
            except Exception:
                hit = None
            if isinstance(hit, list) and hit:
                self.hits += 1
                self._from_cache = True
                return [dict(row) for row in hit if isinstance(row, dict)]
        rows = list(self.searcher.search(query) or [])
        if self.cache is not None and rows and not getattr(self.searcher, "errors", None):
            try:
                self.cache.set(key, rows, self.ttl)
            except Exception:
                pass
        return rows


DEEP_PREFIXES = ("deep ", "sâu ", "deep:", "sâu:")


def split_deep(query: str) -> tuple[str, bool]:
    """``deep <question>`` / ``sâu <question>`` asks for the 3-call deep mode."""
    text = " ".join((query or "").split())
    low = text.casefold()
    for prefix in DEEP_PREFIXES:
        if low.startswith(prefix):
            return text[len(prefix):].strip(" :"), True
    return text, False


class ResearchPipeline:
    def __init__(self, searcher=None, fetcher=None, planner=None, summarizer=None):
        # Injected collaborators (tests, custom backends) are used as-is; only the
        # real network clients get the disk cache.
        self.searcher = searcher or CachedSearcher(
            WebSearchClient(max_results=_int_env("HUB_RESEARCH_RESULTS_PER_QUERY", 12, 3, 30)),
            _int_env("HUB_RESEARCH_SEARCH_CACHE_TTL", 1800, 0, 7 * 86400))
        self.fetcher = fetcher or CachedFetcher(
            fetch_article_meta, _int_env("HUB_RESEARCH_FETCH_CACHE_TTL", 86400, 0, 30 * 86400))
        self.planner = planner or ResearchPlanner()
        self.summarizer = summarizer or ArticleSummarizer()
        self.max_rounds = _int_env("HUB_RESEARCH_MAX_SEARCH_ROUNDS", 3, 1, 6)
        self.max_pages = _int_env("HUB_RESEARCH_MAX_PAGES", 12, 1, 40)
        self.pages_per_round = _int_env("HUB_RESEARCH_PAGES_PER_ROUND", 4, 1, 12)
        self.max_per_domain = _int_env("HUB_RESEARCH_MAX_PER_DOMAIN", 2, 1, 6)
        self.content_chars = _int_env("HUB_RESEARCH_CONTENT_CHARS", 12000, 1000, 40000)
        self.workers = _int_env("HUB_RESEARCH_FETCH_WORKERS", 4, 1, 8)
        self.deadline_seconds = _int_env("HUB_RESEARCH_DEADLINE_SECONDS", 90, 1, 600)
        self.min_items = _int_env("HUB_RESEARCH_MIN_ITEMS", 5, 1, 10)
        self.deep_extra_rounds = _int_env("HUB_RESEARCH_DEEP_EXTRA_ROUNDS", 2, 0, 4)
        self.deep_extra_pages = _int_env("HUB_RESEARCH_DEEP_EXTRA_PAGES", 6, 0, 20)

    # -- search -----------------------------------------------------------
    @staticmethod
    def _queue_rows(state: ResearchState, rows: list[dict]) -> list[dict]:
        """Queue candidates by URL only.

        Cross-publisher copies of one story are kept here: ``verify`` needs them
        to reach a second independent source, and clustering decides which story
        to fetch (not the search backend).
        """
        queued: list[dict] = []
        seen = set(state.seen_urls)
        for row in state.pending_urls + rows:
            url = canonical_url(row.get("url", ""))
            if not url.startswith(("http://", "https://")) or url in seen:
                continue
            if is_listing_row(row):
                seen.add(url)
                state.skipped.append({"url": url, "reason": "listing"})
                continue
            # Do not spend a fetch slot on a headline that has none of the
            # query's content words. "tin hot hôm nay" must not fetch sport.
            if state.terms and coverage(
                tokens(f"{row.get('title', '')} {row.get('snippet', '')}"),
                state.terms,
            ) <= 0:
                seen.add(url)
                state.skipped.append({"url": url, "reason": "off-topic"})
                continue
            seen.add(url)
            queued.append({**row, "url": url})
        return queued

    def _search(self, state: ResearchState, query: str) -> list[dict]:
        state.search_rounds += 1
        state.queries_tried.append(query)
        try:
            rows = list(self.searcher.search(query) or [])
        except Exception as exc:
            state.warnings.append(f"Tìm kiếm lỗi: {type(exc).__name__}: {exc}")
            state.actions.append(f"SEARCH[{state.search_rounds}]: lỗi")
            return []
        state.search_evidence.extend(rows)
        state.all_search_results = deduplicate(state.all_search_results + rows)
        state.pending_urls = self._queue_rows(state, rows)
        for error in getattr(self.searcher, "errors", None) or []:
            if error not in state.warnings:
                state.warnings.append(error)
        state.actions.append(
            f"SEARCH[{state.search_rounds}]: {len(rows)} kết quả cho “{query[:70]}”")
        return rows

    def _next_query(self, state: ResearchState, plan: ResearchPlan,
                    terms: list[str]) -> str:
        """Planned queries first, then deterministic follow-ups, then stop.

        A planner that returns one or two queries must not end research while
        page/round budgets remain — this was the "hết truy vấn trong kế hoạch"
        bug where 3/5 stories were returned with 4 pages unused.
        """
        tried = {item.casefold() for item in state.queries_tried}
        for candidate in state.gap_queries:          # deep mode: fill what is missing first
            if candidate.casefold() not in tried:
                return candidate
        if state.search_rounds < len(plan.queries):
            candidate = plan.queries[state.search_rounds]
            if candidate.casefold() not in tried:
                return candidate
        if state.intent == "verify":
            story = best_story(state)
            if story:
                candidate = f'"{story[0].title[:140]}"'
                if candidate.casefold() not in tried:
                    return candidate

        base = state.query
        term_query = " ".join(terms[:4]) if terms else base
        candidates = [
            f"{base} mới nhất",
            f"{term_query} hôm nay",
            f"{base} 24 giờ qua",
        ]
        for domain in plan.domains[:2]:
            candidates.append(f"{base} site:{domain}")
        for candidate in candidates:
            if candidate.casefold() not in tried:
                return candidate
        return ""

    # -- selection --------------------------------------------------------
    def _select_urls(self, state: ResearchState, terms: list[str],
                     plan: ResearchPlan) -> list[dict]:
        """Fetch the best representative(s) per story, within page/domain caps."""
        budget = state.max_pages - state.fetched_count
        limit = min(state.pages_per_round, budget)
        if limit <= 0:
            return []
        rows = [row for row in state.pending_urls
                if row.get("url") not in state.seen_urls
                and str(row.get("url", "")).startswith(("http://", "https://"))]
        stories = rank_stories(rows, terms, plan.recency_days, plan.domains)
        fetched_titles = [article.title for article in state.articles]

        chosen: list[dict] = []
        per_domain: Counter[str] = Counter()
        for index, story in enumerate(stories):
            if len(chosen) >= limit:
                break
            if state.intent != "verify" and any(
                same_story(story.title, title) for title in fetched_titles
            ):
                continue      # digest wants new stories, not copies of fetched ones
            want = 2 if state.intent == "verify" and index == 0 else 1
            added = 0
            # Ask for a few representatives so a blocked publisher can be
            # replaced without spending the whole round on a dead domain.
            for row in representative_rows(story, terms, plan.recency_days,
                                           max(3, want)):
                host = publisher_host(row)
                if (not host or per_domain[host] >= self.max_per_domain
                        or host in state.blocked_domains):
                    continue
                chosen.append(row)
                per_domain[host] += 1
                added += 1
                if len(chosen) >= limit or added >= want:
                    break

        selected = {row["url"] for row in chosen}
        state.seen_urls.update(selected)
        state.pending_urls = [row for row in state.pending_urls if row.get("url") not in selected]
        return chosen

    # -- fetch ------------------------------------------------------------
    def _call_fetcher(self, url: str) -> tuple[str, str, str | None]:
        result = self.fetcher(url)
        if isinstance(result, tuple) and len(result) == 3:
            text, final_url, published = result
        else:
            text, final_url = result
            published = None
        return text or "", final_url or url, published

    def _fetch_one(self, row: dict) -> tuple[Article, list[str], dict | None]:
        url = row.get("url", "")
        # Google News links redirect; use the publisher URL from RSS as fallback
        # so failed fetches still carry the real domain, not news.google.com.
        domain = publisher_host(row) or _host(url)
        article = Article(url=url, title=row.get("title") or url,
                          snippet=row.get("snippet") or "", source=domain,
                          published_at=row.get("published_at"),
                          date_source="search" if row.get("published_at") else "unknown")
        warnings: list[str] = []
        failure: dict | None = None
        try:
            text, final_url, published = self._call_fetcher(url)
            article.content = text[: self.content_chars]
            article.url = final_url
            article.source = _host(final_url) or domain
            if published:
                article.published_at = published
                article.date_source = "metadata"
            article.fingerprint = content_fingerprint(article.content)
        except Exception as exc:
            article.fetch_error = f"{type(exc).__name__}: {exc}"
            detail = str(exc).replace("\n", " ")[:240]
            category = getattr(exc, "category", type(exc).__name__)
            status = getattr(exc, "status_code", None)
            status_text = f" HTTP {status}" if status else ""
            warnings.append(f"Tải lỗi {category}{status_text} cho {url}: {detail}")
            failure = {"domain": domain or "unknown", "category": category,
                       "status": status_text.strip(), "url": url}
        # JS-rendered pages (e.g. MSN) return a shell: keep the search snippet.
        if len(article.content.strip()) < MIN_CONTENT_CHARS and article.snippet:
            article.content = article.snippet
            article.fetch_error = article.fetch_error or "Nội dung mỏng, dùng snippet"
        return article, warnings, failure

    def _fetch_many(self, state: ResearchState, rows: list[dict]) -> None:
        if not rows:
            return
        workers = max(1, min(self.workers, len(rows)))
        if workers == 1:
            results = [self._fetch_one(row) for row in rows]
        else:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                results = list(pool.map(self._fetch_one, rows))
        for article, warnings, failure in results:
            state.articles.append(article)
            state.fetched_count += 1
            state.seen_urls.add(article.url)
            state.warnings.extend(warnings)
            if failure:
                state.fetch_failures.append(failure)
                if failure["category"] in {"access_denied", "access_challenge",
                                           "rate_limited"}:
                    state.blocked_domains.add(failure["domain"])
            state.actions.append(f"FETCH: {article.title[:90]}")
        if state.intent != "verify":
            # Drop queued copies of stories already represented in the digest.
            fetched_titles = [article.title for article in state.articles]
            state.pending_urls = [
                row for row in state.pending_urls
                if not any(same_story(row.get("title", ""), title) for title in fetched_titles)
            ]

    # -- corroboration ----------------------------------------------------
    def _annotate_corroboration(self, state: ResearchState) -> None:
        """Count independent domains per story, ignoring syndicated copies."""
        for article in state.articles:
            sources: set[str] = set()
            if article.source:
                sources.add(article.source)
            for other in state.articles:
                if other is article or not same_story(article.title, other.title):
                    continue
                if (article.fingerprint and other.fingerprint
                        and article.fingerprint == other.fingerprint):
                    continue      # same wire copy republished, not independent
                if other.source and not is_aggregator(f"https://{other.source}"):
                    sources.add(other.source)
            for row in state.search_evidence:
                if row.get("url") == article.url:
                    continue
                if not same_story(article.title, row.get("title", "")):
                    continue
                host = publisher_host(row)
                if host and host != article.source and not is_aggregator(f"https://{host}"):
                    sources.add(host)
            article.corroborating_sources = sorted(sources)

    # -- deep mode ----------------------------------------------------------
    def _pending_gap(self, state: ResearchState) -> bool:
        tried = {item.casefold() for item in state.queries_tried}
        return any(query.casefold() not in tried for query in state.gap_queries)

    def _gap_check(self, state: ResearchState) -> None:
        """One LLM call after the first useful round: which aspects are still missing?"""
        state.gap_checked = True
        report("Tìm phần còn thiếu…")
        ask = getattr(self.planner, "gap_queries", None)
        usable = usable_articles(state)
        if not callable(ask) or not usable:
            return
        findings = [f"{a.source} | {a.title[:120]} | {' '.join((a.snippet or a.content or '').split())[:160]}"
                    for a in sorted(usable, key=lambda item: item.final_score, reverse=True)[:8]]
        try:
            gaps = list(ask(state.query, findings, list(state.queries_tried)) or [])[:2]
        except Exception as exc:
            state.warnings.append(f"Kiểm tra phần thiếu lỗi: {type(exc).__name__}")
            return
        state.gap_queries.extend(gaps)
        state.llm_calls += 1
        state.actions.append(f"GAP: {len(gaps)} truy vấn bổ sung" + (f" ({'; '.join(gaps)})" if gaps else ""))

    # -- run --------------------------------------------------------------
    def run(self, query: str, deep: bool = False) -> tuple[ResearchState, list[SummaryItem], list[dict]]:
        query = " ".join((query or "").split())
        report("Lập kế hoạch tìm kiếm…")
        # Injected planners in tests may only accept ``plan(query)``.
        plan = self.planner.plan(query, force_llm=True) if deep else self.planner.plan(query)
        state = ResearchState(
            query=query,
            plan=plan,
            intent=plan.intent,
            max_search_rounds=self.max_rounds + (self.deep_extra_rounds if deep else 0),
            max_pages=self.max_pages + (self.deep_extra_pages if deep else 0),
            pages_per_round=self.pages_per_round,
            min_items=self.min_items,
            deep=deep,
        )
        state.llm_calls = 1 if plan.origin == "llm" else 0
        state.deadline_at = time.time() + self.deadline_seconds * (2 if deep else 1)
        if plan.note:
            state.warnings.append(plan.note)
        legacy = [name for name in ("HUB_RESEARCH_LAYA_MODE", "HUB_LAYA_MODEL", "HUB_LAYA_DEVICE")
                  if os.getenv(name)]
        if legacy:
            state.warnings.append(
                f"{', '.join(legacy)} đã bỏ và không còn tác dụng; có thể xoá khỏi .env.")
        state.actions.append(
            f"PLAN: {len(plan.queries)} truy vấn · {plan.intent} · {plan.origin}"
            + (" · deep" if deep else ""))
        # Relevance is judged against the user's question, not the planner's
        # paraphrases; otherwise one odd query token filters every result.
        terms = query_terms(query)
        state.terms = list(terms)

        while not deadline_passed(state):
            sufficient, reason = evidence_sufficient(state)
            if sufficient and not self._pending_gap(state):
                state.stop_reason = reason
                break
            if state.search_rounds >= state.max_search_rounds:
                state.stop_reason = f"đã dùng hết {state.max_search_rounds} vòng tìm kiếm"
                break
            if state.fetched_count >= state.max_pages:
                state.stop_reason = f"đã đọc đủ {state.max_pages} trang"
                break
            next_query = self._next_query(state, plan, terms)
            if not next_query:
                break
            report(f"Tìm kiếm vòng {state.search_rounds + 1}: “{next_query[:60]}”")
            self._search(state, next_query)
            selected = self._select_urls(state, terms, plan)
            if not selected:
                continue
            report(f"Đọc {len(selected)} trang (đã đọc {state.fetched_count}/{state.max_pages})…")
            self._fetch_many(state, selected)
            self._annotate_corroboration(state)
            rank_articles(state.articles, terms, intent=plan.intent,
                          recency_days=plan.recency_days,
                          preferred_domains=plan.domains)
            if deep and not state.gap_checked:
                self._gap_check(state)
        else:
            state.stop_reason = f"hết thời gian {self.deadline_seconds * (2 if deep else 1)}s"

        ranked = rank_articles(state.articles, terms, intent=plan.intent,
                               recency_days=plan.recency_days,
                               preferred_domains=plan.domains)
        if terms:
            # Never pad a digest with off-topic pages just to reach five items.
            ranked = [article for article in ranked if article.relevance_score > 0]
        sufficient, reason = evidence_sufficient(state)
        if sufficient:
            state.stop_reason = state.stop_reason or reason
        else:
            usable = len(usable_articles(state))
            shortfall = (f"{usable}/{state.min_items} tin" if state.intent == "digest"
                         else "chưa đủ nguồn độc lập")
            state.stop_reason = (f"{state.stop_reason} · {shortfall}"
                                 if state.stop_reason else f"chỉ có {shortfall}")
        finalize_evidence(state, state.stop_reason or reason)
        report(f"Tóm tắt {min(len(ranked), 10)} bài…")
        if deep:
            items, dropped = self.summarizer.summarize(query, ranked, deep=True)
            state.answer = str(getattr(self.summarizer, "answer", "") or "")
        else:
            items, dropped = self.summarizer.summarize(query, ranked)
        if getattr(self.summarizer, "used_llm", False):
            state.llm_calls += 1
        for client in (self.searcher, self.fetcher):
            hits = getattr(client, "hits", 0)
            if hits:
                state.actions.append(f"CACHE: {hits} lần dùng lại ({type(client).__name__})")
        return state, items, dropped


def run_research(query: str, deep: bool | None = None) -> str:
    text, prefixed = split_deep(query)
    pipeline = ResearchPipeline()
    state, items, dropped = pipeline.run(text, deep=prefixed if deep is None else deep)
    return format_report(state, items, dropped)
