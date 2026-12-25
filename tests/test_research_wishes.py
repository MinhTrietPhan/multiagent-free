"""Research that keeps to what was asked of the sources, reads a repository as code, and saves the answer as a file. No network."""
import json
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from hub.agents.research import keep, link, node, repo, wishes
from hub.agents.research.collectors import fetch, sites
from hub.agents.research.collectors.search import WebSearchClient
from hub.agents.research.controller import planner
from hub.agents.research.controller.pipeline import PLANNED, ResearchPipeline, _kept_wishes
from hub.agents.research.controller.planner import ResearchPlan
from hub.agents.research.controller.policy import evidence_sufficient
from hub.agents.research.controller.reader import ResearchReader
from hub.agents.research.processors.synthesize import ArticleSummarizer, SummaryItem, key_sentences
from hub.agents.research.state import Article, ResearchState
from hub.agents.research.wishes import Wishes


# ---------------------------------------------------------------------------- what was asked of the sources
@pytest.mark.parametrize(("text", "official", "count"), [
    ("giá API Gemini và OpenAI, lấy nguồn chính thức", True, 0), ("tổng hợp từ 10 website khác nhau về giấc ngủ", False, 10),
    ("so sánh từ ba nguồn", False, 3), ("tổng hợp từ 40 trang web", False, wishes.MOST_SITES), ("giá vàng hôm nay", False, 0), ("tìm 5 framework AI agent", False, 0)])
def test_wishes_are_read_from_the_words(text, official, count):
    assert wishes.read(text) == Wishes(official, count)


def test_one_website_and_the_makers_own_pages():
    assert wishes.site("https://vi.wikipedia.org/wiki/A") == wishes.site("en.wikipedia.org") and wishes.site("https://www.moh.gov.vn/x") == "moh.gov.vn"
    assert wishes.is_official("https://ai.google.dev/pricing", ["google.dev"]) and wishes.is_official("docs.openai.com", ["openai.com"])
    assert not wishes.is_official("https://openai.com.gia-re.vn/x", ["openai.com"]) and not wishes.is_official("https://blog.vn", ["openai.com"])


def test_the_planner_is_told_and_only_whole_addresses_are_kept():
    plain, ten, own = (planner.build_prompt("x", wishes=w) for w in (Wishes(), Wishes(sites=10), Wishes(official=True)))
    assert "NGUỒN CHÍNH THỨC" in own and "NGUỒN CHÍNH THỨC" not in plain and "đủ 14 trang" in ten
    plan = planner.plan_from_payload("x", {"queries": ["x"], "intent": "answer", "pages": ["https://a.com/b", "a.com", "javascript:alert(1)//aaaa", "https://a b.com/x"]})
    assert plan.pages == ["https://a.com/b"]


class Searcher:
    errors: list = []

    def __init__(self, hosts):
        self.hosts = hosts

    def search(self, query):
        return [{"url": f"https://{h}/bai", "title": f"ngủ đủ giấc {h}", "snippet": "ngủ đủ giấc"} for h in self.hosts]


def research(question, plan, hosts, dead=()):
    """The pipeline without a model: what it opens and what it keeps."""
    opened = []

    def read(url):
        opened.append(url)
        if any(d in url for d in dead):
            raise fetch.FetchError("không có", category="not_found")
        return f"Ngủ đủ giấc tốt cho sức khoẻ, theo {url}. " * 30, url, None
    pipeline = ResearchPipeline(searcher=Searcher(hosts), fetcher=read, planner=SimpleNamespace(plan=lambda q: plan),
                                summarizer=ArticleSummarizer(enabled=False), reader=ResearchReader(enabled=False))
    pipeline.workers = 1
    state, items, _dropped = pipeline.run(question)
    return state, items, opened


def test_pages_the_planner_knows_are_opened_first_and_a_wrong_one_costs_nothing():
    plan = ResearchPlan(queries=["ngủ đủ giấc"], intent="answer", origin="test", recency_days=0, pages=["https://biet.org/ngu", "https://sai.org/x"])
    state, _items, opened = research("ngủ đủ giấc có lợi gì", plan, ["a.com", "b.com"], dead=["sai.org"])
    assert opened[:2] == ["https://biet.org/ngu", "https://sai.org/x"]
    assert not any("sai.org" in a.url for a in state.articles) and state.fetched_count == len(state.articles)
    assert next(a for a in state.articles if "biet.org" in a.url).via == PLANNED


