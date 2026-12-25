from __future__ import annotations
from dataclasses import dataclass, field
from typing import Any

from .controller.planner import ResearchPlan
from .wishes import Wishes


@dataclass
class Article:
    url: str
    title: str
    snippet: str = ""
    source: str = ""
    published_at: str | None = None
    date_source: str = "unknown"          # search | metadata | unknown
    content: str = ""
    fingerprint: str | None = None        # content hash, used to detect syndicated copies
    corroborating_sources: list[str] = field(default_factory=list)
    heuristic_score: float = 0.0
    relevance_score: float = 0.0
    final_score: float = 0.0
    fetch_error: str | None = None
    links: list[dict[str, str]] = field(default_factory=list)   # outgoing links {url, text} found on the page
    asked_from: str = ""                  # the site the link pointed at, before any redirect
    via: str = ""                         # set when the page was reached by following a link from another page


@dataclass
class Note:
    """One fact the reader extracted from a fetched page (``article`` = index in ``state.articles``)."""
    fact: str
    article: int


@dataclass
class ResearchState:
    query: str
    plan: ResearchPlan | None = None
    intent: str = "digest"
    question: str = ""                    # standalone question (follow-ups rewritten with the conversation)
    history: str = ""                     # recent conversation, for the planner only
    asked: str = ""                       # the user's own words: how long, which form ("liệt kê ngắn gọn")
    wishes: Wishes = field(default_factory=Wishes)        # "nguồn chính thức", "từ 10 website"
    about: str = ""                       # what this hub can do, when the question is about using it
    terms: list[str] = field(default_factory=list)          # ranking: question + planner keywords
    core_terms: list[str] = field(default_factory=list)     # the user's own topic words (relevance gate)
    extra_terms: list[str] = field(default_factory=list)    # planner keywords, e.g. the English names
    search_rounds: int = 0
    fetched_count: int = 0
    max_search_rounds: int = 3
    max_pages: int = 12
    pages_per_round: int = 4
    min_items: int = 5
    deadline_at: float = 0.0
    pending_urls: list[dict[str, str]] = field(default_factory=list)
    follow_urls: list[dict[str, str]] = field(default_factory=list)   # links the reader chose to open next
    seen_urls: set[str] = field(default_factory=set)
    queries_tried: list[str] = field(default_factory=list)
    all_search_results: list[dict[str, str]] = field(default_factory=list)
    search_evidence: list[dict[str, str]] = field(default_factory=list)
    articles: list[Article] = field(default_factory=list)
    fetch_failures: list[dict[str, str]] = field(default_factory=list)
    blocked_domains: set[str] = field(default_factory=set)
    skipped: list[dict[str, str]] = field(default_factory=list)
    actions: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    evidence_level: str = "insufficient"
    evidence_score: float = 0.0
    stop_reason: str = ""
    deep: bool = False                    # /research deep: bigger budgets, more reflection rounds
    gap_checked: bool = False
    gap_queries: list[str] = field(default_factory=list)
    notes: list[Note] = field(default_factory=list)
    reflections: int = 0
    max_reflections: int = 0
    reader_done: bool = False             # the reader judged the question answered
    missing: str = ""                     # what the reader said is still missing
    read_pages: set[int] = field(default_factory=set)      # articles the reader was shown
    makers: list[str] = field(default_factory=list)         # the pages the makers of the named libraries registered
    read_upto: int = 0                    # articles[:read_upto] were already shown to the reader
    answer: str = ""                      # cited synthesis, citations as [n] of the report items
    llm_calls: int = 0

    def compact(self) -> dict[str, Any]:
        """Small, log-friendly summary (no article bodies)."""
        return {
            "query": self.query[:300],
            "question": self.question[:300],
            "intent": self.intent,
            "search_rounds": self.search_rounds,
            "fetched_count": self.fetched_count,
            "pending_count": len(self.pending_urls),
            "article_count": len(self.articles),
            "notes": len(self.notes),
            "reflections": self.reflections,
            "max_search_rounds": self.max_search_rounds,
            "max_pages": self.max_pages,
            "evidence_level": self.evidence_level,
            "stop_reason": self.stop_reason,
            "top_candidates": [
                {"title": a.title[:100], "source": a.source, "published_at": a.published_at}
                for a in sorted(self.articles, key=lambda item: item.final_score, reverse=True)[:5]
            ],
        }
