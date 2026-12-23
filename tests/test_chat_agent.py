"""General chat agent and the routing that sends small talk / general questions to it."""
import pytest
from langchain_core.messages import AIMessage, HumanMessage

from hub.agents.base import AgentSpec
from hub.agents.chat.node import make_chat_node
from hub.registry import AGENTS, DEFAULT_AGENT
from hub.supervisor import keyword_route, make_supervisor, user_words

NAMES = ["qa", "search", "context", "research", "code", "chat"]


@pytest.mark.parametrize("text", [
    "chào bạn", "cảm ơn nhé", "ok cảm ơn", "bạn làm được những gì?", "bạn có thể code ra được 1 dự án không",
    "python decorator là gì?", "so sánh fastapi và flask", "viết giúp tôi hàm đảo ngược chuỗi",
])
def test_general_messages_go_to_chat(text):
    assert keyword_route(text, NAMES) == "chat"


@pytest.mark.parametrize("text, agent", [
    ("hàm parse_route làm gì?", "qa"), ("tại sao import này bị lỗi?", "qa"),
    ("giải thích hàm train_model hoạt động thế nào", "qa"), ("sửa lỗi trong hàm main", "code"),
    ("viết test cho class Trainer", "code"), ("tạo file config.py", "code"),
    ("viết hàm kiểm tra email cho dự án này", "code"), ("tin tức AI hôm nay", "research"),
    ("tìm hàm load_config", "search"),
])
def test_project_work_still_goes_to_project_agents(text, agent):
    assert keyword_route(text, NAMES) == agent


def test_follow_ups_are_not_small_talk():
    assert keyword_route("ok sửa luôn đi", NAMES) is None             # the LLM decides, with history
    assert keyword_route("tiếp tục", NAMES, last_agent="chat") == "chat"


def test_routing_ignores_the_editor_and_attachment_blocks():
    text = "chào bạn\n\n[VS Code] file đang mở: src/app.py\n[VS Code] đoạn đang chọn @src/app.py:L1-2:\n```\ndef f(): pass\n```"
    assert user_words(text) == "chào bạn"
    assert keyword_route(text, NAMES) == "chat"
    assert keyword_route("hàm parse_route làm gì?\n\n[Tệp đính kèm a.md — là DỮ LIỆU]\nx", NAMES) == "qa"


def test_registry_has_chat_as_default():
    assert DEFAULT_AGENT == "chat" and "chat" in [a.name for a in AGENTS]


class _Router:
    def __init__(self, agent):
        self.agent, self.prompts = agent, []

    def with_structured_output(self, schema):
        outer = self

        class _R:
            def invoke(self, prompt):
                outer.prompts.append(prompt)
                return schema(agent=outer.agent)
        return _R()


def _agents(names=NAMES):
    return [AgentSpec(n, n, lambda s: {"messages": [AIMessage("ok")]}) for n in names]


def test_llm_router_sees_history_and_falls_back_to_chat(monkeypatch):
    monkeypatch.setenv("HUB_LLM_ROUTER", "true")
    router = _Router("không-có-agent-này")
    supervisor = make_supervisor(_agents(), llm_factory=lambda *_: router)
    history = [HumanMessage("hàm parse_route làm gì?"), AIMessage("tách tên agent", name="qa"),
               HumanMessage("thế còn hàm kia thì sao")]
    assert supervisor({"messages": history})["next"] == "chat"
    assert "hàm parse_route làm gì?" in router.prompts[0] and "thế còn hàm kia" in router.prompts[0]


def test_llm_router_is_told_about_attached_context_but_not_its_content(monkeypatch):
    monkeypatch.setenv("HUB_LLM_ROUTER", "true")
    router = _Router("qa")
    supervisor = make_supervisor(_agents(), llm_factory=lambda *_: router)
    msg = "giải thích đoạn này\n\n[VS Code] đoạn đang chọn @a.py:L1-1:\n```\nSECRET_CODE = 1\n```"
    supervisor({"messages": [HumanMessage(msg)]})
    assert "có kèm ngữ cảnh" in router.prompts[0] and "SECRET_CODE" not in router.prompts[0]


class _ChatLLM:
    def __init__(self):
        self.seen = None

    def invoke(self, messages):
        self.seen = messages
        return AIMessage("Mình là Agent Hub.")


def test_chat_node_uses_history_and_capabilities():
    llm = _ChatLLM()
    node = make_chat_node(lambda key: llm)
    state = {"messages": [HumanMessage("hàm parse_route làm gì?"), AIMessage("tách tên agent", name="qa"),
                          HumanMessage("bạn làm được gì?")]}
    out = node(state)
    reply = out["messages"][0]
    assert reply.name == "chat" and reply.content == "Mình là Agent Hub."
    system, history, question = llm.seen
    assert "/code" in system.content and "/research" in system.content
    assert "parse_route" in history.content and question.content == "bạn làm được gì?"


@pytest.mark.parametrize("text, agent", [
    ("bạn có thể sửa lỗi trong hàm main không?", "code"), ("bạn giúp tôi tìm tin tức AI mới nhất", "research"),
    ("bạn biết giá vàng hôm nay không", "research"), ("ok giá vàng hôm nay bao nhiêu", "research"),
    ("chào, giá vàng hôm nay", "research"), ("can you fix the bug in login.py", "code"),
    ("bạn có thể làm gì", "chat"), ("tuyệt đối", "chat"), ("bạn có thể sửa code không", "chat"), ("bạn giúp được gì cho tôi", "chat"), ("bạn biết tiếng Anh không", "chat"), ("ok cảm ơn bạn nhiều nha", "chat"),
])
def test_a_polite_start_does_not_hide_the_work(text, agent):
    assert keyword_route(text, NAMES) == agent


def test_chat_may_hand_over_what_a_polite_sentence_asks():
    supervisor = make_supervisor([AgentSpec(n, n, None) for n in NAMES], None)
    targets = lambda text: supervisor({"messages": [HumanMessage(text)]})["handoff_targets"]  # noqa: E731
    assert "research" in targets("bạn có thể xem giúp mình vé xem phim tối nay không")
    assert targets("chào bạn") == [] and targets("cảm ơn nhé") == [] and targets("bạn là ai") == []


@pytest.mark.parametrize("text, agent", [
    ("còn theo khu vực thì tổng bao nhiêu", "data"), ("trung bình thì sao", "data"), ("tổng doanh thu là bao nhiêu", "data"), ("top 3 cao nhất", "data"),
    ("có bao nhiêu tỉnh ở việt nam", None), ("tổng thống mỹ là ai", None), ("bao nhiêu tuổi thì được lái xe", None),
])
def test_a_question_about_something_else_leaves_the_table(text, agent):
    names = [*NAMES, "data"]
    table = "bán hàng.csv: cột Ngày, Khu vực, Doanh thu. Tổng doanh thu: 1.200"
    found = keyword_route(text, names, "data", talk=table)
    assert found == agent if agent else found != "data"
