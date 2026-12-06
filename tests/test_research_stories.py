from hub.agents.research.processors.stories import (
    cluster_rows,
    rank_stories,
    representative_rows,
)
from hub.agents.research.ranking.engine import rank_search_rows


def _row(url, title, publisher_url=None, rank=0, published="2026-11-19T08:00:00+00:00"):
    row = {"url": url, "title": title, "snippet": title,
           "published_at": published, "rank": rank}
    if publisher_url:
        row["publisher_url"] = publisher_url
    return row


def test_rows_from_several_publishers_become_one_story():
    rows = [
        _row("https://news.google.com/rss/articles/a", "OpenAI ra mắt GPT-6",
             "https://reuters.com"),
        _row("https://news.google.com/rss/articles/b", "OpenAI chính thức ra mắt GPT-6",
             "https://bbc.com"),
        _row("https://vnexpress.net/gia-vang", "Giá vàng hôm nay"),
    ]

    stories = cluster_rows(rows)

    assert len(stories) == 2
    assert set(stories[0].independent_publishers) == {"reuters.com", "bbc.com"}


def test_multi_publisher_story_outranks_aggregator_only_story():
    rows = [
        # The aggregator copy is fresher and ranked higher, but has no
        # independent publisher behind it.
        _row("https://www.msn.com/a", "OpenAI ra mắt GPT-6", rank=0),
        _row("https://news.google.com/rss/articles/b", "OpenAI ra mắt GPT-6",
             "https://reuters.com", rank=2),
        _row("https://news.google.com/rss/articles/c", "OpenAI ra mắt GPT-6",
             "https://bbc.com", rank=3),
        _row("https://example.com/local", "Giá vàng hôm nay", rank=1),
    ]

    stories = rank_stories(rows, terms=["openai", "gpt"], recency_days=7)

    assert stories[0].title == "OpenAI ra mắt GPT-6"
    assert "msn.com" not in stories[0].independent_publishers


def test_representative_prefers_original_publisher_over_aggregator():
    story = cluster_rows([
        _row("https://www.msn.com/a", "OpenAI ra mắt GPT-6", rank=0),
        _row("https://news.google.com/rss/articles/b", "OpenAI ra mắt GPT-6",
             "https://vnexpress.net", rank=9),
    ])[0]

    chosen = representative_rows(story, terms=["openai"], limit=1)

    assert chosen[0]["publisher_url"] == "https://vnexpress.net"


def test_pre_fetch_ranking_scores_the_real_publisher_not_google_news():
    google_row = _row("https://news.google.com/rss/articles/a", "AI chip mới",
                      "https://vnexpress.net")
    unknown_row = _row("https://unknown.example/a", "AI chip mới")

    ranked = rank_search_rows([unknown_row, google_row], terms=["ai", "chip"])

    assert ranked[0] is google_row
