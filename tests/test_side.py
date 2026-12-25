"""Messages while an agent works: questions are answered beside it, work that changes things waits in line (0 requests)."""
import asyncio
import threading
import time
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import interrupt

from hub import act, cancel, progress, quick, side
from hub.agents.base import AgentSpec
from hub.graph import build_hub
from hub.interfaces.telegram import line as lines
from hub.interfaces.telegram.bot import TelegramHub, TelegramSessionStore, is_stop_word
from hub.memory import MemoryStore
from hub.model_router import TRACKER, ModelRouter, UsageTracker

ME = (7, 7)


# --------------------------------------------------------------------------- every turn has its own state
def together(*jobs):
    """Run them at the same time; each gets `meet`, which waits until all of them are there."""
    gate, results = threading.Barrier(len(jobs), timeout=10), [None] * len(jobs)

    def run(i, job):
        try:
            results[i] = job(gate.wait)
        except BaseException as exc:
            results[i] = exc
    threads = [threading.Thread(target=run, args=(i, job)) for i, job in enumerate(jobs)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)
    return results


def test_two_turns_do_not_mix():
    def job(name, stop):
        def work(meet):
            heard = []
            with progress.listening(heard.append), cancel.turn(name) as turn, act.acting(quick.Context("telegram", len(name))):
                TRACKER.begin_turn()
                meet()
                for _ in range(len(name)):
                    TRACKER.success(f"model-{name}", 1, 1)
                with cancel.Pool(2) as pool:                         # worker threads belong to the turn that made them
                    list(pool.map(lambda i: (progress.report(f"{name} {i}"), TRACKER.success(f"model-{name}", 1, 1)), range(2)))
                    chat = pool.submit(lambda: act.current().chat_id).result()
                meet()
                if stop:
                    turn.flag.set()
                meet()
                return {"heard": heard, "calls": TRACKER.turn_calls, "models": TRACKER.turn_models, "stopped": cancel.requested(),
                        "chat": chat, "step": turn.step}
        return work
    a, b = together(job("aa", True), job("bbbb", False))
    assert a["heard"] and all(h.startswith("aa ") for h in a["heard"]) and all(h.startswith("bbbb ") for h in b["heard"])
    assert (a["calls"], b["calls"]) == (4, 6) and a["models"] == ["model-aa"] and b["models"] == ["model-bbbb"]
    assert a["stopped"] and not b["stopped"] and (a["chat"], b["chat"]) == (2, 4) and a["step"].startswith("aa ")
    assert not cancel.running() and progress.current() == ""


def test_stop_ends_every_turn_and_names_them():
    def job(name):
        def work(meet):
            with cancel.turn(name):
                meet()
                cancel.sleep(10)
        return work

    def stop(meet):
        meet()
        return cancel.stop_reply()
    a, b, said = together(job("viết game"), job("tìm giá vàng"), stop)
    assert isinstance(a, cancel.Stopped) and isinstance(b, cancel.Stopped) and "viết game" in said and "tìm giá vàng" in said


def test_a_question_does_not_wait_for_the_minute_the_agent_used_up(monkeypatch):
    from hub import model_router
    monkeypatch.setattr(model_router.LIMITER, "wait_seconds", lambda name, *_: 5 if name == "strong" else 0)
    models = [SimpleNamespace(model=n, invoke=lambda *_a, n=n, **_k: SimpleNamespace(content=n)) for n in ("strong", "light")]
    router = ModelRouter(models, UsageTracker())
    with cancel.turn("code") as working, side.beside(working):
        assert router.invoke("chào").content == "light"