def test_ten_websites_means_one_page_of_each():
    hosts = [f"s{n}.com" for n in range(5)] + ["m.s0.com", "vi.s1.com"]
    plan = ResearchPlan(queries=["ngủ đủ giấc"], intent="digest", origin="test", recency_days=0)
    state, _items, _opened = research("tổng hợp từ 5 website khác nhau về ngủ đủ giấc", plan, hosts)
    read = [wishes.site(a.source) for a in state.articles]
    assert state.intent == "answer" and len(set(read)) == 5 == len(read)


def test_official_only_opens_official_pages_first():
    plan = ResearchPlan(queries=["giá api"], intent="answer", origin="test", recency_days=0, domains=["hang.com"], pages=["https://blog.vn/gia", "https://docs.hang.com/gia"])
    state, _items, opened = research("giá api của hãng, nguồn chính thức", plan, ["blog.vn"])
    assert opened[0] == "https://docs.hang.com/gia" and any("site:hang.com" in q for q in state.plan.queries)


def test_what_was_not_kept_is_said_by_code():
    def state(answer, **asked):
        made = ResearchState(query="x")
        made.answer, made.wishes, made.plan = answer, Wishes(**asked), ResearchPlan(queries=["x"], domains=["hang.com"])
        return made
    items = [SummaryItem(url=f"https://{d}/x", headline="a", summary="", domain=d) for d in ("docs.hang.com", "blog.vn", "vi.blog.vn")]
    assert "tôi chỉ dùng được 2" in _kept_wishes(state("a [1] b [2] c [3]", sites=3), items)
    assert _kept_wishes(state("a [1] b [2]", sites=2), items) == ""
    assert "Không phải nguồn chính thức: blog.vn" in _kept_wishes(state("a [1] b [2]", official=True), items)
    assert "Chưa đọc được trang chính thức nào" in _kept_wishes(state("b [2]", official=True), items)
    assert _kept_wishes(state("a [1]", official=True), items) == "" and _kept_wishes(state("b [2]"), items) == ""


def test_not_enough_before_the_wish_is_met():
    def enough(hosts, **asked):
        state = ResearchState(query="ngủ")
        state.intent, state.wishes, state.plan = "answer", Wishes(**asked), ResearchPlan(queries=["ngủ"], domains=["hang.com"], intent="answer")
        state.articles = [Article(title=f"ngủ {h}", url=f"https://{h}/x", source=h, content="ngủ đủ giấc rất tốt. " * 60) for h in hosts]
        return evidence_sufficient(state)[0]
    several = ["a.com", "b.com", "c.com", "d.com"]
    assert enough(several) and not enough(several, sites=5) and not enough(several, official=True) and enough([*several, "docs.hang.com"], official=True)


# ---------------------------------------------------------------------------- pages
def test_html_tables_inside_markdown_become_rows():
    text = fetch.flat_tables("## Standard\n<table>\n<tr>\n<th>Model</th>\n<th>Input</th>\n</tr>\n<tr>\n<td>flash</td>\n<td><b>$0.30</b></td>\n</tr>\n</table>\nhết")
    assert "| Model | Input |" in text and "| flash | $0.30 |" in text and "<t" not in text and text.endswith("hết")
    assert fetch.flat_tables("không có bảng") == "không có bảng"


def test_two_price_tables_keep_their_names():
    text = ("Mở đầu dài dòng. " * 60 + "\n\nStandard\n| flash input | $0.30 |\n| flash output | $2.50 |\n\nBatch\n| flash input | $0.15 |\n\n" + "Kết thúc không liên quan. " * 60)
    picked = key_sentences(text, ["flash", "input"], 500)
    assert picked.index("Standard") < picked.index("$0.30") < picked.index("Batch") < picked.index("$0.15")


# ---------------------------------------------------------------------------- GitHub
def test_popular_frameworks_are_counted_by_stars():
    url = sites.github_search_url("top 5 best AI agent frameworks 2026")
    assert "ai+agent+framework" in url and "best" not in url and sites.github_search_url("top best") == ""
    rows = {"items": [{"full_name": "a/khung", "stargazers_count": 12345, "language": "Python", "pushed_at": "2026-12-01T00:00:00Z", "description": "khung"},
                      {"full_name": "b/cu", "stargazers_count": 99999, "archived": True}]}
    text, _url, _date = sites.read_github_search(url, api=lambda *_a, **_k: rows)
    assert "1. a/khung" in text and "b/cu" not in text
    assert sites.read_github_search("https://github.com/a/b") is None and sites.read_github_search("https://evil.com/search?q=x") is None


