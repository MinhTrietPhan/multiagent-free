"""Hints the user sends while the Code Agent is working ("nghi chỗ hàm update đó", "đừng đụng file config").

Interfaces run one graph turn at a time, so a normal message would wait until the agent finishes. A hint instead goes
to this small in-process inbox (Telegram `/hint …`, VS Code: typing while the agent works) and the running agent reads
it before its next model turn: it is put in the prompt, shown in the progress and kept in the investigation log.
0 requests: it only rides along with the next request the agent makes anyway.
"""
from __future__ import annotations

import threading
import time

MAX_HINTS = 5
MAX_CHARS = 500
STALE_SECONDS = 30 * 60

_lock = threading.Lock()
_inbox: list[str] = []
_active: dict[str, float] = {}


def start_run() -> None:
    """A Code Agent run begins: old hints are dropped, new ones are accepted."""
    with _lock:
        _inbox.clear()
        _active["since"] = time.monotonic()


def end_run() -> None:
    with _lock:
        _inbox.clear()
        _active.clear()


def running() -> bool:
    with _lock:
        since = _active.get("since")
        return since is not None and time.monotonic() - since < STALE_SECONDS


def add_hint(text: str) -> str:
    """Store a hint for the running agent; the reply for the user."""
    text = " ".join(str(text or "").split())[:MAX_CHARS]
    if not text:
        return "Cách dùng: /hint <gợi ý cho Code Agent đang chạy>, vd `/hint lỗi nằm ở hàm update_score`"
    if not running():
        return "Không có Code Agent nào đang chạy. Gửi yêu cầu bình thường bằng /code …"
    with _lock:
        _inbox.append(text)
        del _inbox[:-MAX_HINTS]
    return "Đã gửi gợi ý: Code Agent sẽ đọc nó trước bước suy luận tiếp theo."


def take_hints() -> list[str]:
    with _lock:
        hints = list(_inbox)
        _inbox.clear()
    return hints
