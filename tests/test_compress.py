"""/compress folds the old turns of a long conversation into one summary that every agent still reads."""
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.graph import START, END, StateGraph

from hub.agents.qa.history import render_history
from hub.checkpoint import make_checkpointer
from hub.compress import SUMMARY_NAME, compress_thread, extractive_summary
from hub.state import HubState


def _app(tmp_path):
    graph = StateGraph(HubState)
    graph.add_node("echo", lambda state: {"messages": [AIMessage(
        f"Trả lời cho: {state['messages'][-1].content}\nFile `src/app_{len(state['messages'])}.py` dòng 42",
        name="qa")]})
    graph.add_edge(START, "echo")
    graph.add_edge("echo", END)
    return graph.compile(checkpointer=make_checkpointer(tmp_path / "cp.sqlite"))


def _talk(app, config, n, start=0):
    for i in range(start, start + n):
        app.invoke({"messages": [HumanMessage(f"câu hỏi số {i} về dự án")]}, config)


def test_short_conversation_is_left_alone(tmp_path):
    app, config = _app(tmp_path), {"configurable": {"thread_id": "t"}}
    _talk(app, config, 3)
    assert "chưa cần nén" in compress_thread(app, config)
    assert len(app.get_state(config).values["messages"]) == 6


def test_old_turns_become_one_summary_and_new_turns_stay(tmp_path):
    app, config = _app(tmp_path), {"configurable": {"thread_id": "t"}}
    _talk(app, config, 10)
    report = compress_thread(app, config, "giữ 3")
    assert "Đã nén 7 lượt cũ" in report and "0 request" in report
    messages = app.get_state(config).values["messages"]
    assert messages[0].name == SUMMARY_NAME and len(messages) == 1 + 3 * 2
    assert "câu hỏi số 0" in messages[0].content and "src/app_" in messages[0].content
    assert [m.content for m in messages[1::2]] == ["câu hỏi số 7 về dự án", "câu hỏi số 8 về dự án",
                                                    "câu hỏi số 9 về dự án"]
    # the conversation goes on and every agent sees the summary first
    _talk(app, config, 1, start=10)
    state = app.get_state(config).values
    block = render_history({"messages": state["messages"] + [HumanMessage("tiếp")]}, max_turns=2)
    assert "đã nén bằng /compress" in block and "câu hỏi số 0" in block and "câu hỏi số 10" in block
    assert block.index("đã nén bằng /compress") < block.index("câu hỏi số 10")


def test_compressing_again_keeps_the_earlier_summary(tmp_path):
    app, config = _app(tmp_path), {"configurable": {"thread_id": "t"}}
    _talk(app, config, 8)
    compress_thread(app, config, "giữ 2")
    _talk(app, config, 6, start=8)
    compress_thread(app, config, "giữ 2")
    messages = app.get_state(config).values["messages"]
    summaries = [m for m in messages if m.name == SUMMARY_NAME]
    assert len(summaries) == 1 and "Tóm tắt trước đó" in summaries[0].content
    assert "câu hỏi số 0" in summaries[0].content and "câu hỏi số 11" in summaries[0].content


def test_ai_summary_and_its_fallback(tmp_path):
    app, config = _app(tmp_path), {"configurable": {"thread_id": "t"}}
    _talk(app, config, 7)

    class Fake:
        def invoke(self, messages):
            assert "câu hỏi số 0" in messages[0].content
            return AIMessage("- Người dùng hỏi về dự án, đã xem src/app_2.py")

    report = compress_thread(app, config, "ai", llm_factory=lambda agent: Fake())
    assert "1 request" in report
    assert app.get_state(config).values["messages"][0].content.startswith("- Người dùng hỏi")

    app2, config2 = _app(tmp_path / "b"), {"configurable": {"thread_id": "t"}}
    _talk(app2, config2, 7)

    def broken(agent):
        raise RuntimeError("quota")

    assert "model lỗi (RuntimeError)" in compress_thread(app2, config2, "ai", llm_factory=broken)
    assert "câu hỏi số 0" in app2.get_state(config2).values["messages"][0].content


def test_summary_stays_within_budget():
    old = []
    for i in range(200):
        old += [HumanMessage(f"câu {i} " + "x" * 150), AIMessage("y" * 400, name="qa")]
    text = extractive_summary(old)
    assert len(text) <= 3000 and "lượt rất cũ đã bỏ" in text and "câu 199" in text


def test_commands_exist_in_every_interface():
    from hub.cli import help_text
    from hub.interfaces.vscode.commands import SERVER_COMMANDS
    assert "/compress" in help_text() and "compress" in SERVER_COMMANDS


def test_thread_is_not_left_with_a_pending_step(tmp_path):
    graph = StateGraph(HubState)
    graph.add_node("supervisor", lambda state: {})
    graph.add_node("qa", lambda state: {"messages": [AIMessage("đáp " * 40, name="qa")]})
    graph.add_edge(START, "supervisor")
    graph.add_edge("supervisor", "qa")
    graph.add_edge("qa", END)
    app = graph.compile(checkpointer=make_checkpointer(tmp_path / "cp.sqlite"))
    config = {"configurable": {"thread_id": "t"}}
    _talk(app, config, 7)
    assert "Đã nén 3 lượt" in compress_thread(app, config)
    assert app.get_state(config).next == ()
    _talk(app, config, 1, start=7)
    assert app.get_state(config).values["messages"][-1].name == "qa"


def test_vscode_and_telegram_compress_their_own_thread(tmp_path):
    from hub.interfaces.telegram.bot import TelegramHub, TelegramSessionStore
    from hub.interfaces.vscode.session import HubSession, thread_id_for
    from hub.memory.store import MemoryStore

    app = _app(tmp_path)
    session = HubSession(app=app, store=MemoryStore(tmp_path / "hub.sqlite3"))
    config = session._config("c1")
    assert config["configurable"]["thread_id"] == thread_id_for("c1")
    _talk(app, config, 6)
    events = []
    session.send("c1", "/compress giữ 2", events.append)
    assert events[-1]["type"] == "reply" and "Đã nén 4 lượt" in events[-1]["text"]
    assert app.get_state(config).values["messages"][0].name == SUMMARY_NAME

    hub = TelegramHub(app, MemoryStore(tmp_path / "tg.sqlite3"), TelegramSessionStore(tmp_path))
    tg_config = {"configurable": {"thread_id": hub.sessions.get_thread(hub._chat_key(1, 1))}}
    _talk(app, tg_config, 5)
    assert "Đã nén 1 lượt" in hub.compress(1, 1)
    assert len(app.get_state(config).values["messages"]) == 1 + 2 * 2          # the VS Code chat is untouched
