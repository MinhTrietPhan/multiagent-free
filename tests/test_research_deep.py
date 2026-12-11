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
    # A page the answer cites is always listed (even if the model also "dropped" it), so [3] leads somewhere.
    assert summarizer.answer == "Ý chính từ bài thứ hai [1] và bài đầu [2]. Bài ba [3] bị loại."
    assert items[0].url == articles[1].url
    assert [item.url for item in items][2] == articles[2].url
    assert all(entry["url"] != articles[2].url for entry in _)
    # A later call never keeps a stale answer.
    llm.payload = json.dumps({"items": [{"i": 1, "summary": LONG}]})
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
    def __init__(self, intent="digest"):
        self.forced = None
        self.histories = []
        self.intent = intent

    def plan(self, query, force_llm=False, history=""):
        self.forced = force_llm
        self.histories.append(history)
        return ResearchPlan(queries=["xe điện"], intent=self.intent, origin="llm")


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
    links = [{"url": f"{url}/bao-cao-gia-pin-xe-dien.pdf", "text": "Báo cáo giá pin xe điện 2026"},
             {"url": "https://ads.example/x", "text": "Mua ngay"}]
    return f"Bài viết về xe điện tại {url}. " * 20, url, "2026-11-19T08:00:00+00:00", links


class RoutedLLM:
    """Answers reader prompts and summary prompts differently (they share one factory)."""

    def __init__(self, reader_payloads, summary_payload):
        self.reader_payloads = list(reader_payloads)
        self.summary_payload = summary_payload
        self.prompts = []

    def invoke(self, prompt):
        self.prompts.append(prompt)
        if "nhà nghiên cứu đang đọc" in prompt:
            payload = self.reader_payloads.pop(0) if self.reader_payloads else {"enough": True}
            return SimpleNamespace(content=json.dumps(payload))
        return SimpleNamespace(content=json.dumps(self.summary_payload))


def test_deep_run_reads_takes_notes_follows_links_and_answers():
    planner = DeepPlanner()
    searcher = Searcher()
    llm = RoutedLLM(
        reader_payloads=[
            {"notes": [{"n": 1, "fact": "Giá pin giảm 20% trong năm 2026"}, {"n": 99, "fact": "bịa ra"}],
             "enough": False, "missing": "số liệu giá pin", "queries": ["giá pin xe điện"], "follow": ["L1"]},
            {"notes": [], "enough": True},
        ],
        summary_payload={"answer": "Xe điện rẻ dần nhờ giá pin giảm [1].",
                         "items": [{"i": 1, "summary": LONG}]})
    pipeline = ResearchPipeline(searcher=searcher, fetcher=_fetch, planner=planner,
                                summarizer=ArticleSummarizer(llm_factory=lambda _agent: llm, enabled=True))
    pipeline.workers = 1
    pipeline.min_items = 2
    state, items, dropped = pipeline.run("xe điện", deep=True, history="Hỏi: xe điện\nĐáp: ...")

    assert planner.forced is True and planner.histories == ["Hỏi: xe điện\nĐáp: ..."]
    assert state.deep and state.reflections == 2
    assert [note.fact for note in state.notes] == ["Giá pin giảm 20% trong năm 2026"]   # [99] is not a page
    assert any(article.via and article.url.endswith(".pdf") for article in state.articles)   # followed L1
    assert "https://ads.example/x" not in {article.url for article in state.articles}
    assert state.reader_done and "đủ" in state.stop_reason
    assert state.llm_calls == 4                            # plan + 2 reads + answer
    assert state.max_search_rounds == pipeline.max_rounds + pipeline.deep_extra_rounds
    summary_prompt = llm.prompts[-1]
    assert "Giá pin giảm 20% trong năm 2026" in summary_prompt     # notes reach the final answer
    report = format_report(state, items, dropped)
    assert "### Tổng quan" in report and "giá pin giảm [1]" in report
    assert "deep" in report and "4 lần gọi LLM" in report and "mở 1 link nguồn" in report


def test_reader_queries_are_searched_before_planned_fallbacks():
    planner = DeepPlanner(intent="answer")
    searcher = Searcher()
    llm = RoutedLLM(
        reader_payloads=[{"notes": [{"n": 1, "fact": "Pin LFP rẻ hơn NMC"}], "enough": False,
                          "missing": "giá cụ thể", "queries": ["LFP battery price per kWh 2026"]},
                         {"notes": [{"n": 4, "fact": "Giá pin LFP khoảng 60 USD/kWh"}], "enough": True}],
        summary_payload={"answer": "Pin LFP khoảng 60 USD/kWh [2], rẻ hơn NMC [1].",
                         "items": [{"i": 1, "summary": "Nguồn so sánh LFP và NMC."}]})
    pipeline = ResearchPipeline(searcher=searcher, fetcher=_fetch, planner=planner,
                                summarizer=ArticleSummarizer(llm_factory=lambda _agent: llm, enabled=True))
    pipeline.workers = 1
    state, items, dropped = pipeline.run("so sánh pin LFP và NMC xe điện")

    assert searcher.calls[1] == "LFP battery price per kWh 2026"
    assert state.intent == "answer" and state.reader_done
    report = format_report(state, items, dropped)
    assert "### Trả lời" in report and "### Nguồn" in report
    assert "60 USD/kWh [" in report
    assert len(items) == 2                                  # the cited page was added as a source


def test_normal_digest_has_no_reading_step_and_no_answer_without_llm():
    planner = DeepPlanner()
    pipeline = ResearchPipeline(searcher=Searcher(), fetcher=_fetch, planner=planner,
                                summarizer=ArticleSummarizer(enabled=False))
    pipeline.workers = 1
    state, items, dropped = pipeline.run("xe điện")
    assert planner.forced is False and state.reflections == 0
    assert state.answer == "" and "### Trả lời" not in format_report(state, items, dropped)
