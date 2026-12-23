"""/stop: a running turn ends at its next safe point, in every interface; nothing half-done comes back."""
import asyncio
import operator
import sys
import threading
import time
from types import SimpleNamespace
from typing import Annotated, TypedDict

import pytest
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from hub import cancel, progress, quick
from hub.checkpoint import pending_interrupt
from hub.memory import MemoryStore


def stop_soon(seconds=0.3):
    threading.Timer(seconds, cancel.stop).start()


def test_stop_without_a_turn_and_labels():
    assert "Không có việc" in cancel.stop_reply() and not cancel.active()
    with cancel.turn("/research tin AI"):
        assert "/research tin AI" in cancel.stop_reply()
        with pytest.raises(cancel.Stopped):
            progress.report("bước tiếp")
        with cancel.turn("bên trong"):                     # joins the outer turn
            assert cancel.requested()
        assert cancel.requested()
    cancel.check()                                          # over: the flag does not leak into the next turn


def test_stop_is_not_swallowed_by_except_exception():
    with cancel.turn():
        cancel.stop()
        with pytest.raises(cancel.Stopped):
            try:
                cancel.check()
            except Exception:                               # what agents do around optional steps
                pass


def test_a_model_call_is_abandoned_quickly():
    started = time.monotonic()
    with cancel.turn(), pytest.raises(cancel.Stopped):
        stop_soon()
        cancel.waiting(time.sleep, 5)
    assert time.monotonic() - started < 4                    # it did not wait for the 5 seconds; CI machines can be slow
    with cancel.turn():
        assert cancel.waiting(lambda x: x + 1, 1) == 2
        with pytest.raises(ValueError):
            cancel.waiting(lambda: (_ for _ in ()).throw(ValueError("x")))


def test_gateway_stops_waiting_for_the_model():
    from hub.model_router import ModelRouter, UsageTracker
    model = SimpleNamespace(model="slow", invoke=lambda *_a, **_k: time.sleep(5))
    started = time.monotonic()
    with cancel.turn(), pytest.raises(cancel.Stopped):
        stop_soon()
        ModelRouter([model], UsageTracker()).invoke("xin chào")
    assert time.monotonic() - started < 4


def test_a_running_command_is_killed(tmp_path):
    from hub.agents.code.commands import run_process
    import os
    started = time.monotonic()
    with cancel.turn(), pytest.raises(cancel.Stopped):
        stop_soon(0.5)
        run_process([sys.executable, "-c", "import time; time.sleep(30)"], tmp_path, 60, dict(os.environ))
    assert time.monotonic() - started < 15
    code, output, _ = run_process([sys.executable, "-c", "print('xong')"], tmp_path, 60, dict(os.environ))
    assert code == 0 and output == "xong"


class State(TypedDict, total=False):
    messages: Annotated[list, operator.add]
    forced: str


def slow_app():
    """Asks first; a "y" then works for a long time."""
    def node(state):
        answer = interrupt("Áp dụng patch?") if "hỏi" in str(state["messages"][-1].content) else "y"
        if answer == "y":
            progress.report("đang làm")
            cancel.sleep(20)
        return {"messages": []}

    graph = StateGraph(State)
    graph.add_node("n", node)
    graph.add_edge(START, "n")
    graph.add_edge("n", END)
    return graph.compile(checkpointer=MemorySaver())


def telegram_hub(tmp_path, app):
    from hub.interfaces.telegram.bot import TelegramHub, TelegramSessionStore
    store = MemoryStore()
    return TelegramHub(app, store, TelegramSessionStore(store.directory))


def test_telegram_turn_stops_and_the_old_question_is_gone(tmp_path):
    hub = telegram_hub(tmp_path, slow_app())
    assert "Áp dụng patch?" in hub.run_message(1, 2, "hỏi đi bạn")
    assert hub.waiting_question(1, 2)
    stop_soon()
    started = time.monotonic()
    assert hub.run_message(1, 2, "y").startswith("⏹ Đã dừng")
    assert time.monotonic() - started < 5
    assert hub.waiting_question(1, 2) is None and not hub._pending_questions


