"""Agentic research: answer intent, reader loop, links, PDFs, tables, intent-aware search, context."""
import json
from types import SimpleNamespace

from langchain_core.messages import AIMessage, HumanMessage

from hub.agents.research.collectors import fetch as fetch_module
from hub.agents.research.collectors.search import WebSearchClient
from hub.agents.research.controller.pipeline import CachedSearcher, ResearchPipeline, unpack_fetch
from hub.agents.research.controller.planner import ResearchPlan
from hub.agents.research.controller.reader import ResearchReader, candidate_links
from hub.agents.research.processors.source_quality import official_boost, source_score
from hub.agents.research.processors.synthesize import ArticleSummarizer, SummaryItem, key_sentences
from hub.agents.research.reporting.formatter import format_report
from hub.agents.research.state import Article, Note, ResearchState
from hub.usage import TTLCache


# -- fetch: tables, links, PDF -----------------------------------------------------------
def test_extract_text_keeps_table_rows():
    rows = "".join(f"<tr><td>Gói {n}</td><td>{n * 100}.000 đồng</td></tr>" for n in range(1, 4))
    html = ("<html><body><article><h1>Bảng giá cước</h1>"
            + "<p>Bảng giá cước di động mới nhất được áp dụng từ tháng này cho toàn bộ khách hàng. </p>" * 3
            + f"<table>{rows}</table></article></body></html>")
    text = fetch_module.extract_text(html)
    assert "300.000 đồng" in text


def test_extract_links_keeps_content_links_and_skips_junk():
    html = """
      <a href="/docs/install">Hướng dẫn cài đặt chi tiết</a>
      <a href="https://example.org/report-2026.pdf">Báo cáo năm 2026</a>
      <a href="mailto:a@b.c">Liên hệ</a>
      <a href="https://facebook.com/sharer/sharer.php?u=x">Chia sẻ</a>
      <a href="/login">Đăng nhập tài khoản</a>
      <a href="#top">Lên đầu</a>
      <a href="/img/a.png">Ảnh minh hoạ lớn</a>
    """
    links = fetch_module.extract_links(html, "https://site.com/page")
    urls = [link["url"] for link in links]
    assert urls == ["https://site.com/docs/install", "https://example.org/report-2026.pdf"]
    assert links[1]["text"] == "Báo cáo năm 2026"


def test_fetch_page_reads_pdf_and_html_with_links(monkeypatch):
    monkeypatch.setattr(fetch_module, "fetch_raw", lambda url, **_kw: (
        b"%PDF-1.7 ...", url, "application/pdf", "utf-8"))
    monkeypatch.setattr(fetch_module, "extract_pdf_text", lambda data: "Nội dung báo cáo PDF " * 20)
    text, final_url, published, links = fetch_module.fetch_page("https://gov.vn/bao-cao.pdf")
    assert text.startswith("Nội dung báo cáo PDF") and links == [] and published is None

    html = ('<html><head><meta property="article:published_time" content="2026-11-18T10:00:00+00:00"></head>'
            "<body><article>" + "<p>Đoạn văn bài viết đủ dài để trích xuất nội dung chính xác. </p>" * 10
            + '<a href="https://nguon.vn/goc">Nguồn gốc thông tin</a></article></body></html>')
    monkeypatch.setattr(fetch_module, "fetch_raw", lambda url, **_kw: (
        html.encode("utf-8"), url, "text/html; charset=utf-8", "utf-8"))
    text, final_url, published, links = fetch_module.fetch_page("https://bao.vn/a")
    assert "Đoạn văn bài viết" in text
    assert published.startswith("2026-11-18")
    assert links == [{"url": "https://nguon.vn/goc", "text": "Nguồn gốc thông tin"}]


def test_unpack_fetch_accepts_every_fetcher_shape():
    assert unpack_fetch(("t", "u"), "x") == ("t", "u", None, [])
    assert unpack_fetch(("t", "u", "d"), "x") == ("t", "u", "d", [])
    assert unpack_fetch(("t", "u", "d", [{"url": "l"}]), "x") == ("t", "u", "d", [{"url": "l"}])
    assert unpack_fetch(["t", "u", "d"], "x") == ("t", "u", "d", [])           # cached as a JSON list


def test_key_sentences_keeps_matching_table_rows():
    text = ("Giới thiệu chung về các gói cước. " * 40 + "\n| Gói | Giá |\n|---|---|\n| ST90 | 90.000 đồng |\n"
            + "| Khác | 10.000 đồng |\n" + "Phần kết thúc không liên quan. " * 40)
    picked = key_sentences(text, ["st90"], 400)
    assert "| ST90 | 90.000 đồng |" in picked