def test_github_search_only_for_software():
    client = WebSearchClient(json_fetcher=lambda *_a, **_k: {})
    assert client._search_github("framework AI agent")[0]["backend"] == "github" and client._search_github("tác dụng của ngủ đủ giấc") == []


def test_the_readme_is_left_when_the_api_refuses():
    def refuses(*_a, **_k):
        raise sites.FetchError("limit", category="rate_limited")
    text, _url, _date = sites.read_github("https://github.com/a/b", api=refuses, file=lambda *_a: "GIỚI THIỆU")
    assert "GIỚI THIỆU" in text


FILES = {"pyproject.toml": "[project]\nname='x'\n" * 3, "src/x/signer.py": "class Signer:\n    def sign(self):\n        return 1\n" * 2, "src/x/dai.py": "\n".join(f"def ham_{n}():\n    x = {n}\n" for n in range(900)),
         "tests/test_signer.py": "def test():\n    assert 1\n" * 5, "docs/a.py": "x = 1\n" * 20}


def github(path, **_kw):
    if path.endswith("/repos/a/b"):
        return {"default_branch": "main"}
    return {"tree": [{"type": "blob", "path": p, "size": len(t)} for p, t in FILES.items()] + [{"type": "tree", "path": "src"}]}


SOURCES = {"api": github, "raw": lambda _o, _n, _b, path: FILES[path], "page": lambda _u: ("README CỦA B", "", None)}


def test_a_repository_is_read_as_code():
    assert repo.wants_code("https://github.com/a/b", "phân tích kiến trúc repo này") and not repo.wants_code("https://github.com/a/b", "tóm tắt giúp tôi")
    assert not repo.wants_code("https://example.com/a/b", "phân tích kiến trúc")
    body = repo.material("https://github.com/a/b", "signer làm gì", **SOURCES)
    assert "README CỦA B" in body and '<file path="src/x/signer.py">\n1: class Signer:' in body and '<outline path="src/x/dai.py">' in body and "1: def ham_0():" in body
    assert "x = 0" in body and "    x = 500" not in body                    # a long file: its definitions only, after the first lines
    assert repo.pick([(p, len(t)) for p, t in FILES.items()], "signer")[:2] == ["pyproject.toml", "src/x/signer.py"]
    assert not any(p.startswith(("tests", "docs")) for p in repo.pick([(p, len(t)) for p, t in FILES.items()], "x"))


def test_files_that_are_not_there_are_called_out():
    def model(answer):
        return SimpleNamespace(invoke=lambda _prompt: AIMessage(answer))
    good = repo.analyse("https://github.com/a/b", "module nào làm gì", model("`src/x/signer.py` ký dữ liệu"), **SOURCES)
    bad = repo.analyse("https://github.com/a/b", "module nào làm gì", model("`src/x/ma_hoa.py` mã hoá"), **SOURCES)
    assert "⚠️" not in good and "đừng tin phần đó: src/x/ma_hoa.py" in bad


def test_a_dead_link_is_told_in_plain_words():
    def refuses(_url):
        raise ValueError("không tìm thấy trang a.invalid: link sai, hoặc trang không còn, hoặc máy đang mất mạng")
    said = link.summarize_link("tóm tắt https://a.invalid/x", validator=refuses, enabled=False)
    assert said.startswith("Không mở được link này: không tìm thấy trang a.invalid") and "localhost" not in said


# ---------------------------------------------------------------------------- "… rồi lưu ra file"
@pytest.mark.parametrize(("text", "expected"), [
    ("so sánh httpx và requests rồi lưu ra file word", ("so sánh httpx và requests", "docx")), ("tìm giá vàng hôm nay rồi xuất ra excel", ("tìm giá vàng hôm nay", "xlsx")),
    ("tìm hiểu về giấc ngủ và lưu thành file md", ("tìm hiểu về giấc ngủ", "md")), ("cách lưu file word", ("cách lưu file word", "")), ("file word là gì", ("file word là gì", ""))])
def test_the_words_about_the_file_leave_the_question(text, expected):
    assert keep.split(text)[:2] == expected


ANSWER = "## So sánh\n\nĐoạn **đậm** có nguồn [1](https://a.com/x)\n\n| Thư viện | Kiểu |\n|---|---|\n| httpx | cả hai |\n| requests | đồng bộ |\n\n- ý một\n"


@pytest.fixture
def documents(tmp_path, monkeypatch):
    monkeypatch.setattr("hub.find_files.roots", lambda: {"Documents": [tmp_path / "Documents"], "Desktop": [tmp_path / "Desktop"]})
    for name in ("Documents", "Desktop"):
        (tmp_path / name).mkdir()
    return tmp_path


