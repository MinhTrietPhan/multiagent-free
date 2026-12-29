"""What the hub just did on this computer, per chat, so that the next sentence makes sense ("chưa thấy đâu").

Quick commands run without a model and without the conversation, so the chat agent knew nothing about them. The last few
(opening, playing, reminders…) are kept in ``<data dir>/activity.json`` for two hours and shown to the chat agent as
facts. Commands about private things (files, memory, the day's plan) are never written here.
"""
from __future__ import annotations

import json
import re
import threading
import time
from .faults import swallowed

from .memory.store import data_dir

KEEP, HOURS = 8, 2
COMMANDS = {"youtube", "app", "media", "screen", "remind", "timer", "weather", "status", "say", "open", "close", "show", "loa", "set", "win", "info", "record", "viet", "tab"}
READERS = {"write_into:natural", "speakers:natural", "controls:natural", "quick:natural_open", "opener:natural_choice", "desktop:natural_app", "desktop:natural_screen", "window_control:natural", "reminders:natural",
           "brief:natural_weather", "status:natural", "understand:natural", "facts:natural", "tv_words:natural", "when_done:natural"}
_lock = threading.Lock()


def _path():
    return data_dir() / "activity.json"


def _load() -> dict:
    try:
        saved = json.loads(_path().read_text(encoding="utf-8"))
        return saved if isinstance(saved, dict) else {}
    except (OSError, ValueError):
        return {}


def record(ctx, said: str, done: str) -> None:
    from .opener import chat_key
    key = chat_key(ctx)
    item = {"at": time.time(), "said": " ".join(said.split())[:160], "done": re.sub(r"\s+", " ", str(done))[:420]}
    try:
        with _lock:
            saved = _load()
            kept = {k: v for k, v in saved.items() if v and time.time() - v[-1]["at"] < HOURS * 3600}
            kept[key] = [*kept.get(key, []), item][-KEEP:]
            _path().parent.mkdir(parents=True, exist_ok=True)
            _path().write_text(json.dumps(kept, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass                                            # only a help for the next answer


def talked(ctx, since: float) -> None:
    """An agent turn that started at ``since`` is over. When it did nothing on the computer, the conversation is about
    something else now, and "nữa đi" no longer means the volume (see ``latest``)."""
    from .opener import chat_key
    if ctx is None:
        return
    try:
        with _lock:
            saved = _load()
            items = saved.get(chat_key(ctx)) or []
            if items and items[-1]["at"] < since:
                items[-1]["past"] = True
                _path().write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def latest(ctx, seconds: float) -> dict | None:
    """The last act of this chat when it is what the chat is still about, else None."""
    item = next(iter(recent(ctx)[-1:]), None)
    return item if item and not item.get("past") and time.time() - item["at"] < seconds else None


def kind_of(ctx, seconds: float = 900) -> str:
    """"timer" when the last act of this chat set, changed or listed a reminder or a timer."""
    item = latest(ctx, seconds)
    return "timer" if item and re.match(r"⏰ (?:Sẽ|Đã)|⏳ (?:Sẽ|Đã)|\*\*Đang chờ|.*\n?⏳ Sẽ ", item["done"]) else ""


def recent(ctx) -> list[dict]:
    from .opener import chat_key
    return [i for i in _load().get(chat_key(ctx), []) if time.time() - i["at"] < HOURS * 3600]


def last_at(key: str) -> float:
    """When the last YouTube or media command of this chat ran (0: not lately)."""
    items = [i for i in _load().get(key, []) if re.search(r"video|youtube|[▶⏸]", f"{i['said']} {i['done']}", re.IGNORECASE)]
    return items[-1]["at"] if items else 0


def render(ctx) -> str:
    """Facts for the chat agent: what was done, and what the YouTube window shows right now."""
    from . import playing
    lines = [f"- {time.strftime('%H:%M', time.localtime(i['at']))} người dùng: «{i['said']}» → hệ thống: {i['done']}" for i in recent(ctx)]
    try:
        if playing.is_open():
            lines.append("- NGAY LÚC NÀY YouTube trên máy: " + re.sub(r"\s+", " ", playing.describe(playing.tv().state())))
    except Exception:
        swallowed()
    return "\n".join(lines)
