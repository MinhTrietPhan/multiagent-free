"""Work that happens on its own: reminders, timers, alerts, a program that finished, the weekly backup.

``collect()`` claims and does what is due and returns the messages to deliver. The Telegram bot and the VS Code
backend both call it every few seconds while they run; the stores claim each item under a file lock, so running both
never delivers anything twice. Every source is independent: one that fails is logged and the others go on.
``SLOW`` sources (disks, zip file, windows of a program) run in a thread and are handed over at a later look, so that a
slow disk cannot make a timer late.
"""
from __future__ import annotations

import logging
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime

from .faults import swallowed

LOGGER = logging.getLogger("agent_hub.background")
TICK = 10                          # seconds between looks (reminders are to the minute, timers close to the second)
_busy = threading.Lock()


@dataclass
class Event:
    title: str                     # heading in the VS Code inbox
    text: str                      # str or quick.Reply (files, buttons)
    chat_id: int = 0               # Telegram chat (0 = the allowed user's private chat)
    made: datetime = field(default_factory=datetime.now)
    why: str = ""                  # what it had to wait for when it comes late ("" = the network)


def _reminders(now) -> list[Event]:
    from .reminders import due
    from .schedules import StoreDamaged
    try:
        return [Event("⏰ Nhắc việc" if item.command.startswith("remind|") else "⏳ Hẹn giờ", text, item.chat_id)
                for item, text in due(now)]
    except StoreDamaged as exc:
        return [Event("⚠️ Nhắc việc", f"⚠️ {exc}")]


def _alerts(now) -> list[Event]:
    from .alerts import due
    return [Event("🔔 Chủ động báo", text) for text in due(now)]


_next_backup_look = 0.0


def _backup(now) -> list[Event]:
    global _next_backup_look
    from .backup import due
    if time.monotonic() < _next_backup_look:
        return []
    _next_backup_look = time.monotonic() + 600
    return [Event("💾 Sao lưu", text) for text in due(now)]


def _programs(now) -> list[Event]:
    from .agents.pc.watch import due
    return [Event("🖥 Ứng dụng", text) for text in due(now)]


def _watches(now) -> list[Event]:
    from .until import due
    return [Event("👀 Canh giúp", text) for text in due(now)]


def _scripts(now) -> list[Event]:
    from .script_jobs import due
    return due(now)


def _lessons(now) -> list[Event]:
    from .learn import due
    return due(now)


def _connections(_now) -> list[Event]:
    """Servers this process runs that were switched off or deleted in another window (or in the bot) end here."""
    if client := sys.modules.get("hub.tools.mcp_client"):
        client.stop_unused()
    return []


SOURCES = [_reminders, _scripts, _connections]
SLOW = [_watches, _alerts, _backup, _programs, _lessons]
_ready: list[Event] = []
_slow_thread: threading.Thread | None = None


def _look_slowly(now, sources) -> None:
    for source in sources:
        try:
            _ready.extend(source(now))
        except Exception:
            LOGGER.exception("Background source %s failed", source.__name__)


def _slow(now) -> list[Event]:
    """What the last slow look found; starts the next one."""
    global _slow_thread
    if _slow_thread is not None and _slow_thread.is_alive():
        return []
    found, _ready[:] = list(_ready), []
    _slow_thread = None
    if SLOW:
        _slow_thread = threading.Thread(target=_look_slowly, args=(now, list(SLOW)), name="hub-slow-look", daemon=True)
        _slow_thread.start()
    return found


def collect(now: datetime | None = None) -> list[Event]:
    if not _busy.acquire(blocking=False):          # a look is still running in this process
        return []
    try:
        events: list[Event] = []
        for source in SOURCES:
            try:
                events += source(now)
            except Exception:
                LOGGER.exception("Background source %s failed", source.__name__)
        return events + _slow(now)
    finally:
        _busy.release()


def bot_running() -> bool:
    try:
        from .interfaces.telegram.service import status
        return bool(status().running)
    except Exception:
        swallowed()
        return False


def nobody_listening(ctx) -> str:
    """Warning for something created now that needs a running hub later ('' when the bot or VS Code will do it)."""
    if ctx.interface in {"telegram", "schedule"} or bot_running():
        return ""
    if ctx.interface == "vscode":
        return "(Bot Telegram chưa chạy nền: chỉ hoạt động khi VS Code còn mở.)"
    if ctx.interface == "web":
        return "(Bot Telegram chưa chạy nền: chỉ hoạt động khi cửa sổ Agent Hub còn mở.)"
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
