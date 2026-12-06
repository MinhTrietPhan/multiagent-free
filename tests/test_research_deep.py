"""P3: index-based summaries, extractive compression, network caches and the deep mode."""
import json
from types import SimpleNamespace

from hub.agents.research.controller.pipeline import (
    CachedFetcher,
    CachedSearcher,
    ResearchPipeline,
    split_deep,
)
from hub.agents.research.controller.planner import ResearchPlan
from hub.agents.research.processors.synthesize import (
    ArticleSummarizer,
    build_prompt,
    key_sentences,
)
from hub.agents.research.reporting.formatter import format_report
from hub.agents.research.state import Article
from hub.usage import TTLCache


class FakeLLM:
    def __init__(self, payload):
        self.payload = payload
        self.prompts = []

    def invoke(self, prompt):
        self.prompts.append(prompt)
        return SimpleNamespace(content=self.payload)


def _articles(count=4):
    return [
        Article(url=f"https://news.google.com/rss/articles/{'x' * 150}{index}",
                title=f"Unique topic {index} marker{index}",
                source=f"news{index}.com",
                content=f"Đây là nội dung của bài số {index}. " * 30,
                published_at="2026-11-19T08:00:00+00:00", final_score=10 - index)
        for index in range(count)
    ]


LONG = "Tóm tắt đủ dài để vượt qua kiểm tra tối thiểu của bộ lọc nội dung."


# -- summary I/O ---------------------------------------------------------------
def test_prompt_numbers_articles_and_never_sends_urls():
    articles = _articles(3)
    prompt = build_prompt("marker", articles, limit=3, article_chars=800, input_chars=12000)
    assert "[1] news0.com | 2026-11-19 | Unique topic 0" in prompt
    assert "news.google.com" not in prompt and "http" not in prompt


def test_index_based_items_and_dropped_pairs_map_back_to_urls():
    articles = _articles(4)
    payload = json.dumps({
        "items": [{"i": 2, "headline": "B", "summary": LONG}, {"i": "[1]", "summary": LONG},
                  {"i": 9, "summary": LONG}],
        "dropped": [[3, "clickbait"], {"i": 4, "reason": "thin"}],
    })
    summarizer = ArticleSummarizer(llm_factory=lambda _agent: FakeLLM(payload), enabled=True)
    items, dropped = summarizer.summarize("marker", articles)

    assert [item.url for item in items] == [articles[1].url, articles[0].url]
    reasons = {entry["url"]: entry["reason"] for entry in dropped}
    assert reasons[articles[2].url] == "clickbait"
    assert reasons[articles[3].url] == "thin"
    assert reasons["[9]"] == "unknown-url"
    assert summarizer.used_llm is True


def test_key_sentences_keeps_lead_and_query_sentences_within_budget():
    filler = "Câu không liên quan nói về thời tiết. " * 30
    text = ("Mở đầu bài viết giới thiệu bối cảnh chung. " + filler
            + "VinFast bán 12.000 xe điện trong tháng 11. " + filler)
    picked = key_sentences(text, ["vinfast", "xe", "điện"], 300)
    assert picked.startswith("Mở đầu bài viết")
    assert "VinFast bán 12.000 xe điện" in picked
    assert len(picked) <= 300
    assert key_sentences("ngắn gọn", ["x"], 300) == "ngắn gọn"


def test_deep_answer_citations_follow_report_numbering():
    articles = _articles(3)
    payload = json.dumps({
        "answer": "Ý chính từ bài thứ hai [2] và bài đầu [1] . Bài ba [3] bị loại.",
        "items": [{"i": 2, "summary": LONG}, {"i": 1, "summary": LONG}],
        "dropped": [[3, "duplicate"]],
    })
    llm = FakeLLM(payload)
    summarizer = ArticleSummarizer(llm_factory=lambda _agent: llm, enabled=True)
    items, _ = summarizer.summarize("marker", articles, deep=True)

    assert '"answer"' in llm.prompts[0]
    assert summarizer.answer == "Ý chính từ bài thứ hai [1] và bài đầu [2]. Bài ba [news2.com] bị loại."
    assert items[0].url == articles[1].url
    # Non-deep calls never keep a stale answer.
    summarizer.summarize("marker", articles)
    assert summarizer.answer == ""


# -- caches ----------------------------------------------------------------------
def test_fetch_cache_reuses_pages_and_skips_thin_ones(tmp_path):
    calls = []

    def fetcher(url):
        calls.append(url)
        body = "ngắn" if "thin" in url else "Nội dung bài báo đầy đủ. " * 20
        return body, url + "?final", "2026-11-19"

    cached = CachedFetcher(fetcher, ttl=3600, cache=TTLCache(tmp_path / "c.sqlite3"))
    first = cached("https://a.com/x?utm_source=feed")
    second = cached("https://a.com/x")
    assert first == second and calls == ["https://a.com/x?utm_source=feed"]
    assert cached.hits == 1
    cached("https://a.com/thin")
    cached("https://a.com/thin")
    assert calls.count("https://a.com/thin") == 2


