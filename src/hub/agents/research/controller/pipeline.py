"""Research agent loop: plan → (search → pick → fetch → read & think)* → answer with citations.

1. **Plan** (``planner.py``): what kind of question this is (news ``digest``, claim ``verify``,
   or any other question ``answer``), a standalone version of it (follow-ups resolved with the
   conversation), queries in every useful language, bilingual keywords and source domains.
   Short news round-ups are planned by Python (0 requests).
2. **Search** is intent-aware: questions search the web index first, news searches the news feeds.
3. **Pick**: news candidates are clustered into *stories* (several publishers = hot; one fetch per
   story); question candidates are ranked by relevance, source quality and official-site match.
4. **Fetch** in parallel: tables kept, PDFs read, outgoing links recorded.
5. **Read & think** (``reader.py``, one LLM call per round): take cited notes, decide whether the
   question is answered, ask for new queries and links to open (the report an article quotes,
   the official docs page). News round-ups skip this step unless ``deep``.
6. **Answer** (``synthesize.py``): a direct, cited answer plus the sources.

Every loop decision is bounded (rounds, pages, reader calls, deadline), so a bad plan, a confused
reader or a flaky network can make research narrower, never endless. Pages (24h) and search
results (30 min) are cached on disk.
"""
from __future__ import annotations

import inspect
import os
import re
import time
from collections import Counter
from urllib.parse import urlparse

from ..collectors.fetch import fetch_page
from ..collectors.sites import is_temporary
from ..collectors.packages import homes, instead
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
from ..processors.synthesize import ANSWER_SOURCES, ArticleSummarizer, SummaryItem
from ..ranking.engine import coverage, query_terms, rank_articles, rank_search_rows, tokens
from ..reporting.formatter import _debug, format_compact, format_report, format_sources
from ..state import Article, ResearchState
from ..wishes import Wishes, is_official, site
from ..wishes import read as read_wishes
from ....cancel import Pool
from ....faults import swallowed
from ....progress import report
from ....usage import TTLCache, cache_key
from .planner import MAX_QUERIES as MAX_PLAN_QUERIES
from .planner import ResearchPlan, ResearchPlanner, _content_words, looks_like_follow_up
from .policy import (
    best_story,
    deadline_passed,
    evidence_sufficient,
    finalize_evidence,
    sites_to_read,
    usable_articles,
)
from .reader import ResearchReader, candidate_links

MIN_CONTENT_CHARS = 200
MAX_FOLLOW_PER_ROUND = 3
PLANNED = "trang bộ lập kế hoạch biết"      # Article.via of a page nobody searched for

# Budget on top of HUB_RESEARCH_MAX_SEARCH_ROUNDS / HUB_RESEARCH_MAX_PAGES (a news digest uses the base).
#            extra rounds, extra pages, reader calls, deadline factor
INTENT_BUDGETS = {
    "digest": (0, 0, 0, 1.0),
    "verify": (1, 0, 1, 1.5),
    "answer": (2, 2, 2, 1.7),
}
DEEP_READER_CALLS = {"digest": 2, "verify": 3, "answer": 4}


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
        swallowed()
        return None


def _accepts(func, name: str) -> bool:
    """True when ``func`` takes keyword ``name`` (injected test doubles often take fewer)."""
    try:
        params = inspect.signature(func).parameters
    except (TypeError, ValueError):
        return False
    return name in params or any(p.kind is p.VAR_KEYWORD for p in params.values())


def unpack_fetch(result, url: str) -> tuple[str, str, str | None, list[dict]]:
    """Fetchers return (text, url), (text, url, published) or (text, url, published, links)."""
    links: list = []
    published = None
    if isinstance(result, (tuple, list)):
        if len(result) >= 4:
            text, final_url, published, links = result[:4]
        elif len(result) == 3:
            text, final_url, published = result
        else:
            text, final_url = result[0], (result[1] if len(result) > 1 else url)
    else:
        text, final_url = result, url
    return text or "", final_url or url, published, list(links or [])


def on_topic(row_tokens: list[str], state: ResearchState) -> bool:
    """Relevance gate before fetching.

    One of the user's own topic words is enough ("fastapi"); the planner's extra keywords (other
    language, synonyms) need two matches, so a generic one ("python", "api") cannot let unrelated
    pages through on its own.
    """
    core = state.core_terms or ([] if state.extra_terms else state.terms)
    extra = state.extra_terms
    if not core and not extra:
        return True
    if core and coverage(row_tokens, core) > 0:
        return True
    pool = set(row_tokens)
    return sum(1 for term in extra if term in pool) >= (2 if core else 1)