# -- search --------------------------------------------------------------------------------
class _Client(WebSearchClient):
    def __init__(self, rows_by_backend, **kwargs):
        super().__init__(**kwargs)
        self.rows_by_backend = rows_by_backend
        self.used = []

    def _run_backend(self, backend, query, intent, recency_days):
        self.used.append(backend)
        return [dict(row) for row in self.rows_by_backend.get(backend, [])]


def _rows(prefix, count):
    return [{"url": f"https://{prefix}{n}.com/a", "title": f"{prefix} {n}"} for n in range(count)]


def test_answer_intent_skips_news_feeds_unless_the_web_index_is_empty():
    client = _Client({"ddgs": _rows("web", 4), "rss": _rows("news", 3)}, backends=["ddgs", "rss", "vnrss"])
    assert len(client.search("cách cài CUDA", intent="answer")) == 4
    assert client.used == ["ddgs"]

    empty = _Client({"ddgs": [], "rss": _rows("news", 3)}, backends=["ddgs", "rss"])
    assert len(empty.search("cách cài CUDA", intent="answer")) == 3
    assert empty.used == ["ddgs", "rss"]

    digest = _Client({"ddgs": _rows("web", 2), "rss": _rows("news", 2)}, backends=["ddgs", "rss"])
    digest.search("tin AI", intent="digest")
    assert digest.used == ["ddgs", "rss"]


def test_api_backends_are_added_first_when_their_key_is_set(monkeypatch):
    monkeypatch.setenv("BRAVE_API_KEY", "k")
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    monkeypatch.delenv("HUB_RESEARCH_SEARCH_BACKENDS", raising=False)
    assert WebSearchClient().backends[:2] == ["brave", "ddgs"]
    assert WebSearchClient(backends=["ddgs"]).backends == ["ddgs"]          # explicit list wins


def test_brave_backend_parses_results_and_freshness(monkeypatch):
    monkeypatch.setenv("BRAVE_API_KEY", "secret")
    calls = []

    def fake_json(method, url, *, params=None, headers=None, body=None, timeout=15):
        calls.append((method, params, headers))
        return {"web": {"results": [{"url": "https://docs.x.org/a", "title": "<b>Docs</b> A",
                                     "description": "Mô tả", "extra_snippets": ["thêm"],
                                     "page_age": "2026-11-01T00:00:00"}]}}

    client = WebSearchClient(backends=["brave"], json_fetcher=fake_json)
    rows = client.search("x docs", intent="answer", recency_days=7)
    assert rows[0]["url"] == "https://docs.x.org/a" and rows[0]["title"] == "Docs A"
    assert rows[0]["snippet"] == "Mô tả thêm" and rows[0]["backend"] == "brave"
    assert calls[0][1]["freshness"] == "pw" and calls[0][2]["X-Subscription-Token"] == "secret"


def test_search_cache_separates_intents(tmp_path):
    class Client:
        errors = []

        def __init__(self):
            self.calls = []

        def search(self, query, intent=None, recency_days=None):
            self.calls.append((query, intent, recency_days))
            return [{"url": f"https://{intent}.com", "title": "t"}]

    client = Client()
    cached = CachedSearcher(client, ttl=600, cache=TTLCache(tmp_path / "s.sqlite3"))
    cached.search("AI", intent="digest", recency_days=7)
    cached.search("AI", intent="answer", recency_days=0)
    cached.search("AI", intent="answer", recency_days=0)
    assert client.calls == [("AI", "digest", 7), ("AI", "answer", 0)] and cached.hits == 1


# -- source quality --------------------------------------------------------------------------
def test_reference_and_official_sites_score_well():
    assert source_score("https://docs.python.org/3/library/asyncio.html") >= 0.9
    assert source_score("https://vi.wikipedia.org/wiki/X") >= 0.8
    assert source_score("https://thuvienphapluat.gov.vn/x") >= 0.85
    assert source_score("https://docs.somevendor.io/x") >= 0.75
    assert source_score("https://www.pinterest.com/pin/1") < 0.3
    assert official_boost("https://fastapi.tiangolo.com/tutorial", ["fastapi", "django"]) > 0
    assert official_boost("https://blog.random.com/fastapi-vs-django", ["fastapi"]) == 0


# -- reader ----------------------------------------------------------------------------------
def _page(url, title, content="Nội dung trang đủ dài về pin xe điện LFP. " * 20, links=None, source=None):
    return Article(url=url, title=title, source=source or url.split("/")[2], content=content,
                   links=links or [])


