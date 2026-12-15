"""Web tasks kept for later: /web lưu <tên>, /web chạy <tên> [| thông tin mới], /web đã lưu, /web bỏ <tên>.

A saved task is the list of things done last time, each element by role and name (never by position). It runs again
without the model while the page still has those elements; the same rules decide what needs the user's yes, every time.
"""
from __future__ import annotations

import json
import re

from ...memory.store import data_dir
from ...schedules import fold


def _path():
    return data_dir() / "web_saved.json"


def load() -> dict[str, dict]:
    try:
        saved = json.loads(_path().read_text(encoding="utf-8"))
        return saved if isinstance(saved, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(saved: dict) -> None:
    _path().parent.mkdir(parents=True, exist_ok=True)
    _path().write_text(json.dumps(saved, ensure_ascii=False, indent=1), encoding="utf-8")


def _name(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", fold(text)).strip("-")[:40]


def manage(task: str) -> str | None:
    """The reply of a "lưu / bỏ / đã lưu" request, None for anything else."""
    folded = fold(task)
    saved = load()
    if folded in {"da luu", "list", "danh sach"}:
        return "**Việc web đã lưu:**\n" + "\n".join(f"- `/web chạy {n}`: {w['task'][:90]}" for n, w in saved.items()) if saved \
            else "Chưa lưu việc web nào. Sau khi Web Agent làm xong: `/web lưu <tên>`."
    found = re.fullmatch(r"(luu|save|bo|xoa) (.{1,60})", folded)
    if not found or re.search(r"https?:|\.\w{2,}/|\bform\b", folded):
        return None
    name = _name(found.group(2))
    if found.group(1) in {"bo", "xoa"}:
        if name not in saved:
            return None if found.group(1) == "xoa" else f"Không có việc web nào tên «{name}»."
        _write({k: v for k, v in saved.items() if k != name})
        return f"🗑 Đã bỏ `{name}`."
    try:
        last = json.loads((data_dir() / "web_last.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        last = {}
    if not last.get("done") or len(last.get("steps", [])) < 2:
        return "Chưa có việc web nào vừa làm xong để lưu."
    _write({**saved, name: {"task": last["task"], "steps": last["steps"]}})
    return f"💾 Đã lưu `{name}` ({len(last['steps'])} thao tác). Chạy lại: `/web chạy {name}`, đổi thông tin: `/web chạy {name} | tên Bình`"


def replay(task: str) -> tuple[str, str, list[dict]] | str | None:
    """"chạy <tên> [| thông tin mới]" → (task, url, steps after opening it); a message when there is none; else None."""
    found = re.fullmatch(r"(?:chạy|chay|run)\s+([^|]{1,60}?)\s*(?:\|\s*(.+))?", task.strip(), re.IGNORECASE | re.DOTALL)
    if not found:
        return None
    item = load().get(_name(found.group(1)))
    if item is None:
        return f"Không có việc web nào tên «{found.group(1)}». Xem: `/web đã lưu`."
    steps, extra = item["steps"], (found.group(2) or "").strip()
    if extra:                                   # new information: keep the way to the form, let the model fill it again
        cut = next((i for i, s in enumerate(steps) if s["do"] in {"type", "select", "check"}), len(steps))
        steps = steps[:cut]
    task = item["task"] + (f"\nThông tin mới cho lần này (thay cho thông tin cũ tương ứng): {extra}" if extra else "")
    return task, steps[0]["text"], [s for s in steps[1:]]


def match(page: dict, step: dict) -> dict | None:
    """The element of this page a saved step means: same role, name and question; None when it is gone or not unique."""
    key = (step.get("role"), fold(step.get("name", "")), fold(step.get("group", "")))
    same = [i for i in page["items"] if (i["role"], fold(i["name"]), fold(i["group"])) == key and not i["disabled"]]
    return same[0] if len(same) == 1 or same and step["do"] == "click" and step.get("role") == "link" else None