class CachedFetcher:
    """Wrap a fetcher with a disk cache keyed by canonical URL; only real page text is cached."""

    def __init__(self, fetcher, ttl: int, cache: TTLCache | None = None):
        self.fetcher = fetcher
        self.ttl = ttl
        self.cache = cache if cache is not None else (_open_cache() if ttl > 0 else None)
        self.hits = 0

    def __call__(self, url: str):
        key = cache_key("fetch2", canonical_url(url))
        if self.cache is not None:
            try:
                hit = self.cache.get(key)
            except Exception:
                swallowed()
                hit = None
            if isinstance(hit, list) and len(hit) in (3, 4):
                self.hits += 1
                return hit[0], hit[1], hit[2], (hit[3] if len(hit) == 4 else [])
        text, final_url, published, links = unpack_fetch(self.fetcher(url), url)
        if self.cache is not None and len((text or "").strip()) >= MIN_CONTENT_CHARS and not is_temporary(text):
            try:
                self.cache.set(key, [text, final_url, published, links], self.ttl)
            except Exception:
                swallowed()
        return text, final_url, published, links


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

    def search(self, query: str, intent: str | None = None, recency_days: int | None = None):
        key = cache_key("search", intent or "", str(recency_days or ""),
                        " ".join(query.casefold().split()))
        self._from_cache = False
        if self.cache is not None:
            try:
                hit = self.cache.get(key)
            except Exception:
                swallowed()
                hit = None
            if isinstance(hit, list) and hit:
                self.hits += 1
                self._from_cache = True
                return [dict(row) for row in hit if isinstance(row, dict)]
        kwargs = {}
        if intent and _accepts(self.searcher.search, "intent"):
            kwargs["intent"] = intent
        if recency_days is not None and _accepts(self.searcher.search, "recency_days"):
            kwargs["recency_days"] = recency_days
        rows = list(self.searcher.search(query, **kwargs) or [])
        if self.cache is not None and rows and not getattr(self.searcher, "errors", None):
            try:
                self.cache.set(key, rows, self.ttl)
            except Exception:
                swallowed()
        return rows


DEEP_PREFIXES = ("deep ", "sâu ", "deep:", "sâu:")


def split_deep(query: str) -> tuple[str, bool]:
    """``deep <question>`` / ``sâu <question>`` asks for the deep mode (bigger budgets, more reading)."""
    text = " ".join((query or "").split())
    low = text.casefold()
    for prefix in DEEP_PREFIXES:
        if low.startswith(prefix):
            return text[len(prefix):].strip(" :"), True
    return text, False