def test_candidate_links_prefer_relevant_and_pdf_links():
    page = _page("https://a.com/x", "Pin LFP", links=[
        {"url": "https://a.com/menu", "text": "Trang chủ"},
        {"url": "https://iea.org/battery-report.pdf", "text": "Global EV Outlook"},
        {"url": "https://b.com/lfp-gia", "text": "Giá pin LFP mới nhất"},
        {"url": "https://seen.com/lfp", "text": "Pin LFP"},
    ])
    links = candidate_links([(1, page)], ["lfp", "pin"], seen={"https://seen.com/lfp"}, blocked=set())
    urls = [link["url"] for link in links]
    assert urls[0] == "https://b.com/lfp-gia" or urls[0] == "https://iea.org/battery-report.pdf"
    assert "https://a.com/menu" not in urls and "https://seen.com/lfp" not in urls
    assert links[0]["from"] == 1 and links[0]["parent"] == "https://a.com/x"


def test_reader_parses_notes_queries_and_follow_choices():
    payload = {"notes": [{"n": 1, "fact": "LFP giá khoảng 60 USD/kWh"}, {"n": 7, "fact": "không có trang 7"},
                         {"n": 1, "fact": "Ghi chú cũ đã có"}],
               "enough": False, "missing": "giá NMC", "queries": ["NMC price 2026", "đã tìm"],
               "follow": ["L2", "L9", "x"]}
    llm = SimpleNamespace(invoke=lambda prompt: SimpleNamespace(content="```json\n" + json.dumps(payload) + "\n```"))
    reader = ResearchReader(llm_factory=lambda _agent: llm, enabled=True)
    links = [{"url": "https://l1.com", "text": "a", "from": 1, "parent": "p"},
             {"url": "https://l2.com", "text": "b", "from": 1, "parent": "p"}]
    verdict = reader.read("giá pin", "answer", [(1, _page("https://a.com/x", "Pin"))],
                          [Note(fact="Ghi chú cũ đã có", article=0)], ["đã tìm"], links, "2 lượt", ["pin"])
    assert [(note.fact, note.article) for note in verdict.notes] == [("LFP giá khoảng 60 USD/kWh", 0)]
    assert verdict.queries == ["NMC price 2026"]
    assert verdict.follow == [links[1]] and verdict.missing == "giá NMC" and verdict.enough is False


def test_reader_failure_falls_back_to_deterministic_rules():
    def broken(_agent):
        raise RuntimeError("quota")

    class Searcher:
        errors = []

        def search(self, query):
            return [{"url": f"https://s{n}.com/{query[:3]}", "title": f"pin xe điện trang {n} {query}",
                     "snippet": "pin xe điện"} for n in range(4)]

    plan = ResearchPlan(queries=["pin xe điện"], intent="answer", origin="test", recency_days=0)
    pipeline = ResearchPipeline(searcher=Searcher(),
                                fetcher=lambda url: ("Pin xe điện LFP. " * 30, url, None),
                                planner=SimpleNamespace(plan=lambda q: plan),
                                summarizer=ArticleSummarizer(enabled=False),
                                reader=ResearchReader(llm_factory=broken, enabled=True))
    pipeline.workers = 1
    state, items, _dropped = pipeline.run("pin xe điện")
    assert any("Bước đọc lỗi" in warning for warning in state.warnings)
    assert state.reflections == 0 and state.max_reflections == 0
    assert "đủ" in state.stop_reason and items


# -- report ------------------------------------------------------------------------------------
def test_answer_report_puts_the_answer_first_and_lists_numbered_sources():
    state = ResearchState(query="thế còn giá của nó?", question="Giá iPhone 17 Pro tại Việt Nam",
                          intent="answer", fetched_count=5, max_pages=14, search_rounds=2,
                          answer="Giá khởi điểm **30 triệu đồng** [1], bản 1TB 45 triệu [2].",
                          missing="giá bản 2TB", notes=[Note("a", 0)])
    items = [SummaryItem(url=f"https://s{i}.vn/a", headline=f"Bảng giá {i}", summary="Bảng giá chính hãng.",
                         domain=f"s{i}.vn") for i in (1, 2)]
    report = format_report(state, items)
    assert report.startswith("## 🔎 Giá iPhone 17 Pro tại Việt Nam")
    assert report.index("### Trả lời") < report.index("### Nguồn") < report.index("**[1] Bảng giá 1**")
    assert "Còn thiếu: giá bản 2TB" in report and "1 ghi chú" in report
    assert "2 nguồn" in report


