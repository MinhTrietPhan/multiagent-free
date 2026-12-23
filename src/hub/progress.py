"""Live progress of the current turn: "đang làm gì" while the user waits.

Agents call ``report("Đang tìm: ...")`` at their slow steps; the LLM gateway adds a ``detail``
("chờ Gemini (model)") to whatever step is running. Whoever drives the turn (the CLI spinner,
the Telegram status message) installs a listener with ``listening(fn)`` and receives the
combined text, e.g. ``"Tóm tắt kết quả… · chờ Gemini (gemini-2.5-flash)"``.

Every turn has its own listener (a context variable: a question may be answered while the Code Agent
works). Worker threads started with ``cancel.Pool`` share it; a thread that knows none uses the only one there is. Reporting never raises (except ``cancel.Stopped`` after /stop) and costs nothing when nobody listens. The text is only shown to
the user, never sent to an LLM.
"""
from __future__ import annotations

import threading
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Callable

from . import cancel
from .faults import swallowed

_lock = threading.Lock()


@dataclass(eq=False)
class _Shown:
    fn: Callable[[str], None] | None = None
    draft: Callable[[str], None] | None = None          # the answer so far, see hub.draft
    drafted: bool = False
    stage: str = ""
    detail: str = ""

    def text(self) -> str:
        return " · ".join(part for part in (self.stage, self.detail) if part)


_here: ContextVar[_Shown | None] = ContextVar("hub_progress", default=None)
_open: list[_Shown] = []


def _mine() -> _Shown | None:
    here = _here.get()
    with _lock:
        if here in _open:
            return here
        return _open[0] if len(_open) == 1 else None


def _clean(text: str, limit: int) -> str:
    return " ".join(str(text or "").split())[:limit]


def _emit(here: _Shown) -> None:
    text = here.text()
    if here.fn is None or not text:
        return
    try:
        here.fn(text)
    except Exception:          # a broken display must never break the agent
        swallowed()


def report(stage: str) -> None:
    """Announce the step that is running now (short text); clears the previous detail. Also a safe point for /stop."""
    cancel.check()
    stage = _clean(stage, 120)
    if not stage:
        return
    if turn := cancel.mine():
        turn.step = stage
    here = _mine()
    if here is None or here.fn is None:      # nobody shows progress: keep no state between turns
        return
    here.stage, here.detail = stage, ""
    if here.drafted:                         # another step begins: what was written was not the answer
        draft("", here)
    _emit(here)


def detail(text: str) -> None:
    """Add a sub-status to the current step (used by the LLM gateway: which model, RPM wait)."""
    here = _mine()
    if here is None or here.fn is None:
        return
    here.detail = _clean(text, 80)
    _emit(here)


def drafting() -> _Shown | None:
    """The listener of this turn when it shows an answer that is still being written."""
    here = _mine()
    return here if here is not None and here.draft is not None else None


def draft(text: str, here: _Shown) -> None:
    """The whole text so far; "" takes it back. Nothing is shown once the turn is over (a stopped request may go on a little)."""
    with _lock:
        if here not in _open:
            return
    here.drafted = bool(text)
    try:
        here.draft(text)
    except Exception:
        swallowed()


def current() -> str:
    here = _mine()
    return here.text() if here else ""


@contextmanager
def listening(fn: Callable[[str], None] | None, draft: Callable[[str], None] | None = None):
    """Install ``fn`` as the progress listener for the duration of one turn; ``draft`` gets the answer while it is written."""
    here = _Shown(fn, draft)
    with _lock:
        _open.append(here)
    token = _here.set(here)
    try:
        yield
    finally:
        _here.reset(token)
        with _lock:
            _open.remove(here)