class ResearchPipeline:
    def __init__(self, searcher=None, fetcher=None, planner=None, summarizer=None, reader=None):
        # Injected collaborators (tests, custom backends) are used as-is; only the
        # real network clients get the disk cache.
        self.searcher = searcher or CachedSearcher(
            WebSearchClient(max_results=_int_env("HUB_RESEARCH_RESULTS_PER_QUERY", 12, 3, 30)),
            _int_env("HUB_RESEARCH_SEARCH_CACHE_TTL", 1800, 0, 7 * 86400))
        self.fetcher = fetcher or CachedFetcher(
            fetch_page, _int_env("HUB_RESEARCH_FETCH_CACHE_TTL", 86400, 0, 30 * 86400))
        self.planner = planner or ResearchPlanner()
        self.summarizer = summarizer or ArticleSummarizer()
        # The reader shares the summarizer's LLM settings: a summarizer built with enabled=False
        # (offline, tests) means no reading calls either.
        self.reader = reader or ResearchReader(
            llm_factory=getattr(self.summarizer, "llm_factory", None),
            enabled=getattr(self.summarizer, "enabled", None))
        self.max_rounds = _int_env("HUB_RESEARCH_MAX_SEARCH_ROUNDS", 3, 1, 8)
        self.max_pages = _int_env("HUB_RESEARCH_MAX_PAGES", 12, 1, 40)
        self.pages_per_round = _int_env("HUB_RESEARCH_PAGES_PER_ROUND", 4, 1, 12)
        self.max_per_domain = _int_env("HUB_RESEARCH_MAX_PER_DOMAIN", 2, 1, 6)
        self.content_chars = _int_env("HUB_RESEARCH_CONTENT_CHARS", 30000, 1000, 120000)
        self.workers = _int_env("HUB_RESEARCH_FETCH_WORKERS", 4, 1, 8)
        self.deadline_seconds = _int_env("HUB_RESEARCH_DEADLINE_SECONDS", 90, 1, 600)
        self.min_items = _int_env("HUB_RESEARCH_MIN_ITEMS", 5, 1, 10)
        self.deep_extra_rounds = _int_env("HUB_RESEARCH_DEEP_EXTRA_ROUNDS", 3, 0, 6)
        self.deep_extra_pages = _int_env("HUB_RESEARCH_DEEP_EXTRA_PAGES", 10, 0, 30)

    # -- helpers ----------------------------------------------------------
    def _reader_on(self) -> bool:
        available = getattr(self.reader, "available", None)
        try:
            return bool(available()) if callable(available) else self.reader is not None
        except Exception:
            swallowed()
            return False

    def _reader_live(self, state: ResearchState) -> bool:
        return self._reader_on() and state.reflections < state.max_reflections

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
            # Do not spend a fetch slot on a result that is not about the topic.
            # "tin hot hôm nay" must not fetch sport.
            if not on_topic(tokens(f"{row.get('title', '')} {row.get('snippet', '')} {urlparse(url).path}"),
                            state):
                seen.add(url)
                state.skipped.append({"url": url, "reason": "off-topic"})
                continue
            seen.add(url)
            queued.append({**row, "url": url})
        return queued

    def _search(self, state: ResearchState, query: str, new_round: bool = True) -> list[dict]:
        if new_round:
            state.search_rounds += 1
        state.queries_tried.append(query)
        kwargs = {}
        if _accepts(self.searcher.search, "intent"):
            kwargs["intent"] = state.intent
        if state.plan is not None and _accepts(self.searcher.search, "recency_days"):
            kwargs["recency_days"] = state.plan.recency_days
        try:
            rows = list(self.searcher.search(query, **kwargs) or [])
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
        """Reader's follow-up queries first, then planned queries, then intent-specific fallbacks.

        A planner that returns one or two queries must not end research while
        page/round budgets remain — this was the "hết truy vấn trong kế hoạch"
        bug where 3/5 stories were returned with 4 pages unused.
        """
        tried = {item.casefold() for item in state.queries_tried}

        def fresh(candidate: str) -> bool:
            return bool(candidate.strip()) and candidate.casefold() not in tried

        for candidate in state.gap_queries:
            if fresh(candidate):
                return candidate
        for candidate in plan.queries:
            if fresh(candidate):
                return candidate
        if state.intent == "verify":
            story = best_story(state)
            if story:
                candidate = f'"{story[0].title[:140]}"'
                if fresh(candidate):
                    return candidate

        base = state.question or state.query
        term_query = " ".join(terms[:5]) if terms else base
        if state.intent == "digest":
            candidates = [f"{base} mới nhất", f"{term_query} hôm nay", f"{base} 24 giờ qua"]
            candidates += [f"{base} site:{domain}" for domain in plan.domains[:2]]
        elif state.intent == "verify":
            candidates = [f"{term_query} chính thức", f"{term_query} fact check"]
            candidates += [f"{term_query} site:{domain}" for domain in plan.domains[:2]]
        elif state.wishes.sites:            # as many different websites as there are: each keyword on its own, never one website
            candidates = [*(k for k in plan.keywords if " " in k), " ".join(plan.keywords[:4]), term_query, f"{term_query} {time.strftime('%Y')}"]
        else:
            candidates = [" ".join(plan.keywords[:6])]
            candidates += [f"{term_query} site:{domain}" for domain in plan.domains[:3]]
            candidates += [term_query, f"{base} chi tiết", f'"{term_query}"',
                           f"{term_query} {time.strftime('%Y')}", f"{term_query} reddit"]
        for candidate in candidates:
            if fresh(candidate):
                return candidate
        return ""

    # -- selection --------------------------------------------------------
    def _select_urls(self, state: ResearchState, terms: list[str],
                     plan: ResearchPlan) -> list[dict]:
        if state.intent == "answer":
            return self._select_answer_urls(state, terms, plan)
        return self._select_story_urls(state, terms, plan)

    def _select_answer_urls(self, state: ResearchState, terms: list[str],
                            plan: ResearchPlan) -> list[dict]:
        """Best pages for a question: relevance, source quality, official site; no near-duplicates."""
        limit = min(state.pages_per_round, state.max_pages - state.fetched_count)
        if limit <= 0:
            return []
        rows = [row for row in state.pending_urls if row.get("url") not in state.seen_urls]
        ranked = rank_search_rows(rows, terms, plan.recency_days, plan.domains)
        if state.wishes.official:                   # the makers' own pages first, whatever the titles promise
            ranked = sorted(ranked, key=lambda row: not is_official(publisher_host(row) or "", plan.domains))
        titles = [article.title for article in state.articles]
        chosen: list[dict] = []
        per_domain: Counter[str] = Counter()
        taken = {site(a.source) for a in state.articles if a.source and len(a.content.strip()) >= MIN_CONTENT_CHARS} if state.wishes.sites else set()
        for row in ranked:
            if len(chosen) >= limit:
                break
            host = publisher_host(row)
            if state.wishes.sites and host:         # "từ 10 website khác nhau": one page of each
                if site(host) in taken:
                    continue
                taken.add(site(host))
            if (not host or host in state.blocked_domains
                    or per_domain[host] >= self.max_per_domain):
                continue
            title = row.get("title", "")
            # Only near-identical titles are copies here: "Python docs: asyncio" and
            # "Python docs: threading" are two different pages a question may need.
            if title and any(same_story(title, other, threshold=0.8) for other in titles):
                continue
            chosen.append(row)
            titles.append(title)
            per_domain[host] += 1
        selected = {row["url"] for row in chosen}
        state.seen_urls.update(selected)
        state.pending_urls = [row for row in state.pending_urls if row.get("url") not in selected]
        return chosen

    def _select_story_urls(self, state: ResearchState, terms: list[str],
                           plan: ResearchPlan) -> list[dict]:
        """Fetch the best representative(s) per story, within page/domain caps."""
        budget = state.max_pages - state.fetched_count
        limit = min(state.pages_per_round, budget)
        if limit <= 0:
            return []
        rows = [row for row in state.pending_urls
                if row.get("url") not in state.seen_urls
                and str(row.get("url", "")).startswith(("http://", "https://"))]
        stories = rank_stories(rows, terms, plan.recency_days or 30, plan.domains)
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
            for row in representative_rows(story, terms, plan.recency_days or 30,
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

    def _take_follow(self, state: ResearchState) -> list[dict]:
        """Links the reader asked to open, within the page budget."""
        planned = bool(state.follow_urls) and state.follow_urls[0].get("via") == PLANNED
        limit = min(len(state.follow_urls) if planned else MAX_FOLLOW_PER_ROUND, state.max_pages - state.fetched_count)
        rows: list[dict] = []
        while state.follow_urls and len(rows) < max(0, limit):
            row = state.follow_urls.pop(0)
            url = row.get("url", "")
            if url in state.seen_urls or _host(url) in state.blocked_domains:
                continue
            state.seen_urls.add(url)
            rows.append(row)
        if limit <= 0:
            state.follow_urls.clear()
        return rows

    # -- fetch ------------------------------------------------------------
    def _call_fetcher(self, url: str) -> tuple[str, str, str | None, list[dict]]:
        return unpack_fetch(self.fetcher(url), url)

    def _fetch_one(self, row: dict) -> tuple[Article, list[str], dict | None]:
        url = row.get("url", "")
        # Google News links redirect; use the publisher URL from RSS as fallback
        # so failed fetches still carry the real domain, not news.google.com.
        domain = publisher_host(row) or _host(url)
        article = Article(url=url, title=row.get("title") or url,
                          snippet=row.get("snippet") or "", source=domain,
                          published_at=row.get("published_at"),
                          date_source="search" if row.get("published_at") else "unknown",
                          via=row.get("via", ""))
        warnings: list[str] = []
        failure: dict | None = None
        try:
            text, final_url, published, links = self._call_fetcher(url)
            article.content = text[: self.content_chars]
            article.url = final_url
            article.source = _host(final_url) or domain
            article.asked_from = domain
            article.links = links
            if published:
                article.published_at = published
                article.date_source = "metadata"
            article.fingerprint = content_fingerprint(article.content)
            if article.via and (not article.title or article.title == url or len(article.title) < 12):
                first = article.content.strip().splitlines()[0] if article.content.strip() else ""
                article.title = first.lstrip("# ").strip()[:160] or article.title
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
            with Pool(max_workers=workers) as pool:
                results = list(pool.map(self._fetch_one, rows))
        for article, warnings, failure in results:
            if article.via == PLANNED and article.fetch_error:         # a guessed address that is not there: no page was spent
                state.fetch_failures += [failure] if failure and failure["category"] != "not_found" else []
                state.seen_urls.add(article.url)
                other = instead(article.url) if article.url in state.makers else ""
                if other and other not in state.seen_urls and other not in state.makers:         # their documentation refuses: their repository says it too
                    state.makers.append(other)
                    state.follow_urls.append({"url": other, "title": "", "snippet": "", "via": PLANNED})
                continue
            if state.wishes.official and state.plan and article.asked_from != article.source and is_official(article.asked_from, state.plan.domains):
                state.plan.domains.append(article.source)              # their own page sent us there (ai.google.dev → aistudio.google.com)
            state.articles.append(article)
            state.fetched_count += 1
            state.seen_urls.add(article.url)
            state.warnings.extend(warnings)
            if failure:
                state.fetch_failures.append(failure)
                if failure["category"] in {"access_denied", "access_challenge", "login_required",
                                           "rate_limited"}:
                    state.blocked_domains.add(failure["domain"])
            state.actions.append(("FOLLOW: " if article.via else "FETCH: ") + article.title[:90])
        if state.intent != "verify":
            # Drop queued copies of stories already represented.
            fetched_titles = [article.title for article in state.articles]
            threshold = 0.8 if state.intent == "answer" else 0.45
            state.pending_urls = [
                row for row in state.pending_urls
                if not any(same_story(row.get("title", ""), title, threshold=threshold)
                           for title in fetched_titles)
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

    # -- read & think -------------------------------------------------------
    def _pending_work(self, state: ResearchState) -> bool:
        tried = {item.casefold() for item in state.queries_tried}
        return bool(state.follow_urls) or any(query.casefold() not in tried for query in state.gap_queries)

    def _read(self, state: ResearchState, terms: list[str]) -> None:
        """One reader call over the pages fetched since the last one."""
        if not self._reader_live(state):
            state.read_upto = len(state.articles)
            return
        pages = [(index + 1, article) for index, article in enumerate(state.articles)
                 if index >= state.read_upto
                 and len((article.content or "").strip()) >= MIN_CONTENT_CHARS
                 and not article.fetch_error]
        state.read_upto = len(state.articles)
        if not pages:
            return
        links = candidate_links(pages, terms, state.seen_urls, state.blocked_domains)
        rules, options = _what_to_note(state, pages), {}
        if rules and _accepts(self.reader.read, "wishes"):
            options["wishes"] = rules
        budget = (f"{max(0, state.max_search_rounds - state.search_rounds)} lượt tìm, "
                  f"{max(0, state.max_pages - state.fetched_count)} trang")
        report(f"Đọc {len(pages)} trang và ghi chú…")
        try:
            verdict = self.reader.read(state.question or state.query, state.intent, pages, state.notes,
                                       list(state.queries_tried), links, budget, terms, **options)
        except Exception as exc:
            # Quota or a broken answer: stop reading, the deterministic rules take over.
            state.warnings.append(f"Bước đọc lỗi: {type(exc).__name__}")
            state.max_reflections = state.reflections
            return
        state.reflections += 1
        state.llm_calls += 1
        state.gap_checked = True
        state.notes.extend(verdict.notes)
        state.read_pages.update(number - 1 for number, _article in pages)
        state.reader_done = bool(verdict.enough)
        state.missing = verdict.missing
        for query in verdict.queries:
            if query not in state.gap_queries:
                state.gap_queries.append(query)
        queued = {row.get("url") for row in state.follow_urls}
        for link in verdict.follow:
            url = canonical_url(link.get("url", ""))
            if state.wishes.sites and site(url) in {site(a.source) for a in state.articles if a.source}:
                continue                            # another page of a website that is already counted
            if url and url not in state.seen_urls and url not in queued:
                state.follow_urls.append({"url": url, "title": link.get("text", ""), "snippet": "",
                                          "via": link.get("parent", "")})
                queued.add(url)
        summary = f"READ[{state.reflections}]: {len(verdict.notes)} ghi chú · " + (
            "đủ để trả lời" if verdict.enough else f"thiếu: {verdict.missing[:80] or '?'}")
        if verdict.queries:
            summary += f" · tìm thêm: {'; '.join(verdict.queries)}"
        if verdict.follow:
            summary += f" · mở {len(verdict.follow)} link"
        state.actions.append(summary)

    def _after_fetch(self, state: ResearchState, plan: ResearchPlan, terms: list[str]) -> None:
        self._annotate_corroboration(state)
        rank_articles(state.articles, terms, intent=state.intent,
                      recency_days=plan.recency_days, preferred_domains=plan.domains)
        self._read(state, terms)

    def _should_stop(self, state: ResearchState) -> tuple[bool, str]:
        if len(state.makers) >= 2 and not state.search_rounds:
            return False, ""                        # each library praises itself: one look at what others say of them
        if state.reader_done and usable_articles(state):
            if (state.wishes.sites or state.wishes.official) and not evidence_sufficient(state)[0]:
                return False, ""                    # the reader does not count websites
            # A question or claim needs facts from two pages before "enough" is believed; with
            # one source the reader keeps looking while it still has rounds.
            noted_pages = {note.article for note in state.notes}
            if state.intent == "digest" or len(noted_pages) >= 2 or not self._reader_live(state):
                return True, "bước đọc xác nhận đã đủ thông tin để trả lời"
            state.reader_done = False
            state.missing = state.missing or "thêm một nguồn thứ hai trực tiếp về câu hỏi"
        sufficient, reason = evidence_sufficient(state)
        if sufficient and not self._pending_work(state) and not self._reader_live(state):
            return True, reason
        return False, ""

    # -- run --------------------------------------------------------------
    def _plan(self, query: str, deep: bool, history: str, wishes: Wishes = Wishes()) -> ResearchPlan:
        kwargs = {}
        if wishes != Wishes() and _accepts(self.planner.plan, "wishes"):
            kwargs["wishes"] = wishes
        if deep and _accepts(self.planner.plan, "force_llm"):
            kwargs["force_llm"] = True
        if history and _accepts(self.planner.plan, "history"):
            kwargs["history"] = history
        return self.planner.plan(query, **kwargs)

    def _summarize(self, state: ResearchState, ranked: list[Article]):
        notes: dict[str, list[str]] = {}
        for note in state.notes:
            if 0 <= note.article < len(state.articles):
                notes.setdefault(state.articles[note.article].url, []).append(note.fact)
        wishes, limit = state.wishes, None
        if wishes.sites:                            # one page of each website, the best ones, as many as were asked for
            seen: set[str] = set()
            ranked = [a for a in sorted(ranked, key=lambda a: (not notes.get(a.url), -a.final_score))
                      if len((a.content or "").strip()) >= MIN_CONTENT_CHARS and not (site(a.source) in seen or seen.add(site(a.source)))]
            limit = sites_to_read(state)
        rules = ""
        own = [a for a in ranked if by_the_makers(a.url, state.makers) and len((a.content or "").strip()) >= MIN_CONTENT_CHARS]
        if own and not wishes.sites:                # what a library can do is said by its own pages, a blog only adds to them
            others = sorted((a for a in ranked if a not in own), key=lambda a: (not notes.get(a.url), -a.final_score))
            ranked = [*own, *others[:max(3, ANSWER_SOURCES - len(own))]]
            rules += ("- Trang của CHÍNH các thư viện đã đọc: " + ", ".join(dict.fromkeys(a.source + (urlparse(a.url).path if a.source in SHARED_HOSTS else "") for a in own)) + ". Điều gì các trang đó có nói (tính năng, kiểu đồng bộ hay "
                      "bất đồng bộ, giao thức, phiên bản) thì PHẢI gắn [i] của trang đó, mỗi thư viện ít nhất một lần; trang so sánh của người khác chỉ dùng cho điều trang chính thức không nói.\n")
        if wishes.sites:
            rules = (f"- Người dùng cần tổng hợp từ {wishes.sites} website: answer dùng ý của MỌI trang đúng chủ đề ở trên, ít nhất {wishes.sites} trang khác nhau, mỗi trang ít nhất một ý có [i], tối đa 450 từ, "
                     "gộp ý giống nhau thành một dòng có nhiều [i].\n")
        if wishes.official:
            own = [a.source for a in ranked if is_official(a.source, state.plan.domains) and len((a.content or "").strip()) >= MIN_CONTENT_CHARS]
            if own:                                 # with their own pages at hand nobody else is quoted
                ranked = [a for a in ranked if a.source in own]
            rules += ("- Người dùng cần NGUỒN CHÍNH THỨC. Trang chính thức đã đọc: " + (", ".join(dict.fromkeys(own)) or "không có trang nào") + ". Số liệu phải lấy từ các trang đó. "
                      "Điều chỉ có ở trang khác thì ghi rõ «(không phải nguồn chính thức)» ngay sau ý đó, và nói đối tượng nào chưa có số liệu chính thức.\n")
        options = {"limit": limit, "wishes": rules, "deep": state.deep, "intent": state.intent, "notes": notes, "missing": state.missing,
                   "asked": state.asked, "about": state.about}
        kwargs = {key: value for key, value in options.items()
                  if _accepts(self.summarizer.summarize, key) and (value or key == "deep")}
        found = self.summarizer.summarize(state.question or state.query, ranked, **kwargs)
        said = str(getattr(self.summarizer, "answer", "") or "")
        if state.intent == "answer" and len(state.notes) >= 3 and said and not re.search(r"\[\d", said) and len(said) < 400 and re.search(r"(?i)chưa tìm|không tìm|không có thông tin", said):
            state.llm_calls += 1                    # "chưa tìm được" over pages the reader took facts from: ask once more
            found = self.summarizer.summarize(state.question or state.query, ranked, **{**kwargs, "wishes": rules + (
                "- Các ghi chú ở trên ĐÃ có dữ liệu cho câu hỏi: trả lời bằng chúng, phần nào thiếu thì nói riêng phần đó.\n")} if "wishes" in kwargs or _accepts(self.summarizer.summarize, "wishes") else kwargs)
        return found

    def run(self, query: str, deep: bool = False, history: str = "",
            lite: bool = False, asked: str = "", about: str = "") -> tuple[ResearchState, list[SummaryItem], list[dict]]:
        """`lite`: a quick look-up for another agent (Code Agent checking docs or an error message):
        Python plan, one reading step, fewer pages: at most 2 LLM requests."""
        query = " ".join((query or "").split())
        report("Lập kế hoạch tìm kiếm…")
        wishes = Wishes() if lite else read_wishes(asked or query)
        plan = lite_plan(query, getattr(self.planner, "language", "vi")) if lite else self._plan(query, deep, history, wishes)
        if wishes.sites and plan.intent == "digest":
            plan.intent = "answer"                  # "tổng hợp từ 10 website về …" is a question, not the news
        if wishes.official and plan.domains:
            words = " ".join(plan.keywords[:4]) or _content_words(query)
            plan.queries = [*(f"{words} site:{d}" for d in plan.domains[:3]), *plan.queries]
        intent = plan.intent if plan.intent in INTENT_BUDGETS else "answer"
        extra_rounds, extra_pages, reader_calls, factor = INTENT_BUDGETS[intent]
        if lite:
            deep, extra_rounds, extra_pages, reader_calls, factor = False, 0, -4, min(1, reader_calls), 1.0
        deadline = self.deadline_seconds * factor * (2 if deep else 1)
        state = ResearchState(
            query=query,
            plan=plan,
            intent=intent,
            question=plan.question or query,
            history=history,
            asked=" ".join((asked or query).split()),
            wishes=wishes,
            about=about,
            max_search_rounds=self.max_rounds + extra_rounds + (self.deep_extra_rounds if deep else 0),
            max_pages=max(2, self.max_pages + extra_pages + (self.deep_extra_pages if deep else 0)),
            pages_per_round=self.pages_per_round,
            min_items=self.min_items,
            deep=deep,
            max_reflections=DEEP_READER_CALLS[intent] if deep else reader_calls,
        )
        if wishes.sites:                            # room for the pages that turn out blocked or off the topic
            state.max_pages = max(state.max_pages, wishes.sites * 2 + 4)
            state.pages_per_round = max(state.pages_per_round, 6)
            state.max_search_rounds += 2
            deadline *= 1.4
        if wishes.official:
            state.max_search_rounds += 1
        if intent == "answer" and not lite:
            own = homes(query, plan.keywords)                         # the pages the makers of these libraries registered
            state.makers = list(own)
            if own:
                plan.domains = list(dict.fromkeys([*(_host(u) for u in own), *plan.domains]))
            known = [*own, *(u for u in dict.fromkeys(plan.pages) if u not in own and (not wishes.official or is_official(u, plan.domains)))]
            named = [t for t in query_terms(query) if len(t) >= 4]     # "httpx" → python-httpx.org: its front page says what it is
            known += [] if own else [f"https://{d}/" for d in plan.domains if any(t in d for t in named) and d not in {_host(u) for u in known}]
            state.follow_urls = [{"url": url, "title": "", "snippet": "", "via": PLANNED} for url in known]
        state.llm_calls = 1 if plan.origin == "llm" else 0
        state.deadline_at = time.time() + deadline
        if plan.note:
            state.warnings.append(plan.note)
        legacy = [name for name in ("HUB_RESEARCH_LAYA_MODE", "HUB_LAYA_MODEL", "HUB_LAYA_DEVICE")
                  if os.getenv(name)]
        if legacy:
            state.warnings.append(
                f"{', '.join(legacy)} đã bỏ và không còn tác dụng; có thể xoá khỏi .env.")
        state.actions.append(
            f"PLAN: {len(plan.queries)} truy vấn · {intent} · {plan.origin}"
            + (" · deep" if deep else ""))
        # Relevance: the user's own topic words gate what is fetched; the planner's bilingual keywords
        # let an English page answer a Vietnamese question. A follow-up ("thế còn giá của nó?") has no
        # topic words of its own, so the standalone question stands in for it.
        own = [t for t in query_terms(query) if not (wishes.sites and (t in ABOUT_SOURCES or t.isdigit()))]
        if not own or (history and looks_like_follow_up(query)):
            own = query_terms(state.question)
        state.core_terms = own
        state.extra_terms = [term for term in query_terms(" ".join(plan.keywords)) if term not in own]
        asked_for = [t for t in query_terms(state.question) if not (wishes.sites and t in ABOUT_SOURCES)]
        terms = list(dict.fromkeys(own + asked_for + state.extra_terms))[:24]
        state.terms = terms

        while not deadline_passed(state):
            stop, reason = self._should_stop(state)
            if stop:
                state.stop_reason = reason
                break
            if state.fetched_count >= state.max_pages:
                state.stop_reason = f"đã đọc đủ {state.max_pages} trang"
                break
            if state.follow_urls:
                rows = self._take_follow(state)
                if rows:
                    report(f"Mở {len(rows)} link nguồn gốc…")
                    self._fetch_many(state, rows)
                    if state.makers and (state.follow_urls or len(state.makers) >= 2 and not state.search_rounds):
                        continue                    # more is on its way: read it all at once, readings are few
                    self._after_fetch(state, plan, terms)
                continue
            if state.search_rounds >= state.max_search_rounds:
                state.stop_reason = f"đã dùng hết {state.max_search_rounds} vòng tìm kiếm"
                break
            next_query = self._next_query(state, plan, terms)
            if not next_query:
                state.stop_reason = state.stop_reason or "đã thử hết truy vấn"
                break
            report(f"Tìm kiếm vòng {state.search_rounds + 1}: “{next_query[:60]}”")
            self._search(state, next_query)
            if (state.search_rounds == 1 or wishes.sites) and intent != "digest":
                # Questions and claims: widen the first round with the second planned angle
                # (often the other language), one extra search in the same round.
                second = self._next_query(state, plan, terms)
                if second and (second in plan.queries or wishes.sites):
                    self._search(state, second, new_round=False)
            selected = self._select_urls(state, terms, plan)
            if not selected:
                continue
            report(f"Đọc {len(selected)} trang (đã đọc {state.fetched_count}/{state.max_pages})…")
            self._fetch_many(state, selected)
            self._after_fetch(state, plan, terms)
        else:
            state.stop_reason = f"hết thời gian {int(deadline)}s"

        ranked = rank_articles(state.articles, terms, intent=intent,
                               recency_days=plan.recency_days,
                               preferred_domains=plan.domains)
        if terms:
            # Never pad the report with off-topic pages; pages the reader took notes from stay.
            noted = {id(state.articles[note.article]) for note in state.notes
                     if 0 <= note.article < len(state.articles)}
            ranked = [article for article in ranked
                      if article.relevance_score > 0 or id(article) in noted]
        sufficient, reason = evidence_sufficient(state)
        if sufficient or state.reader_done:
            state.stop_reason = state.stop_reason or reason
        else:
            usable = len(usable_articles(state))
            shortfall = (f"{usable}/{state.min_items} tin" if intent == "digest"
                         else "chưa đủ nguồn độc lập" if intent == "verify"
                         else f"chỉ {usable} trang dùng được")
            state.stop_reason = (f"{state.stop_reason} · {shortfall}"
                                 if state.stop_reason else shortfall)
        finalize_evidence(state, state.stop_reason or reason)
        report("Tổng hợp câu trả lời…" if intent != "digest" else f"Tóm tắt {min(len(ranked), 10)} bài…")
        items, dropped = self._summarize(state, ranked)
        state.answer = str(getattr(self.summarizer, "answer", "") or "")
        if state.answer:
            state.answer += _more_sites(state, items, dropped)
            state.answer += _kept_wishes(state, items)
        if error := getattr(self.summarizer, "error", ""):
            state.warnings.append(f"Bước viết câu trả lời lỗi: {error}")
        if getattr(self.summarizer, "used_llm", False):
            state.llm_calls += 1
        for client in (self.searcher, self.fetcher):
            hits = getattr(client, "hits", 0)
            if hits:
                state.actions.append(f"CACHE: {hits} lần dùng lại ({type(client).__name__})")
        return state, items, dropped


ABOUT_SOURCES = {"tong", "hop", "web", "website", "websites", "site", "sites", "trang", "mang", "trich", "tung", "nguon", "uy", "tin", "sources", "different"}         # how, not what
SHARED_HOSTS = {"github.com", "gitlab.com", "pypi.org", "npmjs.com"}


def by_the_makers(url: str, makers: list[str]) -> bool:
    """Is this page one the library's own makers registered (or another page of the same documentation)?"""
    host, path = _host(url), urlparse(url).path.rstrip("/").casefold()
    for home in makers:
        root = urlparse(home).path.rstrip("/").casefold()
        if host == _host(home) and (host not in SHARED_HOSTS or path == root or path.startswith(root + "/")):
            return True
    return False


def _what_to_note(state: ResearchState, pages: list[tuple[int, Article]]) -> str:
    if state.wishes.sites:
        return (f"- Người dùng cần {state.wishes.sites} website khác nhau: ghi ÍT NHẤT MỘT ý của MỖI trang nói về chủ đề, kể cả khi trùng ý với trang khác (viết bằng tiếng của câu hỏi); "
                "trang lạc đề thì không ghi gì.\n")
    own = [number for number, article in pages if by_the_makers(article.url, state.makers)]
    if own:
        return "- Trang " + ", ".join(f"[{n}]" for n in own) + " là trang của CHÍNH thư viện: ghi ít nhất một ý của MỖI trang đó, ưu tiên hơn trang so sánh của người khác.\n"
    return ""


def _more_sites(state: ResearchState, items: list[SummaryItem], dropped: list[dict]) -> str:
    """"Từ 10 website" and the answer cites six: what the reader noted on the others is added, a line and a link each (0 requests).

    Only facts taken from the page itself; a page the answer called off the subject or an advertisement stays out.
    """
    if not state.wishes.sites:
        return ""
    cited = {int(n) for n in re.findall(r"\[(\d{1,2})\]", state.answer)}
    used = {site(item.domain or item.url) for number, item in enumerate(items, 1) if number in cited}
    refused = {row.get("url") for row in dropped if row.get("reason") not in {"duplicate", "thin"}}
    lines = []
    for note in state.notes:
        if len(used) >= state.wishes.sites:
            break
        article = state.articles[note.article] if 0 <= note.article < len(state.articles) else None
        if article is None or not article.source or site(article.source) in used or article.url in refused:
            continue
        number = next((n for n, item in enumerate(items, 1) if item.url == article.url), 0)
        if not number:
            items.append(SummaryItem(url=article.url, headline=article.title, summary=note.fact, domain=article.source, published_at=article.published_at))
            number = len(items)
        used.add(site(article.source))
        lines.append(f"- {note.fact.rstrip('.')} [{number}]")
    return "\n\nCác trang khác cũng nói:\n" + "\n".join(lines) if lines else ""


def _kept_wishes(state: ResearchState, items: list[SummaryItem]) -> str:
    """What the user asked of the sources and did not get, counted by code: the model does not grade itself."""
    cited = {int(n) for n in re.findall(r"\[(\d{1,2})\]", state.answer)}
    used = [item for number, item in enumerate(items, 1) if number in cited]
    said = ""
    if state.wishes.sites and (count := len({site(i.domain or i.url) for i in used})) < state.wishes.sites:
        said += f"\n\n⚠️ Bạn cần {state.wishes.sites} website, tôi chỉ dùng được {count}: các trang khác bị chặn, trùng ý hoặc lạc đề."
    if state.wishes.official and state.plan and used:
        others = [i.domain for i in used if not is_official(i.domain or i.url, state.plan.domains)]
        if len(others) == len(used):
            said += "\n\n⚠️ Chưa đọc được trang chính thức nào cho câu này, các số trên lấy từ trang khác: kiểm tra lại trước khi dùng."
        elif others:
            said += f"\n\n⚠️ Không phải nguồn chính thức: {', '.join(dict.fromkeys(others))}."
    return said


def lite_plan(query: str, language: str = "vi") -> ResearchPlan:
    """Plan without the LLM for a precise technical question: the question itself, then its content words."""
    words = _content_words(query)
    queries = [query] + ([words] if words and words.casefold() != query.casefold() else [])
    return ResearchPlan(queries=queries[:MAX_PLAN_QUERIES], intent="answer", recency_days=0, language=language,
                        origin="python", question=query)


def quick_research(query: str, max_chars: int = 5000) -> tuple[str, int]:
    """Lite research for another agent: (report text, LLM requests used)."""
    pipeline = ResearchPipeline()
    state, items, dropped = pipeline.run(query, lite=True)
    text = format_report(state, items, dropped)
    return text[:max_chars], int(getattr(state, "llm_calls", 0) or 0)


def run_research(query: str, deep: bool | None = None, history: str = "", asked: str = "", about: str = "") -> str:
    """The answer for the chat, as a ``quick.Reply`` whose button opens the sources."""
    from ....act import current
    from ....quick import Reply
    from ..sources import remember

    text, prefixed = split_deep(query)
    pipeline = ResearchPipeline()
    state, items, dropped = pipeline.run(text, deep=prefixed if deep is None else deep, history=history,
                                         asked=asked, about=about)
    if _debug():
        return format_report(state, items, dropped)
    ctx = current()
    chat_app = ctx is not None and ctx.interface in {"telegram", "web", "schedule"}
    answer = format_compact(state, items, linked=chat_app)
    if not items:
        return answer
    try:
        key = remember(format_sources(state, items, dropped), getattr(ctx, "thread", "") or "")
    except OSError:                          # a full disk must not lose the answer
        return answer
    if chat_app:
        what = "thêm nguồn" if "\nNguồn: " in answer else "trang đã đọc"
        return Reply(answer, buttons=[[(f"📚 Xem {what} ({len(items)})", f"/sources {key}")]])
    return f"{answer}\n(link và chi tiết: `/sources`)"