def test_search_cache_hides_old_errors_and_never_stores_failures(tmp_path):
    class Client:
        def __init__(self):
            self.calls = 0
            self.errors = []

        def search(self, query):
            self.calls += 1
            if "fail" in query:
                self.errors = ["backend lỗi"]
                return [{"url": "https://partial.com", "title": "p"}]
            self.errors = []
            return [{"url": "https://a.com/1", "title": "A"}]

    client = Client()
    cached = CachedSearcher(client, ttl=600, cache=TTLCache(tmp_path / "s.sqlite3"))
    assert cached.search("AI") == cached.search("  ai ")
    assert client.calls == 1 and cached.hits == 1 and cached.errors == []
    cached.search("fail")
    assert cached.errors == ["backend lỗi"]
    cached.search("fail")
    assert client.calls == 3


def test_default_pipeline_wraps_network_clients_in_caches():
    pipeline = ResearchPipeline(planner=object(), summarizer=object())
    assert isinstance(pipeline.searcher, CachedSearcher)
    assert isinstance(pipeline.fetcher, CachedFetcher)
    injected = ResearchPipeline(searcher="s", fetcher="f", planner=object(), summarizer=object())
    assert injected.searcher == "s" and injected.fetcher == "f"


# -- deep mode -----------------------------------------------------------------
def test_split_deep_prefix():
    assert split_deep("deep so sánh xe điện và xe xăng") == ("so sánh xe điện và xe xăng", True)
    assert split_deep("sâu: lạm phát Việt Nam") == ("lạm phát Việt Nam", True)
    assert split_deep("deepseek ra mắt model mới") == ("deepseek ra mắt model mới", False)


class DeepPlanner:
    def __init__(self):
        self.forced = None
        self.gap_calls = []

    def plan(self, query, force_llm=False):
        self.forced = force_llm
        return ResearchPlan(queries=["xe điện"], intent="digest", origin="llm")

    def gap_queries(self, query, findings, tried, max_queries=2):
        self.gap_calls.append((query, list(findings), list(tried)))
        return ["giá pin xe điện"]


class Searcher:
    def __init__(self):
        self.calls = []
        self.errors = []

    def search(self, query):
        self.calls.append(query)
        slug = len(self.calls)
        return [{"url": f"https://site{slug}{n}.com/a", "title": f"xe điện bài {slug}{n} chủ đề riêng{slug}{n}",
                 "snippet": "xe điện", "published_at": "2026-11-19T07:00:00+00:00"} for n in range(3)]


def _fetch(url):
    return f"Bài viết về xe điện tại {url}. " * 20, url, "2026-11-19T08:00:00+00:00"


def test_deep_run_forces_llm_plan_checks_gaps_and_reports_answer():
    planner = DeepPlanner()
    searcher = Searcher()

    def factory(_agent):
        return FakeLLM(json.dumps({"answer": "Xe điện rẻ dần nhờ giá pin giảm [1].",
                                   "items": [{"i": 1, "summary": LONG}]}))

    pipeline = ResearchPipeline(searcher=searcher, fetcher=_fetch, planner=planner,
                                summarizer=ArticleSummarizer(llm_factory=factory, enabled=True))
    pipeline.workers = 1
    pipeline.min_items = 2
    state, items, dropped = pipeline.run("xe điện", deep=True)

    assert planner.forced is True
    assert len(planner.gap_calls) == 1
    assert "giá pin xe điện" in searcher.calls            # gap query searched even after "enough" evidence
    assert state.deep and state.gap_checked
    assert state.llm_calls == 3                            # plan + gap + summary
    assert state.max_search_rounds == pipeline.max_rounds + pipeline.deep_extra_rounds
    report = format_report(state, items, dropped)
    assert "### Trả lời" in report and "giá pin giảm [1]" in report
    assert "deep" in report and "3 lần gọi LLM" in report


def test_normal_run_has_no_gap_check_and_no_answer():
    planner = DeepPlanner()
    pipeline = ResearchPipeline(searcher=Searcher(), fetcher=_fetch, planner=planner,
                                summarizer=ArticleSummarizer(enabled=False))
    pipeline.workers = 1
    state, items, dropped = pipeline.run("xe điện")
    assert planner.forced is False and planner.gap_calls == []
    assert state.answer == "" and "### Trả lời" not in format_report(state, items, dropped)
