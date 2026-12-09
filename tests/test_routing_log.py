"""Turns log (route, handoff, requests, seconds) and the few keyword rules taken from real handed-off messages."""
import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import MemorySaver

from hub import build_hub
from hub.agents.base import AgentSpec
from hub.agents.chat.graph import build_chat_graph
from hub.model_router import TRACKER
from hub.supervisor import keyword_route
from hub.usage import UsageLedger, record_turn, routes_report, usage_report

NAMES = ["qa", "search", "context", "research", "code", "chat"]


# ----------------------------------------------------------------------------- keyword rules (real messages)
@pytest.mark.parametrize("text,agent", [
    ("hàm parse_route trong cli.py làm gì? trả lời 2 câu", "qa"),
    ("giải thích dự án hiện tại cho tôi", "qa"),
    ('đọc sơ dự án này "D:\\DarkUntoldStudio\\automation_video"', "qa"),
    ("Phân tích project và giải thích cách các agent phối hợp", "qa"),
    ("dự án này cần thêm chức năng gì cho theo kịp xu hướng bây giờ", "qa"),
    ("hiện dự án đã hoàn thiện chưa", "qa"),
    ("cải thiện game thành 3D thêm nhiều chướng ngại vật, tăng mức độ hoàn thiện của game", "code"),
    ("yêu cầu biên game thành phiên bản 3D", "code"),
    ("ai đang hot trên tiktok", "research"),
    ("model AI hot nhất hiện tại là gì", "research"),
    ("agent hot hiện nay", "research"),
])
def test_patterns_that_were_handed_off_now_route_directly(text, agent):
    assert keyword_route(text, NAMES) == agent


@pytest.mark.parametrize("text,agent", [
    ("decorator là gì", "chat"),
    ("viết hàm đảo ngược chuỗi", "chat"),
    ("cải thiện kỹ năng code thế nào", "chat"),
    ("dạo này mình hơi lười code, có mẹo gì giữ động lực không", None),
    ("nâng cấp python lên 3.12 có nên không", None),
    ("sửa hàm parse trong cli.py", "code"),
])
def test_other_messages_keep_their_route(text, agent):
    assert keyword_route(text, NAMES) == agent


# ----------------------------------------------------------------------------- turns log
@pytest.fixture
def data(tmp_path, monkeypatch):
    monkeypatch.setenv("HUB_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("HUB_TURN_LOG", raising=False)
    monkeypatch.delenv("HUB_LLM_ROUTER", raising=False)
    return tmp_path


class OneReply:
    def __init__(self, reply):
        self.reply = reply

    def invoke(self, messages):
        TRACKER.success("gemini-test", 100, 20)          # what ModelRouter records for a real call
        return AIMessage(self.reply)


def hub(chat_reply):
    def code(state):
        TRACKER.success("gemini-test", 500, 80)
        return {"messages": [AIMessage("đã sửa", name="code")]}
    chat = AgentSpec("chat", "chat", build_chat_graph(llm_factory=lambda key: OneReply(chat_reply),
                                                      tools_provider=lambda: {}))
    return build_hub([chat, AgentSpec("code", "code", code), AgentSpec("qa", "qa", code)],
                     llm_factory=lambda *_: (_ for _ in ()).throw(AssertionError("router")),
                     checkpointer=MemorySaver())


def turn(app, text, forced=None):
    TRACKER.begin_turn()
    out = app.invoke({"messages": [HumanMessage(text)], "forced": forced}, {"configurable": {"thread_id": "t"}})
    agent = out.get("handoff") or out.get("next")
    record_turn(text, agent, "cli")
    return agent


def test_handoff_turn_is_logged_with_route_cost_and_time(data):
    app = hub('```handoff\n{"agent": "code"}\n```')
    assert turn(app, "màn hình đăng nhập hơi xấu, làm lại đi") == "code"
    [row] = UsageLedger().turns()
    assert (row["interface"], row["source"], row["first_agent"], row["handoff"], row["agent"]) == \
        ("cli", "chat", "chat", "code", "code")
    assert row["requests"] == 2 and row["input_tokens"] == 600 and row["seconds"] >= 0 and not row["paused"]


def test_forced_keyword_resume_and_command_sources(data):
    app = hub("Chào bạn")
    turn(app, "xem giúp", forced="qa")
    turn(app, "sửa hàm parse trong cli.py")
    TRACKER.begin_turn()                                   # answer to a pending question: no supervisor
    record_turn("y", "code", "vscode")
    record_turn("/review", "review", "vscode", source="command")
    TRACKER.begin_turn()
    TRACKER.note_route("chat", "code")
    record_turn("đổi màu nút", "code", "telegram", paused=True)
    rows = UsageLedger().turns()
    assert [(r["source"], r["agent"]) for r in rows] == [("forced", "qa"), ("keyword", "code"), ("resume", "code"),
                                                          ("command", "review"), ("chat", "code")]
    assert rows[-1]["paused"] == 1


def test_words_are_redacted_and_log_can_be_turned_off(data, monkeypatch):
    TRACKER.begin_turn()
    record_turn("key của tôi là AIzaSyD-abcdefghijklmnopqrstuvwxyz012345 sao lỗi", "chat", "cli")
    [row] = UsageLedger().turns()
    assert "AIzaSy" not in row["words"]
    monkeypatch.setenv("HUB_TURN_LOG", "false")
    record_turn("không ghi", "chat", "cli")
    assert len(UsageLedger().turns()) == 1


def test_routes_report_gives_the_baseline(data):
    app = hub('```handoff\n{"agent": "code"}\n```')
    turn(app, "màn hình đăng nhập hơi xấu, làm lại đi")
    app = hub("Chào bạn")
    turn(app, "hôm nay thế nào")
    turn(app, "giải thích", forced="qa")
    text = routes_report()
    assert "3 lượt" in text and "Chat tự trả lời 1 · chuyển việc 1 (code 1)" in text
    assert "chat→code" in text and "2.0 request" in text
    assert "→ code" in text and "màn hình đăng nhập" in text
    assert usage_report("routes") == text and "Lượng dùng hôm nay" in usage_report()


def test_empty_report(data):
    assert "Chưa có lượt nào" in routes_report()
