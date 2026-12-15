"""/stop: end the turn that is running now, without killing the process.

Whoever drives a turn (CLI, Telegram, VS Code, the scheduler) opens ``with turn():``; ``stop()`` from another thread
sets a flag, and the running agent leaves at its next safe point:

* ``progress.report(...)`` (every slow step of every agent announces itself there) and the LLM gateway,
* an LLM call that is already on its way: the hub stops waiting for it (the request itself is already spent),
* a command the agent started (tests, build): killed with its children, see ``commands.run_process``.

``Stopped`` is a BaseException on purpose: agents catch ``Exception`` around many steps to carry on with less, and a
stop must not be mistaken for a failed step. Writing files is never interrupted half way: there is no safe point inside.
"""
from __future__ import annotations

import contextvars
import threading
import time
from contextlib import contextmanager

POLL = 0.15                      # seconds between looks at the flag while waiting for something


class Stopped(BaseException):
    """The user asked to stop this turn."""


_lock = threading.Lock()
_flag: threading.Event | None = None            # of the running turn; None: nothing runs
_label = ""
_changed = False                                # files were written during this turn (the stop message mentions /undo)


@contextmanager
def turn(label: str = ""):
    """One running turn. Nested calls join the outer one (a command that runs a graph turn)."""
    global _flag, _label, _changed
    with _lock:
        outer = _flag
        if outer is None:
            _flag, _label, _changed = threading.Event(), " ".join(str(label or "").split())[:80], False
    try:
        yield
    finally:
        if outer is None:
            with _lock:
                _flag, _label = None, ""


def active() -> bool:
    with _lock:
        return _flag is not None


def stop() -> str | None:
    """Ask the running turn to stop. Returns what was running ('' when it has no label), None when nothing runs."""
    with _lock:
        if _flag is None:
            return None
        _flag.set()
        return _label


def requested() -> bool:
    with _lock:
        return _flag is not None and _flag.is_set()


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
    if not active():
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
    global _changed
    with _lock:
        _changed = True


def stopped_text() -> str:
    with _lock:
        changed = _changed
    return "⏹ Đã dừng." + (" File đã sửa trước lúc dừng vẫn giữ nguyên: gõ /undo nếu muốn hoàn tác." if changed else "")


def stop_reply() -> str:
    """Reply of /stop in every interface."""
    label = stop()
    if label is None:
        return "Không có việc nào đang chạy."
    return f"⏹ Đang dừng{f': «{label}»' if label else ''}…"
