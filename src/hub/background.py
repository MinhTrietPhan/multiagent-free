"""Work that happens on its own: reminders, timers, watched pages, finished videos.

``collect()`` claims and does what is due and returns the messages to deliver. The Telegram bot and the VS Code
backend both call it every few seconds while they run; the stores claim each item under a file lock, so running both
never delivers anything twice. Every source is independent: one that fails is logged and the others go on.
"""
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from datetime import datetime

LOGGER = logging.getLogger("agent_hub.background")
TICK = 10                          # seconds between looks (reminders are to the minute, timers close to the second)
_busy = threading.Lock()


@dataclass
class Event:
    title: str                     # heading in the VS Code inbox
    text: str                      # str or quick.Reply (files, buttons)
    chat_id: int = 0               # Telegram chat (0 = the allowed user's private chat)


def _reminders(now) -> list[Event]:
    from .reminders import due
    return [Event("⏰ Nhắc việc" if item.command.startswith("remind|") else "⏳ Hẹn giờ", text, item.chat_id)
            for item, text in due(now)]


def _watches(now) -> list[Event]:
    from .watch import due
    return [Event("👀 Theo dõi web", text, watch.get("chat_id", 0)) for watch, text in due(now)]


def _videos(now) -> list[Event]:
    from .video import due
    return [Event("🎬 Video", text, job.get("chat_id", 0)) for job, text in due(now)]


SOURCES = [_reminders, _watches, _videos]


def collect(now: datetime | None = None) -> list[Event]:
    if not _busy.acquire(blocking=False):          # a slow look (watched pages) is still running in this process
        return []
    try:
        events: list[Event] = []
        for source in SOURCES:
            try:
                events += source(now)
            except Exception:
                LOGGER.exception("Background source %s failed", source.__name__)
        return events
    finally:
        _busy.release()


def bot_running() -> bool:
    try:
        from .interfaces.telegram.service import status
        return bool(status().running)
    except Exception:
        return False


def nobody_listening(ctx) -> str:
    """Warning for something created now that needs a running hub later ('' when the bot or VS Code will do it)."""
    if ctx.interface in {"telegram", "schedule"} or bot_running():
        return ""
    if ctx.interface == "vscode":
        return "(Bot Telegram chưa chạy nền: chỉ hoạt động khi VS Code còn mở.)"
    return "⚠ Cần bot Telegram chạy nền hoặc VS Code đang mở thì mới hoạt động: `hub telegram start`."


def deliver(events: list[Event], *, inbox=None, telegram=None, now: datetime | None = None) -> int:
    """Outside the Telegram bot: each event to the VS Code inbox and to Telegram over HTTP."""
    from .schedules import Inbox, send_telegram
    inbox = inbox or Inbox()
    for event in events:
        inbox.add_text(event.title, _plain(event.text), now)
        (telegram or send_telegram)(event.chat_id, f"{event.text}", buttons=getattr(event.text, "buttons", None),
                                    files=getattr(event.text, "files", None))
    return len(events)


def _plain(text: str) -> str:
    files = getattr(text, "files", [])
    return str(text) + "".join(f"\n\n📎 `{f}`" for f in files if str(f) not in text)
