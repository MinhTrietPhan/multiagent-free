"""The conversation in the terminal, line by line: commands, code that answers, an agent, a new thread (no model)."""
from contextlib import nullcontext

import pytest
from hub import cli, quick
from hub.memory.store import MemoryStore
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from hub.state import HubState


@pytest.fixture
def repl(monkeypatch):
    graph = StateGraph(HubState)
    graph.add_node("chat", lambda state: {"messages": [AIMessage(f"trả lời: {state['messages'][-1].content}", name="chat")], "next": "chat"})
    graph.add_edge(START, "chat")
    graph.add_edge("chat", END)
    monkeypatch.setattr(cli, "offer_memory", lambda *_a: None)
    monkeypatch.setattr(cli.act, "acting", lambda _ctx: nullcontext())
    return cli.Repl(graph.compile(checkpointer=MemorySaver()), MemoryStore())


def lines(monkeypatch, *said):
    left = iter(said)
    monkeypatch.setattr(cli, "read_message", lambda _prompt: next(left))


def test_a_whole_conversation(repl, monkeypatch, capsys):
    lines(monkeypatch, "/help", "", "/khongco", "câu hỏi một", "câu hỏi hai", "/history", "/code", "exit")
    repl.run()
    shown = capsys.readouterr().out
    assert "Agent Hub" in shown and 'Không có lệnh/agent "/khongco"' in shown
    assert "trả lời: câu hỏi một" in shown and "user: câu hỏi hai" in shown and "Thêm nội dung sau /code" in shown


def test_reset_opens_a_new_thread_and_code_answers_first(repl, monkeypatch, capsys):
    before = repl.thread_id
    monkeypatch.setattr(quick, "natural", lambda text, _ctx: "xong ngay" if text == "nhắc tôi" else None)
    lines(monkeypatch, "/reset", "nhắc tôi", "/remember", "/tool", "/tools", "/skills", "/usage", "/privacy", "/undo", "exit")
    repl.run()
    shown = capsys.readouterr().out
    assert repl.thread_id != before and "Đã bắt đầu thread mới" in shown and "xong ngay" in shown and "trả lời" not in shown
    assert "Cách dùng: /remember" in shown and "Cách dùng: /tool" in shown


def test_an_error_does_not_end_the_conversation(repl, monkeypatch, capsys):
    def broken(*_a, **_k):
        raise ValueError("hỏng")
    monkeypatch.setattr(cli, "_turn", broken)
    repl.restore_pending = False
    lines(monkeypatch, "chào", "/help", "exit")
    repl.run()
    assert "LỖI · ValueError: hỏng" in capsys.readouterr().out
