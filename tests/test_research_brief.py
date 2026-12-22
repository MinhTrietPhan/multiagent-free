"""Research answers in the chat: short, on the question, sources behind a button."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from langchain_core.messages import HumanMessage

from hub import act, quick
from hub.agents.code.report import render_report
from hub.agents.research import node as node_module
from hub.agents.research import sources
from hub.agents.research.controller import pipeline as pipeline_module
from hub.agents.research.controller.planner import ResearchPlan
from hub.agents.research.processors.synthesize import ArticleSummarizer, SummaryItem, _payload, build_prompt, word_limit
from hub.agents.research.reporting.formatter import format_compact, format_sources
from hub.agents.research.state import Article, ResearchState
from hub.registry import AGENTS
from hub.supervisor import keyword_route


@pytest.fixture(autouse=True)
def _data(tmp_path, monkeypatch):
    monkeypatch.setenv("HUB_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("HUB_RESEARCH_DEBUG", raising=False)


def _items(count=6):
    return [SummaryItem(url=f"https://s{i}.vn/a(1)", headline=f"Bài {i}", summary=f"Trang {i} nói gì.", domain=f"s{i}.vn")
            for i in range(1, count + 1)]


def _state(**kw):
    return ResearchState(**{"query": "giá vàng", "plan": ResearchPlan(queries=["q"]), "intent": "answer", "fetched_count": 4,
                            "answer": "130 triệu đồng/lượng [1], thế giới 3.620 USD [2].", **kw})


def test_answer_first_and_one_line_of_sources():
    text = format_compact(_state(), _items(), linked=True)
    assert text.startswith("130 triệu đồng/lượng [1]")
    assert text.endswith("Nguồn: [1 s1.vn](https://s1.vn/a%281%29) · [2 s2.vn](https://s2.vn/a%281%29) · +4")
    assert "Trang 1 nói gì" not in text and "Đã đọc" not in text and "###" not in text
    plain = format_compact(_state(), _items())
    assert plain.endswith("Nguồn: 1 s1.vn · 2 s2.vn · +4")


def test_an_answer_that_cites_nothing_does_not_claim_sources():
    assert format_compact(_state(answer="Không tìm được nguồn tốt, theo hiểu biết chung: A, B."), _items()).endswith("A, B.")


def test_sources_hold_every_page_and_the_statistics():
    text = format_sources(_state(missing="giá tháng 1", warnings=["Bước viết câu trả lời lỗi: X"]), _items())
    assert all(f"https://s{i}.vn/a(1)" in text and f"Trang {i} nói gì." in text for i in range(1, 7))
    assert "Đã đọc 4/12 trang" in text and "Chưa tìm được: giá tháng 1" in text and "lỗi: X" in text


def test_news_list_and_missing_answer():
    news = format_compact(_state(intent="digest", answer="Tổng quan dài dòng."), _items(2), linked=True)
    assert "**1. Bài 1**" in news and "[s1.vn](" in news and "Tổng quan" not in news
    assert "Chưa viết được câu trả lời" in format_compact(_state(answer=""), _items())
    assert "/research deep" in format_compact(_state(answer=""), [])


def _fake_run(monkeypatch, seen=None):
    def run(self, query, deep=False, history="", lite=False, asked="", about=""):
        if seen is not None:
            seen.append((query, asked, about))
        return _state(), _items(), []
    monkeypatch.setattr(pipeline_module.ResearchPipeline, "run", run)


def test_button_opens_the_sources_of_that_answer(monkeypatch):
    _fake_run(monkeypatch)
    ctx = quick.Context("telegram", 5, 5, thread="t1")
    with act.acting(ctx):
        message = node_module.research_node({"messages": [HumanMessage("giá vàng hôm nay")]})["messages"][0]
    reply = act.unpack(message)
    label, command = reply.buttons[0][0]
    assert label == "📚 Xem thêm nguồn (6)" and len(f"q|{command}".encode()) <= 64
    found, arg = quick.find(command)
    assert "https://s6.vn" in found.run(arg, ctx) and not found.uses_llm(arg)
    assert "https://s6.vn" in found.run("", ctx)                                        # typed without an id
    assert "chưa có" in found.run("", quick.Context("telegram", 5, 5, thread="t2"))      # another conversation
    assert found.run("khong-co", ctx) == sources.GONE


def test_terminal_gets_a_command_instead_of_a_button(monkeypatch):
    _fake_run(monkeypatch)
    with act.acting(quick.Context("cli", thread="t1")):
        message = node_module.research_node({"messages": [HumanMessage("giá vàng hôm nay")]})["messages"][0]
    assert "`/sources`" in message.content and not message.additional_kwargs


def test_only_the_last_answers_are_kept():
    keys = [sources.remember(f"nguồn {i}", "t") for i in range(sources.KEEP + 3)]
    ctx = quick.Context("cli", thread="t")
    assert sources.sources_command(keys[0], ctx) == sources.GONE and sources.sources_command("", ctx) == f"nguồn {sources.KEEP + 2}"


def test_the_hub_is_told_to_the_writer_not_searched(monkeypatch):
    seen = []
    _fake_run(monkeypatch, seen)
    asked = "ngách faceless với rpm cao làm được với agent hub của tôi"
    node_module.research_node({"messages": [HumanMessage("reseach " + asked)], "handoff_task": "ngách hợp với AI agent"})
    query, words, about = seen[0]
    assert query == "ngách faceless với rpm cao" and words == asked and "/video" in about
    assert node_module._without_hub("agent hub là gì") == "agent hub là gì"
    assert node_module._without_hub("so sánh agent hub với openclaw") == "so sánh agent hub với openclaw"


def test_length_follows_the_users_words():
    assert word_limit("liệt kê ngắn gọn cụ thể là ngách nào", deep=True) < word_limit("giá vàng hôm nay") \
        < word_limit("cách cài docker") < word_limit("phân tích chi tiết giá vàng")
    assert word_limit("đầu tư ngắn hạn") == word_limit("đầu tư")
    page = [Article(url="https://a.vn/x", title="A", source="a.vn", content="Nội dung. " * 60)]
    prompt = build_prompt("các ngách faceless RPM cao", page, limit=8, article_chars=900, input_chars=9000, intent="answer",
                          asked="liệt kê ngắn gọn cụ thể là ngách nào", about="- /video")
    assert "TỐI ĐA 80 từ" in prompt and "liệt kê ngắn gọn cụ thể là ngách nào" in prompt and "<agent_hub>\n- /video" in prompt
    assert "Số liệu của một ngày KHÔNG trả lời được" in prompt


def test_cited_pages_come_first_and_grouped_citations_work():
    pages = [Article(url=f"https://a{i}.vn/x", title=f"Bài {i}", source=f"a{i}.vn", content=f"Nội dung số {i} về vàng. " * 30,
                     final_score=9 - i) for i in range(1, 5)]
    data = {"answer": "Đáp án [3, 2].", "items": [{"i": i, "summary": f"Trang này đóng góp ý {i}."} for i in (1, 2, 3)]}
    llm = SimpleNamespace(invoke=lambda _prompt: SimpleNamespace(content=json.dumps(data)))
    writer = ArticleSummarizer(llm_factory=lambda _agent: llm, enabled=True)
    items, _ = writer.summarize("giá vàng", pages, intent="answer")
    assert writer.answer == "Đáp án [1][2]." and [i.domain for i in items] == ["a3.vn", "a2.vn", "a1.vn"]


def test_answer_survives_broken_json_and_errors_are_kept():
    assert _payload('{"answer": "ở D:\\Projects\nxong", "items": []}')["answer"] == "ở D:\\Projects\nxong"
    assert _payload('{"answer": "a [1]", "items": [{"i": 1, "summary": "x "y" z"}]}') == {"answer": "a [1]", "items": []}

    def broken(_prompt):
        raise RuntimeError("503 quá tải")
    page = [Article(url="https://a.vn/x", title="A", source="a.vn", content="Nội dung về vàng. " * 60)]
    writer = ArticleSummarizer(llm_factory=lambda _agent: SimpleNamespace(invoke=broken), enabled=True)
    assert writer.summarize("vàng", page, intent="answer")[0] and "503" in writer.error


def test_example_code_is_written_in_chat_not_asked_for_a_project():
    names = [a.name for a in AGENTS]
    assert keyword_route("viết hàm python chuẩn hoá chuỗi về [-1, 1]", names) == "chat"
    assert keyword_route("viết hàm parse_date trong dự án", names) == "code"
    assert keyword_route("viết hàm python chuẩn hoá chuỗi", names, in_project=True) == "code"


def test_news_and_web_questions_go_straight_to_research():
    names = [a.name for a in AGENTS]
    for text in ("tin AI hôm nay", "cho tôi tin bóng đá tuần này", "so sánh FastAPI và Django trên web giúp tôi"):
        assert keyword_route(text, names) == "research", text
    for text in ("đọc tin nhắn hôm nay", "tin học lớp 8 mới nhất", "sửa lỗi hiển thị trên web"):
        assert keyword_route(text, names) != "research", text


def test_the_model_cannot_touch_the_player_unasked():
    why, askable = act.problem("/media next", "tin AI hôm nay", asked="tin AI hôm nay")
    assert why and not askable
    for text in ("bài khác đi", "cho to lên", "tạm dừng", "chuyển bài", "bật tiếp", "không thấy gì hết"):
        assert act.problem("/media next", text, asked=text) == ("", False), text
    asked = "ngách faceless rpm cao làm được với agent hub"
    assert act.problem("/youtube faceless", asked, asked=asked) == ("cần bạn bấm xác nhận", True)
    for text in ("mở sơn tùng mtp", "cho bé xem hoạt hình", "nhạc lofi"):
        assert act.problem("/youtube x", text, asked=text) == ("", False), text
    assert act.problem("/media status", "tin AI hôm nay", asked="tin AI hôm nay") == ("", False)


def test_code_report_is_short_when_all_went_well():
    state = {"project_root": "D:/x", "applied_all": [{"path": "a.py", "action": "modify"}], "backup_dirs": ["D:/x/.hub/b"],
             "check_results": [{"ok": True, "cmd": "pytest -q", "output": ""}], "explore_log": ["read a.py"], "llm_calls": 2,
             "summary_log": [{"round": 1, "summary": "Thêm nút lưu.", "files": ["a.py"]}], "findings": ["a.py: thiếu import"]}
    good = render_report(state)
    assert "Thêm nút lưu." in good and "[OK] pytest -q" in good and "/undo" in good
    assert not any(word in good for word in ("Gemini:", "Đã tự xem", "Python nhận thấy", "git diff", "backup"))
    bad = render_report({**state, "check_results": [{"ok": False, "cmd": "pytest -q", "output": "assert 1 == 2"}]})
    assert "[LỖI] pytest -q" in bad and "assert 1 == 2" in bad and "Gemini: 2/" in bad and "Đã tự xem" in bad


def test_scheduled_research_keeps_its_button():
    from hub.interfaces.telegram.bot import _quick_markup

    assert _quick_markup("chỉ có chữ") is None
    markup = _quick_markup(quick.Reply("x", buttons=[[("📚", "/sources ab")]]))
    assert markup.inline_keyboard[0][0].callback_data == "q|/sources ab"
