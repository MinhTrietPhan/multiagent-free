"""Messages that must not get lost: the network that drops for a moment, and messages that were waiting too long.

* ``send``: a message to Telegram, tried again when the connection was the problem;
* ``Outbox``: reminders, results of scheduled runs and answers that could not be sent, kept until Telegram has them;
* ``is_late``: a message the user wrote while the bot was off must not act hours later ("tắt máy").
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ... import background
from ...quick import Reply

LOGGER = logging.getLogger("agent_hub.telegram")
PAUSES = (1, 3)                          # seconds before the second and the third try
LONGEST_PAUSE = 30                       # Telegram asks to wait longer than this: later
LATE = timedelta(minutes=5)              # a message older than this is asked about, not acted on


def passing(error: BaseException) -> bool:
    """The network or Telegram's rate limit, not the message itself (BadRequest is a NetworkError in the library)."""
    return type(error).__name__ in {"NetworkError", "TimedOut", "RetryAfter"} or isinstance(error, (OSError, asyncio.TimeoutError))


def wanted_pause(error: BaseException) -> float:
    """The seconds Telegram asks to wait (0: it did not)."""
    wanted = getattr(error, "retry_after", 0) or 0
    return wanted.total_seconds() if isinstance(wanted, timedelta) else float(wanted)


async def send(call):
    """``await call()``, again after a moment when the network was the problem."""
    for pause in (*PAUSES, None):
        try:
            return await call()
        except Exception as error:
            if pause is None or not passing(error):
                raise
            seconds = wanted_pause(error)
            if seconds > LONGEST_PAUSE:
                raise
            await asyncio.sleep(max(pause, seconds))


class Outbox:
    """What the bot still has to say, oldest first; in a file, so that a restart does not lose it. What it says on its own
    has a copy in the VS Code inbox from the start."""

    def __init__(self, inbox, path: Path | None = None):
        self.inbox, self.path, self.events = inbox, path, []
        self.quiet_until = 0.0                              # Telegram asked for silence until then (time.monotonic)
        if path is not None and path.is_file():
            try:
                self.events = [_event(row) for row in json.loads(path.read_text(encoding="utf-8"))]
            except (OSError, ValueError, TypeError, KeyError):
                LOGGER.exception("The messages that waited cannot be read")

    def _save(self) -> None:
        if self.path is None:
            return
        try:
            part = self.path.with_suffix(".tmp")
            part.write_text(json.dumps([_row(e) for e in self.events], ensure_ascii=False), encoding="utf-8")
            part.replace(self.path)
        except OSError:
            LOGGER.exception("Could not keep the waiting messages for a restart")

    def hold(self, why: str) -> None:
        """They wait for another reason than the network: told with them."""
        fresh = [e for e in self.events if not e.why]
        for event in fresh:
            event.why = why
        if fresh:
            self._save()

    def pause(self, error: BaseException) -> None:
        self.quiet_until = max(self.quiet_until, time.monotonic() + wanted_pause(error))

    def add(self, events, kept: bool = False) -> None:
        """``kept``: the inbox has it already (or it is an answer: not for the inbox)."""
        events = list(events)
        if events:
            self.events += events
            self._save()
        for event in events:
            if not kept:
                try:
                    self.inbox().add_text(event.title, background._plain(event.text))
                except Exception:
                    LOGGER.exception("Could not keep a copy for VS Code")

    async def flush(self, deliver) -> None:
        """Deliver in order. Without a network the rest waits for the next look; one that Telegram refuses is let go."""
        while self.events and time.monotonic() >= self.quiet_until:
            event = self.events[0]
            try:
                await deliver(event)
            except Exception as error:
                if passing(error):
                    LOGGER.warning("Telegram is not reachable, %s message(s) wait: %s", len(self.events), type(error).__name__)
                    self.pause(error)
                    return
                LOGGER.exception("Telegram refused a message (its copy is in the VS Code inbox)")
            self.events.remove(event)
            self._save()


def _row(event: background.Event) -> dict:
    return {"title": event.title, "text": str(event.text), "files": [str(f) for f in getattr(event.text, "files", [])],
            "buttons": getattr(event.text, "buttons", []), "chat": event.chat_id, "made": event.made.isoformat(), "why": event.why}


def _event(row: dict) -> background.Event:
    text = Reply(row["text"], row["files"], [[(label, command) for label, command in line] for line in row["buttons"]])
    return background.Event(row["title"], text, row["chat"], datetime.fromisoformat(row["made"]), row["why"])


def late_note(event, now: datetime | None = None) -> str:
    """For a message that had to wait (for the network, unless ``event.why`` says something else)."""
    waited = (now or datetime.now()) - event.made
    return f"(Lúc {event.made:%H:%M} {event.why or 'mất mạng'} nên giờ mới báo được.)\n" if waited > LATE else ""


def age(message, now: datetime | None = None) -> timedelta:
    """How long ago the user sent it, by the clock of this computer."""
    sent = getattr(message, "date", None)
    return (now or datetime.now(timezone.utc)) - sent if isinstance(sent, datetime) and sent.tzinfo else timedelta(0)
