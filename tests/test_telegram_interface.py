from hub.interfaces.telegram.bot import parse_agent_message, split_telegram_text


def test_parse_agent_message():
    names = {"qa", "research", "search", "context"}
    assert parse_agent_message("/qa giải thích graph", names) == ("qa", "giải thích graph")
    assert parse_agent_message("/research@my_agent_bot AI news", names) == ("research", "AI news")
    assert parse_agent_message("giải thích graph", names) == (None, "giải thích graph")
    assert parse_agent_message("/unknown x", names) == (None, "/unknown x")


def test_split_telegram_text_preserves_content_and_limit():
    source = ("abc def\n" * 2000).strip()
    chunks = split_telegram_text(source, limit=100)
    assert len(chunks) > 1
    assert all(len(chunk) <= 100 for chunk in chunks)
    assert "".join(chunks).replace(" ", "").replace("\n", "") == source.replace(" ", "").replace("\n", "")


def test_split_telegram_text_empty():
    assert split_telegram_text("   ") == ["Agent Hub không trả về nội dung."]


# ----------------------------------------------------------------------------- inline buttons
from pathlib import Path  # noqa: E402

from hub.agents.code.report import render_approval_prompt, render_diff_page  # noqa: E402
from hub.agents.context.node import MENU  # noqa: E402
from hub.agents.qa.project import _project_list  # noqa: E402
from hub.interfaces.telegram.buttons import buttons_for, decode, encode, question_token  # noqa: E402

CHANGES = [{"path": "src/a.py", "action": "modify", "added": 2, "removed": 1, "diff": "--- a\n+++ b\n+x"},
           {"path": "src/b.py", "action": "create", "added": 3, "removed": 0, "diff": "+++ b\n+y"}]


def answers(rows):
    return [answer for row in rows for _, answer in row]


def test_approval_prompt_gets_apply_cancel_and_diff_buttons():
    prompt = render_approval_prompt({"project_root": "/p", "changes": CHANGES, "diff_text": "+x\n+y",
                                     "proposal": {"analysis": "a", "plan": ["b"]}})
    assert answers(buttons_for(prompt)) == ["y", "n", "diff 1"]


def test_diff_pages_cycle_through_files():
    state = {"changes": CHANGES}
    assert answers(buttons_for(render_diff_page(state, 1))) == ["y", "n", "diff 2"]
    assert answers(buttons_for(render_diff_page(state, 2))) == ["y", "n", "diff 1"]
    assert answers(buttons_for(render_diff_page({"changes": CHANGES[:1]}, 1))) == ["y", "n"]


def test_question_menu_and_project_choice_buttons():
    assert answers(buttons_for("CODE AGENT hỏi bạn:\nthêm nhánh 1D chứ?")) == ["dừng"]
    assert answers(buttons_for(MENU)) == ["1", "2", "3"]
    projects = [Path("/w/agent-hub"), Path("/w/shop"), Path("/w/notes")]
    prompt = "\n".join(["Tìm thấy nhiều dự án phù hợp. Chọn dự án cần làm việc:", *_project_list(projects),
                        "Nhập số, tên dự án hoặc đường dẫn khác; 0 để huỷ."])
    rows = buttons_for(prompt)
    assert answers(rows) == ["1", "2", "3", "0"] and rows[0][0][0] == "1. agent-hub"
    assert buttons_for("Câu trả lời thường, không phải câu hỏi") == []


def test_callback_data_round_trip_and_token_binds_the_question():
    token = question_token("prompt A")
    data = encode("diff 2", token)
    assert decode(data) == (token, "diff 2") and len(data.encode()) <= 64
    assert question_token("prompt A") != question_token("prompt B")       # old buttons cannot answer new prompts
    assert decode("garbage") is None and decode("a||y") is None