# -- conversation context ------------------------------------------------------------------------
def test_research_node_uses_handoff_task_history_and_strips_prefixes(monkeypatch):
    from hub.agents.research import node as node_module

    calls = []
    monkeypatch.setattr(node_module, "run_research",
                        lambda question, history="", **more: calls.append((question, history, more)) or "ok")
    state = {"messages": [HumanMessage("iPhone 17 Pro có gì mới"), AIMessage("Chip A19…", name="research"),
                          HumanMessage("thế còn giá của nó?")],
             "handoff_task": "giá iPhone 17 Pro tại Việt Nam"}
    node_module.research_node(state)
    assert calls[0][0] == "giá iPhone 17 Pro tại Việt Nam"
    assert "iPhone 17 Pro có gì mới" in calls[0][1]
    assert calls[0][2] == {"asked": "thế còn giá của nó?", "about": ""}         # the writer also gets the user's own words

    node_module.research_node({"messages": [HumanMessage("research so sánh FastAPI và Django")]})
    assert calls[1][0] == "so sánh FastAPI và Django"


def test_chat_handoff_block_can_carry_a_research_task():
    from hub.agents.chat.graph import parse_handoff_block

    reply = '```handoff\n{"agent": "research", "task": "giá  iPhone 17 Pro"}\n```'
    assert parse_handoff_block(reply, ["research"]) == ("research", "giá iPhone 17 Pro")
    assert parse_handoff_block(reply, ["code"]) == ("", "")


def test_unwrap_result_url_decodes_bing_and_ddg_and_drops_relative_links():
    from hub.agents.research.collectors.search import unwrap_result_url

    bing = "https://www.bing.com/ck/a?!&&p=abc&u=a1aHR0cHM6Ly9mYXN0YXBpLnRpYW5nb2xvLmNvbS8&ntb=1"
    assert unwrap_result_url(bing) == "https://fastapi.tiangolo.com/"
    assert unwrap_result_url("//duckduckgo.com/l/?uddg=https%3A%2F%2Fdocs.python.org%2F3%2F&rut=x") == \
        "https://docs.python.org/3/"
    assert unwrap_result_url("/go/v1/AblpLpvUsz") == ""
    assert unwrap_result_url("https://a.com/x") == "https://a.com/x"


def test_wiki_backend_is_used_for_questions_only(monkeypatch):
    monkeypatch.delenv("HUB_RESEARCH_SEARCH_BACKENDS", raising=False)
    monkeypatch.delenv("BRAVE_API_KEY", raising=False)
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    calls = []

    def fake_json(method, url, *, params=None, headers=None, body=None, timeout=15):
        calls.append(url)
        return {"query": {"search": [{"title": "Django (web framework)", "snippet": "<span>Django</span> là"}]}}

    client = WebSearchClient(json_fetcher=fake_json)
    assert client.backends[-4:] == ["wiki", "hn", "so", "github"]
    client._run_backend = lambda backend, *a: (calls.append(backend) or []) if backend != "wiki" \
        else WebSearchClient._run_backend(client, backend, *a)
    rows = client.search("so sánh FastAPI và Django", intent="answer")
    assert rows[0]["url"] == "https://vi.wikipedia.org/wiki/Django_(web_framework)"
    assert "https://en.wikipedia.org/w/api.php" in calls            # Vietnamese question: vi + en
    calls.clear()
    client.search("tin AI hôm nay", intent="digest")
    assert "wiki" not in calls and not any("wikipedia" in str(c) for c in calls)


def test_real_article_that_embeds_recaptcha_is_not_an_anti_bot_page():
    from hub.agents.research.collectors.fetch import FetchError, extract_text

    article = ("<html><head><script src='https://www.google.com/recaptcha/api.js'></script></head><body><article>"
               + "".join(f"<p>Django là framework web Python đầy đủ tính năng, đoạn số {n} nói về ORM, "
                         f"trang quản trị và hệ thống xác thực có sẵn trong phiên bản {n}.</p>" for n in range(20))
               + "<form>captcha</form></article></body></html>")
    assert "Django là framework" in extract_text(article)
    try:
        extract_text("<html><body><p>Verify you are human</p><div class='captcha'></div></body></html>")
    except FetchError as exc:
        assert exc.category == "access_challenge"
    else:
        raise AssertionError("a short challenge page must still be rejected")


def test_gate_needs_a_user_topic_word_or_two_planner_keywords():
    from hub.agents.research.controller.pipeline import on_topic
    from hub.agents.research.ranking.engine import tokens

    state = ResearchState(query="so sánh FastAPI và Django", core_terms=["fastapi", "django"],
                          extra_terms=["python", "web", "framework", "orm"])
    assert on_topic(tokens("Django ORM tutorial"), state)
    assert on_topic(tokens("Python web framework benchmarks 2026"), state)      # two keywords
    assert not on_topic(tokens("Python 3.14 phát hành"), state)                 # one generic keyword
    assert not on_topic(tokens("Doanh nghiệp công nghệ số phát triển web"), state)