# --------------------------------------------------------------------------- the Telegram adapter
class World:
    """A hub whose Code Agent works until `free` is set."""

    def __init__(self, tmp_path):
        self.free, self.started, self.code, self.chat = threading.Event(), threading.Event(), [], []

        def code(state):
            asked = str(state["messages"][-1].content)
            self.code.append([m.content for m in state["messages"]])
            self.started.set()
            progress.report("Chạy test")
            while not self.free.wait(0.05):
                cancel.check()
            if "hỏi" in asked and interrupt("Áp dụng patch? (y/n)") != "y":
                return {"messages": [AIMessage("Đã huỷ", name="code")]}
            return {"messages": [AIMessage(f"xong: {asked}", name="code")]}

        def chat(state):
            self.chat.append((list(state["messages"]), side.facts()))
            asked = str(state["messages"][-1].content)
            if "bí mật" in asked:                                     # the model hands this one over
                return {"handoff": "code", "handoff_task": ""}
            return {"messages": [AIMessage(f"trả lời: {asked}", name="chat")]}
        app = build_hub([AgentSpec("chat", "c", chat), AgentSpec("code", "c", code), AgentSpec("research", "r", chat)], checkpointer=MemorySaver())
        store = MemoryStore(tmp_path / "h.sqlite3")
        self.hub = TelegramHub(app, store, TelegramSessionStore(tmp_path))
        self.thread = None

    def work(self, text="/code thêm nút xoá"):
        self.free.clear()
        self.started.clear()
        self.result = []
        self.thread = threading.Thread(target=lambda: self.result.append(self.hub.run_message(*ME, text)))
        self.thread.start()
        assert self.started.wait(10)

    def finish(self):
        self.free.set()
        self.thread.join(10)
        return self.result[0]


@pytest.fixture
def world(tmp_path):
    w = World(tmp_path)
    yield w
    w.free.set()
    if w.thread:
        w.thread.join(10)


def test_a_question_is_answered_while_the_code_agent_works(world):
    world.hub.run_message(*ME, "xin chào bạn")
    world.work()
    began = time.monotonic()
    assert world.hub.run_message(*ME, "thủ đô nước Pháp là gì").startswith("trả lời: thủ đô nước Pháp là gì")
    assert time.monotonic() - began < 5 and world.thread.is_alive()
    messages, facts = world.chat[-1]
    assert [m.content for m in messages][:3] == ["xin chào bạn", "trả lời: xin chào bạn", "thêm nút xoá"]
    assert "CHƯA xong" in facts and "thêm nút xoá" in facts and "Chạy test" in facts
    assert world.finish().startswith("xong: thêm nút xoá")
    # the conversation goes on with both, and the running agent never saw the question
    world.free.set()
    assert world.hub.run_message(*ME, "/code đổi màu").startswith("xong: đổi màu")
    assert "thủ đô nước Pháp là gì" not in world.code[0] and "trả lời: thủ đô nước Pháp là gì" in world.code[1]
    world.hub.run_message(*ME, "/code lần nữa")
    assert world.code[2].count("thủ đô nước Pháp là gì") == 1
    saver = world.hub.app.checkpointer
    assert not [t for t in saver.storage if ":beside:" in str(t)]


def test_work_that_changes_things_waits(world):
    world.work()
    for text, again in [("/code đổi màu", "/code đổi màu"), ("cho tôi biết bí mật", "/code cho tôi biết bí mật"),
                        ("thêm nút sửa vào index.html đi", "/code thêm nút sửa vào index.html đi")]:
        later = world.hub.run_message(*ME, text)
        assert isinstance(later, side.Later) and later == again
    assert len(world.code) == 1
    assert isinstance(world.hub.run_message(*ME, "/new"), side.Later) and isinstance(world.hub.run_message(*ME, "/auto dọn máy"), side.Later)
    world.finish()
    assert world.hub.ready(*ME) and world.hub.run_message(*ME, "/code đổi màu", queued=True).startswith("xong: đổi màu")


def test_a_queued_request_never_drops_a_question(world):
    world.work("/code sửa rồi hỏi tôi")
    assert "Áp dụng patch?" in world.finish()
    assert not world.hub.ready(*ME)
    assert isinstance(world.hub.run_message(*ME, "/code đổi màu", queued=True), side.Later)
    assert world.hub.run_message(*ME, "y").startswith("xong: ") and world.hub.ready(*ME)


