"""The sources behind a research answer, shown only when asked for: ``/sources`` or the button "Xem thêm nguồn" (0 requests).

The chat gets the answer and one line of sites. The full list (title, site, date, what each page said, link) and the
run's statistics are kept for the last ``KEEP`` answers in ``research_last.json``, so an old button still works.
"""
from __future__ import annotations

import json
import secrets

from ...memory.store import data_dir

KEEP = 30
GONE = "Không còn giữ nguồn của câu trả lời này (chỉ giữ 30 lần research gần nhất). Hỏi lại câu đó để tìm lại."


def _path():
    return data_dir() / "research_last.json"


def _load() -> list[dict]:
    try:
        rows = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [row for row in rows if isinstance(row, dict) and row.get("id") and row.get("text")] if isinstance(rows, list) else []


def remember(text: str, thread: str = "") -> str:
    """Keep the source list; returns its short id for the button."""
    key = secrets.token_hex(3)
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_suffix(".part")
    part.write_text(json.dumps([*_load(), {"id": key, "thread": thread, "text": text}][-KEEP:], ensure_ascii=False), encoding="utf-8")
    part.replace(path)
    return key


def sources_command(arg: str, ctx) -> str:
    """``/sources``: of the last research in this conversation; ``/sources <id>``: of one answer (the button)."""
    rows, wanted = _load(), (arg or "").strip()
    if wanted:
        return next((row["text"] for row in rows if row["id"] == wanted), GONE)
    here = [row for row in rows if row.get("thread") == getattr(ctx, "thread", "")]
    return here[-1]["text"] if here else "Hội thoại này chưa có lần research nào. Hỏi bằng `/research <câu hỏi>`."
