"""Programming questions: Stack Overflow search + reading through its free API; stricter news-feed matching."""
import pytest

from hub.agents.research.collectors import fetch as rf
from hub.agents.research.collectors.search import WebSearchClient, _matches_query, english_terms, looks_technical


@pytest.mark.parametrize("query, technical, terms", [
    ("pydantic v2 thay dict() bằng gì", True, "pydantic v2 dict"),
    ("vite ERR_REQUIRE_ESM fix", True, "vite ERR_REQUIRE_ESM fix"),
    ("game rắn bị lỗi pygame", True, "game pygame"),
    ("tin hot AI hôm nay", False, None),
    ("giá vàng hôm nay", False, None),
    ("ai là người nhiều follower nhất tiktok", False, None),
])
def test_technical_questions_and_their_searchable_words(query, technical, terms):
    assert looks_technical(query) is technical
    if terms:
        assert english_terms(query) == terms


def so_client(items):
    seen = []

    def fetcher(method, url, params=None, headers=None, body=None, timeout=15):
        seen.append(params)
        return {"items": items}
    return WebSearchClient(backends=["so"], json_fetcher=fetcher), seen


def test_stack_overflow_backend_searches_the_technical_words_only():
    client, seen = so_client([
        {"link": "https://stackoverflow.com/questions/1/x", "title": "Pydantic v2 &quot;dict&quot; deprecated",
         "score": 12, "is_answered": True, "accepted_answer_id": 9, "answer_count": 2, "tags": ["python", "pydantic"],
         "creation_date": 1700000000},
        {"link": "https://stackoverflow.com/questions/2/y", "title": "noise", "score": -3, "is_answered": False}])
    rows = client.search("pydantic v2 thay dict() bằng gì", intent="answer")
    assert seen[0]["q"] == "pydantic v2 dict" and seen[0]["site"] == "stackoverflow"
    assert [r["title"] for r in rows] == ['Pydantic v2 "dict" deprecated']
    assert "câu trả lời được chấp nhận" in rows[0]["snippet"] and rows[0]["published_at"].startswith("2023-11-14")
    assert client.search("tin hot hôm nay", intent="digest") == []          # answers only, technical only
    assert client._search_so("giá vàng hôm nay") == []


def test_one_shared_word_no_longer_matches_a_news_item():
    terms = ["pydantic", "v2", "thay", "dict", "bang"]
    assert not _matches_query({"title": "Kỹ sư thay đổi công việc", "snippet": ""}, terms)
    assert _matches_query({"title": "Pydantic v2 bỏ dict", "snippet": "thay bằng model_dump"}, terms)
    assert _matches_query({"title": "Tin AI mới", "snippet": ""}, ["ai"])


def test_stack_overflow_pages_are_read_through_the_api():
    def api(path, params):
        if path.endswith("/answers"):
            return {"items": [{"score": 3, "body": "<p>Use <code>x</code></p>"},
                              {"score": 50, "is_accepted": True,
                               "body": "<p>Call it:</p><pre><code>m.model_dump()\n</code></pre>"}]}
        return {"items": [{"title": "Replace .dict() in v2", "score": 7, "body": "<p>What replaces <code>.dict()</code>?</p>",
                           "link": "https://stackoverflow.com/questions/42/replace", "creation_date": 1700000000}]}
    text, url, published = rf.fetch_stackoverflow("https://stackoverflow.com/questions/42/replace?x=1", api=api)
    assert url == "https://stackoverflow.com/questions/42/replace" and published.startswith("2023-11-14")
    assert text.index("ĐƯỢC CHẤP NHẬN") < text.index("Use x")                 # accepted answer first
    assert "```\nm.model_dump()" in text and "What replaces .dict()?" in text
    assert rf.fetch_stackoverflow("https://example.com/questions/42") is None
