"""Memory suggestions: plain rules find a fact, nothing is saved until the user agrees, a "no" is final."""
import io
import json

import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import MemorySaver

from hub import build_hub
from hub.agents.base import AgentSpec
from hub.memory import suggest
from hub.memory.store import MemoryStore


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("HUB_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("HUB_MEMORY_SUGGEST", raising=False)
    return MemoryStore(tmp_path / "data" / "hub.sqlite3")


@pytest.mark.parametrize("message, fact", [
    ("tôi đang dùng Windows 11 và VS Code", "Tôi đang dùng Windows 11 và VS Code"),
    ("Từ giờ trả lời ngắn gọn bằng tiếng Việt nhé", "Từ giờ trả lời ngắn gọn bằng tiếng Việt nhé"),
    ("nhớ là dự án này dùng pnpm chứ không dùng npm", "Dự án này dùng pnpm chứ không dùng npm"),
    ("lưu ý tôi bị mù màu đỏ xanh", "Tôi bị mù màu đỏ xanh"),
    ("tên tôi là Triết", "Tên tôi là Triết"),
    ("Tôi thích code Python hơn JavaScript. Viết hàm sort cho tôi.", "Tôi thích code Python hơn JavaScript"),
    ("luôn chạy test trước khi commit", "Luôn chạy test trước khi commit"),
    ("remember that I deploy on Fridays", "I deploy on Fridays"),
])
def test_lasting_facts_are_found(message, fact):
    assert suggest.find_fact(message) == fact


@pytest.mark.parametrize("message", [
    "sửa lỗi trong file cli.py giúp tôi",          # a task, not a fact
    "tôi muốn thêm nút đăng nhập",
    "tôi dùng lệnh gì để chạy test?",               # questions
    "tôi đang dùng windows đúng không",
    "bạn nhớ hôm trước tôi hỏi gì không",
    "nhớ lưu file trước khi chạy",                  # a one-off reminder
    "đừng sửa file README",                         # this request only
    "/memory add tôi dùng vim",                     # commands are handled by themselves
    "```\ntôi đang dùng x\n```",
])
def test_requests_and_questions_are_not_facts(message):
    assert suggest.find_fact(message) is None


def test_nothing_is_saved_until_accepted(store):
    item = suggest.offer("tôi đang dùng Windows 11", store)
    assert item["scope"] == "user" and item["text"] == "Tôi đang dùng Windows 11"
    assert store.read_user_memory() == ""                                  # only proposed
    message = suggest.decide(item["id"], True, store)
    assert "Đã lưu" in message and "- Tôi đang dùng Windows 11" in store.read_user_memory()
    assert suggest.offer("tôi đang dùng windows 11", store) is None       # already in memory
    assert "đã được xử lý" in suggest.decide(item["id"], True, store)     # one answer per suggestion


def test_declined_is_never_offered_again(store):
    item = suggest.offer("tôi ghét comment dài dòng", store)
    assert "không đề xuất lại" in suggest.decide(item["id"], False, store)
    assert store.read_user_memory() == ""
    assert suggest.offer("Tôi ghét comment dài dòng.", store) is None


def test_a_pending_suggestion_is_not_repeated(store):
    assert suggest.offer("tôi sống ở Đà Nẵng", store)
    assert suggest.offer("tôi sống ở Đà Nẵng", store) is None


def test_about_this_project_goes_to_project_memory(store, tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    item = suggest.offer("ghi nhớ: dự án này dùng pnpm", store, str(root))
    assert item["scope"] == "project" and "proj" in item["where"]
    suggest.decide(item["id"], True, store)
    assert "Dự án này dùng pnpm" in (root / ".hub" / "project_memory.md").read_text(encoding="utf-8")
    assert store.read_user_memory() == ""


def test_secrets_and_the_off_switch(store, monkeypatch):
    fake_key = "AIza" + "SyD-abcdefghijklmnopqrstuvwxyz12345"      # made up; split so GitHub secret scanning does not flag it
    assert suggest.offer(f"nhớ là key của tôi là {fake_key}", store) is None
    monkeypatch.setenv("HUB_MEMORY_SUGGEST", "0")
    assert suggest.offer("tôi đang dùng Linux", store) is None


def test_cli_asks_and_saves_only_on_c(store):
    from hub.cli import offer_memory
    said = []
    offer_memory("tôi đang dùng Arch Linux", store, None, ask=lambda _p: "", say=said.append)
    assert "Có vẻ nên nhớ" in said[0]
    assert store.read_user_memory() == "" and "bỏ qua" in said[-1]
    offer_memory("tôi code bằng Rust", store, None, ask=lambda _p: "c", say=said.append)
    assert "- Tôi code bằng Rust" in store.read_user_memory()


def _echo_app():
    spec = AgentSpec("chat", "chat", lambda state: {"messages": [AIMessage("ok", name="chat")]})
    return build_hub([spec], llm_factory=lambda: (_ for _ in ()).throw(AssertionError("router LLM")),
                     checkpointer=MemorySaver())


def test_vscode_reply_is_followed_by_a_memory_card(store, tmp_path):
    from hub.interfaces.vscode.server import Server
    from hub.interfaces.vscode.session import HubSession
    session = HubSession(app=_echo_app(), store=store)
    events = []
    session.send("c1", "/chat từ giờ trả lời ngắn gọn thôi", events.append)
    kinds = [e["type"] for e in events]
    assert kinds.index("memory_offer") > kinds.index("reply")
    card = events[kinds.index("memory_offer")]
    assert store.read_user_memory() == ""

    out = io.StringIO()
    Server(out, session).handle({"id": 7, "method": "memory", "params": {"id": card["id"], "accept": True}})
    result = json.loads(out.getvalue().splitlines()[0])
    assert result["type"] == "result" and "Đã lưu" in result["text"]
    assert "Từ giờ trả lời ngắn gọn thôi" in store.read_user_memory()


def test_telegram_turn_keeps_one_offer_for_the_buttons(store, tmp_path):
    from hub.interfaces.telegram.bot import TelegramHub, TelegramSessionStore
    hub = TelegramHub(_echo_app(), store, TelegramSessionStore(tmp_path))
    assert hub.run_message(1, 2, "/chat tôi đang dùng macOS").startswith("ok")
    item = hub.take_memory_offer(1, 2)
    assert item and item["text"] == "Tôi đang dùng macOS"
    assert hub.take_memory_offer(1, 2) is None                              # sent once
    assert "Đã lưu" in hub.decide_memory(item["id"], True)
    hub.run_scheduled(1, 2, "/chat tôi đang dùng Fedora")                    # schedules never suggest
    assert hub.take_memory_offer(1, 2) is None