def test_a_question_about_something_else_keeps_the_patch(world, monkeypatch):
    from hub.interfaces.telegram import bot
    monkeypatch.setattr(bot, "classify", lambda q: "approval" if q else "text")
    world.work("/code sửa rồi hỏi tôi")
    world.finish()
    said = world.hub.run_message(*ME, "thủ đô nước Pháp là gì vậy bạn")
    assert said.startswith("trả lời: thủ đô") and "«sửa rồi hỏi tôi» vẫn đang chờ bạn duyệt" in said
    messages, facts = world.chat[-1]
    assert "Áp dụng patch?" in messages[-2].content and "CHƯA được áp dụng" in facts
    later = world.hub.run_message(*ME, "/code đổi màu nền")
    assert isinstance(later, side.Later) and later == "/code đổi màu nền" and len(world.code) == 1
    assert isinstance(world.hub.run_message(*ME, "cho tôi biết bí mật của dự án này"), side.Later)
    assert world.hub.run_message(*ME, "y").startswith("xong: ") and world.hub.ready(*ME)


def test_the_waiting_patch_can_be_dropped_for_the_next_work(world, monkeypatch):
    from hub.interfaces.telegram import bot
    monkeypatch.setattr(bot, "classify", lambda q: "approval" if q else "text")
    world.work("/code sửa rồi hỏi tôi")
    world.finish()
    world.hub.drop_question(*ME)
    assert world.hub.ready(*ME) and world.hub.run_message(*ME, "/code đổi màu nền", queued=True).startswith("xong: đổi màu nền")


def test_how_far_is_it(world):
    world.work()
    world.hub.queued = lambda: ["đổi màu"]
    said = world.hub.run_message(*ME, "tới đâu rồi")
    assert "Code Agent đang làm «thêm nút xoá»" in said and "Chạy test" in said and "«đổi màu»" in said and not world.chat
    for text in ("xong chưa", "làm xong chưa vậy", "nó sao rồi", "đang làm tới đâu rồi", "còn lâu không", "code tới bước nào rồi"):
        assert side.asks_progress(text), text
    for text in ("giá vàng sao rồi", "sao vậy", "bạn ăn cơm xong chưa", "tới Đà Lạt mất bao lâu", "thế nào là AI"):
        assert not side.asks_progress(text), text


def test_stop_reaches_the_long_turn(world):
    world.work()
    assert "thêm nút xoá" in world.hub.run_message(*ME, "/stop")
    world.thread.join(10)
    assert world.result[0].startswith("⏹ Đã dừng") and world.hub.busy() is None


def test_a_bare_stop_after_music_is_about_the_music(world, monkeypatch):
    from hub import activity
    world.work()
    assert is_stop_word("dừng", *ME)
    activity.record(quick.Context("telegram", *ME), "mở nhạc", "▶️ Đang phát: «nhạc»")
    assert not is_stop_word("dừng", *ME) and is_stop_word("dừng", 1, 1)
    played = activity.latest(quick.Context("telegram", *ME), 7200)["at"]
    monkeypatch.setattr(cancel.running()[0], "started", played)          # the clock of Windows ticks every 16 ms: both in one tick
    assert not is_stop_word("dừng", *ME)


# --------------------------------------------------------------------------- order of messages, and the line
def update(text):
    return SimpleNamespace(effective_message=SimpleNamespace(text=text))


def test_the_next_message_waits_for_a_short_turn_but_not_for_a_long_one():
    pytest.importorskip("telegram.ext")

    async def scenario():
        processor, order, free = lines.make_processor(lambda _u: False), [], threading.Event()

        def turn(name, agent, wait):
            with cancel.turn(name):
                cancel.working(agent)
                wait()
            order.append(name)
        code = asyncio.create_task(processor.do_process_update(update("a"), asyncio.to_thread(turn, "code", "code", lambda: free.wait(10))))
        await asyncio.sleep(0)
        await asyncio.gather(*(asyncio.create_task(processor.do_process_update(update("b"), asyncio.to_thread(turn, name, "chat", lambda: time.sleep(s))))
                               for name, s in (("chat 1", 0.4), ("chat 2", 0))))
        assert not code.done()
        free.set()
        await code
        return order
    assert asyncio.run(scenario()) == ["chat 1", "chat 2", "code"]


