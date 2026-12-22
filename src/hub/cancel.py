"""/stop: end the turn that is running now, without killing the process.

Whoever drives a turn (CLI, Telegram, VS Code, the scheduler) opens ``with turn():``; ``stop()`` from another thread
sets a flag, and the running agent leaves at its next safe point:

* ``progress.report(...)`` (every slow step of every agent announces itself there) and the LLM gateway,
* an LLM call that is already on its way: the hub stops waiting for it (the request itself is already spent),
* a command the agent started (tests, build): killed with its children, see ``commands.run_process``.

Several turns may run at the same time (a question answered while the Code Agent works): each has its own ``Turn``, found
through a context variable, so ``check()`` only leaves the turn it is called in. Threads of a turn get the context from
``Pool`` / ``waiting``; a thread without one belongs to the running turn when there is exactly one.

``Stopped`` is a BaseException on purpose: agents catch ``Exception`` around many steps to carry on with less, and a
stop must not be mistaken for a failed step. Writing files is never interrupted half way: there is no safe point inside.
"""
from __future__ import annotations

import contextvars
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field

POLL = 0.15                      # seconds between looks at the flag while waiting for something


class Stopped(BaseException):
    """The user asked to stop this turn."""


QUICK = {"", "chat", "search"}   # agents that answer in seconds
SLOW_AFTER = 6.0                 # any other turn counts as long after this many seconds


@dataclass(eq=False)
class Turn:
    """One running request: what it is, how far it is, whether it was asked to stop."""

    label: str = ""
    flag: threading.Event = field(default_factory=threading.Event)
    changed: bool = False                       # files were written during this turn (the stop message mentions /undo)
    started: float = field(default_factory=time.time)
    agent: str = ""                             # who works on it, once known
    step: str = ""                              # the last progress line
    owner: object = None                        # who started it (see OWNER)
    waits: bool = False                         # not running: its result waits for the user's yes (see hub.side)

    @property
    def seconds(self) -> float:
        return time.time() - self.started

    @property
    def long(self) -> bool:
        """Nobody should have to wait behind it."""
        return self.agent not in QUICK or self.seconds > SLOW_AFTER


OWNER: contextvars.ContextVar = contextvars.ContextVar("hub_turn_owner", default=None)
_mine: contextvars.ContextVar[Turn | None] = contextvars.ContextVar("hub_turn", default=None)
_lock = threading.Lock()
_turns: list[Turn] = []                         # running now, oldest first
_over = Turn()                                  # the turn that ended last


@contextmanager
def turn(label: str = ""):
    """One running turn. Nested calls join the outer one (a command that runs a graph turn)."""
    global _over
    outer = _mine.get()
    if outer is not None and outer in _turns:
        yield outer
        return
    here = Turn(" ".join(str(label or "").split())[:80], owner=OWNER.get())
    with _lock:
        _turns.append(here)
    token = _mine.set(here)
    try:
        yield here
    finally:
        _mine.reset(token)
        with _lock:
            _turns.remove(here)
            _over = here


def mine() -> Turn | None:
    """The turn this code runs for."""
    here = _mine.get()
    with _lock:
        if here in _turns:
            return here
        return _turns[0] if len(_turns) == 1 else None


def inside(turn: Turn) -> bool:
    """Is this code part of that very turn (no guessing for threads that do not say)?"""
    return _mine.get() is turn


def running() -> list[Turn]:
    with _lock:
        return list(_turns)


def active() -> bool:
    return bool(running())


def working(agent: str) -> None:
    """The turn was given to this agent (the supervisor, a hand-over, an answer to an agent's question)."""
    here = mine()
    if here is not None:
        here.agent = agent or ""


def stop() -> str | None:
    """Ask every running turn to stop. Returns what was running ('' when it has no label), None when nothing runs."""
    turns = running()
    for one in turns:
        one.flag.set()
    return "», «".join(t.label for t in turns if t.label) if turns else None


def requested() -> bool:
    here = mine()
    return here is not None and here.flag.is_set()


class Pool(ThreadPoolExecutor):
    """Threads that work for the turn that started them: /stop, progress and the cost line reach them."""

    def submit(self, fn, /, *args, **kwargs):
        return super().submit(contextvars.copy_context().run, fn, *args, **kwargs)


def check() -> None:
    """A safe point: leave now when the user asked to."""
    if requested():
        raise Stopped()


def sleep(seconds: float) -> None:
    """time.sleep that ends at once on /stop."""
    end = time.monotonic() + seconds
    while True:
        check()
        left = end - time.monotonic()
        if left <= 0:
            return
        time.sleep(min(POLL, left))


def waiting(fn, *args, **kwargs):
    """Run a blocking call that cannot be interrupted (an HTTP request) and stop waiting for it on /stop.
    Outside a turn it is a plain call."""
    if mine() is None:
        return fn(*args, **kwargs)
    check()
    box: dict = {}
    done = threading.Event()
    context = contextvars.copy_context()

    def work():
        try:
            box["value"] = context.run(fn, *args, **kwargs)
        except BaseException as exc:          # handed to the caller below
            box["error"] = exc
        finally:
            done.set()

    threading.Thread(target=work, name="hub-wait", daemon=True).start()
    while not done.wait(POLL):
        check()
    if "error" in box:
        raise box["error"]
    return box["value"]


def interruptible(fn, *args, **kwargs):
    """CLI: run one turn in a worker thread so Ctrl+C stops the turn instead of the program."""
    box: dict = {}
    context = contextvars.copy_context()

    def work():
        try:
            box["value"] = context.run(fn, *args, **kwargs)
        except BaseException as exc:
            box["error"] = exc

    thread = threading.Thread(target=work, name="hub-turn", daemon=True)
    thread.start()
    presses = 0
    while thread.is_alive():
        try:
            thread.join(POLL)
        except KeyboardInterrupt:
            presses += 1
            stop()
            if presses > 1:                   # the second Ctrl+C: do not wait for the step to end
                raise Stopped() from None
    if presses:
        raise Stopped()
    if "error" in box:
        raise box["error"]
    return box["value"]


def note_change() -> None:
    """The running turn wrote files (the patch was approved and applied)."""
    if here := mine():
        here.changed = True


def stopped_text() -> str:
    changed = (mine() or _over).changed
    return "⏹ Đã dừng." + (" File đã sửa trước lúc dừng vẫn giữ nguyên: gõ /undo nếu muốn hoàn tác." if changed else "")


def stop_reply() -> str:
    """Reply of /stop in every interface."""
    label = stop()
    if label is None:
        return "Không có việc nào đang chạy."
    return f"⏹ Đang dừng{f': «{label}»' if label else ''}…"
