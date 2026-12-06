"""Story-level clustering for search candidates.

Modern research agents group candidate URLs into *stories* before spending
fetch budget. That gives two benefits:

* a hot story is one that several independent publishers cover, not the single
  freshest SEO page;
* one round fetches one representative per story instead of five copies.

Clustering is deterministic (title token overlap) so it is cheap and testable.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from urllib.parse import urlparse

from ..ranking.engine import coverage, recency_score, tokens
from .deduplicate import same_story
from .source_quality import host_of, is_aggregator, source_score

# Search engines and RSS feeds sometimes return category/landing pages instead
# of articles. Their body is navigation boilerplate, so they never make a story.
LISTING_TITLES = {
    "tin tuc", "tin tuc 24h", "tin moi", "tin moi nhat", "trang chu",
    "latest news", "news", "home",
}
LISTING_PATHS = {"/", "/rss", "/feed", "/tin-tuc-24h", "/tin-tuc"}


def _fold(text: str) -> str:
    decomposed = unicodedata.normalize("NFD", text or "")
    return " ".join(re.findall(r"[\w]+", "".join(
        ch for ch in decomposed if unicodedata.category(ch) != "Mn").casefold()))


def is_listing_row(row: dict) -> bool:
    """True for category/home pages that should never be fetched as an article."""
    if _fold(row.get("title", "")) in LISTING_TITLES:
        return True
    path = (urlparse(row.get("url", "")).path or "/").rstrip("/") or "/"
    return path in LISTING_PATHS


def publisher_host(row: dict) -> str:
    """Real publisher host; Google News rows keep the original in publisher_url."""
    return host_of(row.get("publisher_url") or row.get("url", ""))


def quality_url(row: dict) -> str:
    return row.get("publisher_url") or row.get("url", "")


@dataclass
class Story:
    title: str
    rows: list[dict] = field(default_factory=list)
    score: float = 0.0
    relevance: float = 0.0
    freshness: float = 0.0
    quality: float = 0.0
    diversity: float = 0.0

    @property
    def publishers(self) -> list[str]:
        seen: list[str] = []
        for row in self.rows:
            host = publisher_host(row)
            if host and host not in seen:
                seen.append(host)
        return seen

    @property
    def independent_publishers(self) -> list[str]:
        return [host for host in self.publishers if not is_aggregator(f"https://{host}")]

    def add(self, row: dict) -> None:
        self.rows.append(row)


def cluster_rows(rows: list[dict]) -> list[Story]:
    stories: list[Story] = []
    for row in rows:
        title = row.get("title") or row.get("url", "")
        for story in stories:
            if same_story(title, story.title):
                story.add(row)
                break
        else:
            stories.append(Story(title=title, rows=[row]))
    return stories


def story_score(story: Story, terms: list[str], recency_days: int = 7,
                preferred_domains: list[str] | None = None) -> float:
    story.relevance = max(
        coverage(tokens(f"{row.get('title', '')} {row.get('snippet', '')}"), terms)
        for row in story.rows
    )
    freshness_values = [recency_score(row.get("published_at"), recency_days)
                        for row in story.rows]
    known = [value for value in freshness_values if value is not None]
    story.freshness = max(known) if known else 0.15
    story.quality = max(source_score(quality_url(row)) for row in story.rows)

    independent = story.independent_publishers
    story.diversity = min(1.0, len(independent) / 3.0)
    if preferred_domains:
        if any(host == domain or host.endswith("." + domain)
               for host in independent for domain in preferred_domains):
            story.quality = min(1.0, story.quality + 0.05)

    ranks = [int(row.get("rank", 50)) for row in story.rows]
    rank_prior = max(0.0, 1.0 - min(ranks) / 20.0)
    score = (0.35 * story.relevance + 0.25 * story.freshness
             + 0.15 * story.quality + 0.15 * story.diversity
             + 0.10 * rank_prior)
    if not independent:                  # aggregator-only: never "hot" by itself
        score -= 0.15
    story.score = round(score, 4)
    return story.score


def rank_stories(rows: list[dict], terms: list[str], recency_days: int = 7,
                 preferred_domains: list[str] | None = None) -> list[Story]:
    stories = cluster_rows(rows)
    for story in stories:
        story_score(story, terms, recency_days, preferred_domains)
    return sorted(stories, key=lambda item: item.score, reverse=True)


def representative_rows(story: Story, terms: list[str], recency_days: int = 7,
                        limit: int = 1) -> list[dict]:
    """Pick the best row(s) for one story, preferring original publishers."""
    def row_key(row: dict) -> tuple:
        fresh = recency_score(row.get("published_at"), recency_days) or 0.0
        relevance = coverage(tokens(f"{row.get('title', '')} {row.get('snippet', '')}"), terms)
        return (
            0 if is_aggregator(quality_url(row)) else 1,
            source_score(quality_url(row)),
            relevance,
            fresh,
            -int(row.get("rank", 50)),
        )

    ordered = sorted(story.rows, key=row_key, reverse=True)
    chosen: list[dict] = []
    publishers: set[str] = set()
    for row in ordered:
        host = publisher_host(row)
        if host and host in publishers:
            continue
        chosen.append(row)
        publishers.add(host)
        if len(chosen) >= max(1, limit):
            break
    return chosen