def test_telegram_stop_skips_the_queue_and_bare_words_only_count_while_busy():
    from hub.interfaces.telegram.bot import is_hint_update
    msg = lambda text: SimpleNamespace(effective_message=SimpleNamespace(text=text))  # noqa: E731
    assert is_hint_update(msg("/stop")) and not is_hint_update(msg("dừng lại"))
    with cancel.turn("x"):
        assert is_hint_update(msg("Dừng lại!")) and not is_hint_update(msg("dừng xe ở đâu"))


def test_vscode_stop_on_the_side_channel(tmp_path):
    import io
    import json

    from hub.interfaces.vscode.server import Server
    from hub.interfaces.vscode.session import HubSession, thread_id_for
    app = slow_app()
    session = HubSession(app, MemoryStore())
    out = io.StringIO()

    def lines():
        yield json.dumps({"id": 1, "method": "send", "params": {"chat": "c1", "text": "/chat làm việc dài"}})
        while not cancel.active():
            time.sleep(0.02)
        yield json.dumps({"id": 2, "method": "stop"})

    Server(out, session).serve(lines())
    events = [json.loads(line) for line in out.getvalue().splitlines()]
    assert any(e.get("id") == 2 and e.get("stopping") for e in events)
    assert any(e.get("id") == 1 and e["type"] == "error" and "Đã dừng" in e["message"] for e in events)
    assert pending_interrupt(app, {"configurable": {"thread_id": thread_id_for("c1")}}) is None


def test_cli_ctrl_c_stops_the_turn_only(monkeypatch):
    from hub import cli
    real, presses = threading.Thread.join, []

    def join(self, timeout=None):
        if self.name == "hub-turn" and not presses:
            presses.append(1)
            raise KeyboardInterrupt
        return real(self, timeout)

    monkeypatch.setattr(threading.Thread, "join", join)
    with pytest.raises(cancel.Stopped):
        cli.call_with_progress(lambda: cancel.sleep(10), spinner=cli.Spinner(enabled=False))
    assert not cancel.active()
    assert cli.call_with_progress(lambda: 5, spinner=cli.Spinner(enabled=False)) == 5


def test_stopped_text_mentions_undo_only_after_a_change():
    with cancel.turn():
        assert "/undo" not in cancel.stopped_text()
        cancel.note_change()
        assert "/undo" in cancel.stopped_text()
    with cancel.turn():
        assert "/undo" not in cancel.stopped_text()


def test_quick_framework():
    ctx = quick.Context()
    assert quick.find("/stop")[0].name == "stop" and quick.find("/stop@my_bot x")[1] == "x"
    assert quick.find("/code sửa") is None and quick.find("stop") is None
    assert quick.natural("/open youtube", ctx) is None
    names = [c.name for c in quick.COMMANDS]
    assert len(names) == len(set(names))
    for command in quick.COMMANDS:
        assert callable(quick._load(command.handler)), command.name
    for reader in quick.NATURAL:
        assert callable(quick._load(reader))
    reply = quick.Reply("a", files=["x.png"], buttons=[[("Xong", "/stop")]]).with_text("b")
    assert reply == "b" and reply.files[0].name == "x.png" and reply.buttons == [[("Xong", "/stop")]]


def test_a_broken_reader_does_not_cost_the_message(monkeypatch):
    monkeypatch.setattr(quick, "NATURAL", ["quick:nope", "quick:natural_open"])
    assert quick.natural("giải thích hàm main", quick.Context()) is None


def test_quick_command_through_telegram_message(tmp_path):
    hub = telegram_hub(tmp_path, slow_app())
    assert "Không có việc" in hub.run_message(1, 2, "/stop")
    assert "Không nhận diện" in hub.run_message(1, 2, "/khongco")


def test_priority_update_runs_while_a_turn_is_busy():
    pytest.importorskip("telegram.ext")
    from hub.interfaces.telegram.bot import hint_first_processor
    msg = lambda text: SimpleNamespace(effective_message=SimpleNamespace(text=text))  # noqa: E731

    async def scenario():
        processor, order, release = hint_first_processor(), [], asyncio.Event()

        async def long_run():
            await release.wait()
            order.append("long")

        async def stop():
            order.append("stop")
            release.set()

        first = asyncio.create_task(processor.do_process_update(msg("/research x"), long_run()))
        await asyncio.sleep(0)
        await asyncio.wait_for(processor.do_process_update(msg("/stop"), stop()), 2)
        await asyncio.wait_for(first, 2)
        return order

    assert asyncio.run(scenario()) == ["stop", "long"]