def test_the_answer_becomes_a_word_file_and_nothing_is_overwritten(documents):
    from hub.documents import extract_text
    first, second = (keep.save(ANSWER, 'so sánh: httpx/requests?', "docx") for _ in range(2))
    assert first.parent.name == "Documents" and first != second and first.is_file() and second.is_file()
    text = extract_text(first)
    assert "httpx" in text and "đồng bộ" in text and "**" not in text and "https://a.com/x" in text


def test_the_table_becomes_excel_and_a_place_is_followed(documents):
    from hub.agents.data.table import load
    made = keep.save(ANSWER, "so sánh", "xlsx", "ngoài desktop")
    table = load(made)
    assert made.parent.name == "Desktop" and table.columns == ["Thư viện", "Kiểu"] and len(table.rows) == 2
    assert keep.save("không có bảng", "x y z", "xlsx").suffix == ".docx" and "không có bảng" in keep.save("không có bảng", "x y z", "txt").read_text(encoding="utf-8")


def test_the_node_researches_without_the_file_words_and_sends_the_file(documents, monkeypatch):
    asked = []
    monkeypatch.setattr(node, "run_research", lambda question, **_kw: asked.append(question) or ANSWER * 3)
    said = node.research_node({"messages": [HumanMessage("/research so sánh httpx và requests rồi lưu ra file word")]})["messages"][-1]
    assert asked and "word" not in json.dumps(asked, ensure_ascii=False) and "📄 Đã lưu vào" in said.content
    assert said.additional_kwargs["hub_reply"]["files"][0].endswith(".docx")
    monkeypatch.setattr(keep, "save", lambda *_a: (_ for _ in ()).throw(PermissionError("x")))
    assert "Chưa lưu được ra file" in node.research_node({"messages": [HumanMessage("/research so sánh httpx và requests rồi lưu ra file word")]})["messages"][-1].content


def test_a_function_is_not_a_missing_file():
    assert repo.names_in("`_CompactJSON.dumps` gọi `json.loads`, xem `src/a.py:12` và `setup.cfg`") == ["src/a.py", "setup.cfg"]


# ---------------------------------------------------------------------------- libraries: their registry knows where they live
def registry(url):
    pages = {"requests": {"info": {"project_urls": {"Documentation": "https://requests.example.org/docs", "Source": "https://github.com/x"}}},
             "httpx": {"info": {"project_urls": None, "home_page": "https://httpx.example.org/"}}, "tron": {"info": {}}}
    name = url.split("/pypi/")[-1].split("/")[0] if "pypi" in url else ""
    if "npmjs" in url:
        return SimpleNamespace(json=lambda: {"homepage": "https://axios.example.org"})
    if name not in pages:
        raise sites.FetchError("không có", category="not_found")
    return SimpleNamespace(json=lambda: pages[name])


def test_the_registry_gives_the_makers_own_pages(monkeypatch):
    from hub.agents.research.collectors import packages
    monkeypatch.setenv("HUB_RESEARCH_PACKAGES", "true")
    question = "so sánh thư viện python requests, httpx, tron và khongco"
    words = ["requests", "httpx", "tron", "khongco", "python", "http client", "aiohttp"]
    assert packages.named(question, words) == ["requests", "httpx", "tron", "khongco"]          # aiohttp was not in the question
    assert packages.homes(question, words, get=registry) == ["https://requests.example.org/docs", "https://httpx.example.org/", "https://pypi.org/project/tron/"]
    assert packages.homes("thư viện axios cho javascript", ["axios"], get=registry) == ["https://axios.example.org"]
    assert packages.homes("tác dụng của ngủ", ["ngủ"], get=registry) == []
    monkeypatch.setenv("HUB_RESEARCH_PACKAGES", "false")
    assert packages.homes(question, words, get=registry) == []


def test_those_pages_are_opened_first(monkeypatch):
    monkeypatch.setattr("hub.agents.research.controller.pipeline.homes", lambda *_a: ["https://requests.example.org/docs"])
    plan = ResearchPlan(queries=["requests"], intent="answer", origin="test", recency_days=0, pages=["https://doan.org/x"], domains=["python-requests.org"])
    state, _items, opened = research("thư viện requests làm được gì", plan, ["a.com"])
    assert opened[0] == "https://requests.example.org/docs" and state.plan.domains[0] == "requests.example.org"
