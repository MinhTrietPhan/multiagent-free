"""How many requests one job may spend, sub-agents and helpers included.

``with at_most(job, 12):`` counts every request made inside (``ModelRouter._invoke`` is the single door) and refuses the next
one with ``Spent``. A job goes on over several messages (an agent waits for a yes), so its count stays here by name; after a
restart of the hub the caller gives the count it kept itself (``start``).
"""
from __future__ import annotations

import threading
from contextlib import contextmanager
from contextvars import ContextVar

_lock = threading.Lock()
_used: dict[str, int] = {}
_here: ContextVar[tuple[str, int] | None] = ContextVar("hub_allowance", default=None)


class Spent(RuntimeError):
    """The job has used up its requests."""


@contextmanager
def at_most(job: str, most: int, start: int = 0):
    with _lock:
        _used[job] = max(start, _used.get(job, 0))
        for old in list(_used)[:-50]:
            _used.pop(old)
    token = _here.set((job, most))
    try:
        yield
    finally:
        _here.reset(token)


def used(job: str) -> int:
    return _used.get(job, 0)


def take() -> None:
    """One request is about to be made."""
    if (here := _here.get()) is None:
        return
    job, most = here
    with _lock:
        if _used.get(job, 0) >= most:
            raise Spent(f"Việc này đã dùng hết {most} lượt gọi AI được phép.")
        _used[job] = _used.get(job, 0) + 1
