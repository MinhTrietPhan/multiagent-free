"""Live progress of the current turn: "đang làm gì" while the user waits.

Agents call ``report("Đang tìm: ...")`` at their slow steps; the LLM gateway adds a ``detail``
("chờ Gemini (model)") to whatever step is running. Whoever drives the turn (the CLI spinner,
the Telegram status message) installs a listener with ``listening(fn)`` and receives the
combined text, e.g. ``"Tóm tắt kết quả… · chờ Gemini (gemini-2.5-flash)"``.

One process-wide listener is enough and works from worker threads (research fetches run in a
ThreadPool): the CLI has one user, and the Telegram bot already runs one graph invocation at a
time. Reporting never raises (except ``cancel.Stopped`` after /stop) and costs nothing when nobody listens. The text is only shown to
the user, never sent to an LLM.
"""
from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Callable

from . import cancel

_lock = threading.Lock()
_listener: Callable[[str], None] | None = None
_stage = ""
_detail = ""


def _clean(text: str, limit: int) -> str:
    return " ".join(str(text or "").split())[:limit]


def _emit() -> None:
    with _lock:
        listener = _listener
        text = " · ".join(part for part in (_stage, _detail) if part)
    if listener is None or not text:
        return
    try:
        listener(text)
    except Exception:          # a broken display must never break the agent
        pass


def report(stage: str) -> None:
    """Announce the step that is running now (short text); clears the previous detail. Also a safe point for /stop."""
    global _stage, _detail
    cancel.check()
    stage = _clean(stage, 120)
    if not stage:
        return
    with _lock:
        if _listener is None:      # nobody shows progress: keep no state between turns
            return
        _stage, _detail = stage, ""
    _emit()


def detail(text: str) -> None:
    """Add a sub-status to the current step (used by the LLM gateway: which model, RPM wait)."""
    global _detail
    with _lock:
        if _listener is None:
            return
        _detail = _clean(text, 80)
    _emit()


def current() -> str:
    with _lock:
        return " · ".join(part for part in (_stage, _detail) if part)


@contextmanager
def listening(fn: Callable[[str], None] | None):
    """Install ``fn`` as the progress listener for the duration of one turn."""
    global _listener, _stage, _detail
    with _lock:
        previous = _listener
        _listener, _stage, _detail = fn, "", ""
    try:
        yield
    finally:
        with _lock:
            _listener = previous
            _stage, _detail = "", ""