def test_an_error_in_a_long_handler_still_reaches_telegram():
    pytest.importorskip("telegram.ext")

    async def scenario():
        async def broken():
            raise ValueError("hỏng")
        with pytest.raises(ValueError):
            await lines.make_processor(lambda _u: False).do_process_update(update("a"), broken())
    asyncio.run(scenario())


def test_the_line_runs_in_order_and_only_when_ready():
    async def scenario():
        free, done = [False], []
        line = lines.Line(lambda _user, chat: free[0] and chat != 2)

        def job(name, fail=False):
            async def run():
                done.append(name)
                await line.go()                       # what a finished request does: no second runner
                if fail:
                    raise ValueError(name)
            return run
        line.add("a", (1, 1), job("a", fail=True))
        line.add("chờ trả lời", (1, 2), job("chờ trả lời"))
        gone = line.add("bỏ", (1, 1), job("bỏ"))
        line.add("b", (1, 1), job("b"))
        await line.go()
        assert not done
        assert line.take(str(gone.id)) is gone and line.take(str(gone.id)) is None
        free[0] = True
        await line.go()
        assert done == ["a", "b"] and [j.label for j in line.jobs] == ["chờ trả lời"] and line.clear() == 1
    asyncio.run(scenario())


# ----------------------------------------------------------------------------- after the hub was closed and opened again
def test_answers_of_commands_are_known_after_a_restart(tmp_path):
    from langchain_core.messages import AIMessage, HumanMessage
    from hub.memory.store import MemoryStore
    store = MemoryStore(tmp_path / "hub.sqlite3")
    store.save_turn("t", "chào", "chào bạn", "chat")
    store.save_turn("t", "/niche https://youtube.com/@x", "Ngách khó. Tiêu đề mẫu 2: Dogman", "niche")
    known = [HumanMessage("chào\n\n[file đang mở: a.py]"), AIMessage("chào bạn", name="chat")]
    said = side.unseen(store, "t", known)
    assert [m.content for m in said] == ["/niche https://youtube.com/@x", "Ngách khó. Tiêu đề mẫu 2: Dogman"] and said[1].name == "niche"
    assert side.unseen(store, "t", [*known, *said]) == [] and len(side.unseen(store, "t", [])) == 4
    assert side.unseen(store, "t", [AIMessage("tóm tắt", name="summary")]) == [] and side.unseen(store, "khac", []) == []


def test_the_chat_window_tells_the_agent_what_commands_answered_before_it_was_closed(tmp_path):
    from langchain_core.messages import AIMessage
    from langgraph.checkpoint.memory import MemorySaver
    from hub import build_hub
    from hub.agents.base import AgentSpec
    from hub.interfaces.vscode.session import HubSession, thread_id_for
    from hub.memory.store import MemoryStore
    seen = []

    def chat(state):
        seen.append([m.content for m in state["messages"]])
        return {"messages": [AIMessage("ok", name="chat")]}
    saver, store = MemorySaver(), MemoryStore(tmp_path / "hub.sqlite3")
    def opened():  # noqa: E306
        return HubSession(app=build_hub([AgentSpec("chat", "c", chat)], checkpointer=saver), store=store)
    opened().send("c1", "/chat chào bạn", lambda _e: None)
    store.save_turn(thread_id_for("c1"), "/niche x", "Tiêu đề mẫu 2: Dogman", "niche")
    window = opened()
    window.send("c1", "/chat tiêu đề mẫu 2 là gì", lambda _e: None)
    window.send("c1", "/chat còn gì nữa", lambda _e: None)
    assert any("Dogman" in m for m in seen[1]) and sum("Dogman" in m for m in seen[2]) == 1
