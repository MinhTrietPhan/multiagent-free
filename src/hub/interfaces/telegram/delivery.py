"""Messages that must not get lost: the network that drops for a moment, and messages that were waiting too long.

* ``send``: a message to Telegram, tried again when the connection was the problem;
* ``Outbox``: reminders and results of scheduled runs, kept until Telegram has them;
* ``is_late``: a message the user wrote while the bot was off must not act hours later ("tắt máy").
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

from ... import background

LOGGER = logging.getLogger("agent_hub.telegram")
PAUSES = (1, 3)                          # seconds before the second and the third try
LONGEST_PAUSE = 30                       # Telegram asks to wait longer than this: later
LATE = timedelta(minutes=5)              # a message older than this is asked about, not acted on


def passing(error: BaseException) -> bool:
    """The network or Telegram's rate limit, not the message itself (BadRequest is a NetworkError in the library)."""
    return type(error).__name__ in {"NetworkError", "TimedOut", "RetryAfter"} or isinstance(error, (OSError, asyncio.TimeoutError))


async def send(call):
    """``await call()``, again after a moment when the network was the problem."""
    for pause in (*PAUSES, None):
        try:
            return await call()
        except Exception as error:
            if pause is None or not passing(error):
                raise
            wanted = getattr(error, "retry_after", 0) or 0
            seconds = wanted.total_seconds() if isinstance(wanted, timedelta) else float(wanted)
            if seconds > LONGEST_PAUSE:
                raise
            await asyncio.sleep(max(pause, seconds))


class Outbox:
    """What the bot has to say on its own, oldest first. Each has a copy in the VS Code inbox from the start."""

    def __init__(self, inbox):
        self.inbox, self.events = inbox, []

    def add(self, events, kept: bool = False) -> None:
        """``kept``: the inbox has it already."""
        for event in events:
            self.events.append(event)
            if not kept:
                try:
                    self.inbox().add_text(event.title, background._plain(event.text))
                except Exception:
                    LOGGER.exception("Could not keep a copy for VS Code")

    async def flush(self, deliver) -> None:
        """Deliver in order. Without a network the rest waits for the next look; one that Telegram refuses is let go."""
        while self.events:
            event = self.events[0]
            try:
                await deliver(event)
            except Exception as error:
                if passing(error):
                    LOGGER.warning("Telegram is not reachable, %s message(s) wait: %s", len(self.events), type(error).__name__)
                    return
                LOGGER.exception("Telegram refused a message (its copy is in the VS Code inbox)")
            self.events.remove(event)


def late_note(event, now: datetime | None = None) -> str:
    """For a message that had to wait for the network."""
    waited = (now or datetime.now()) - event.made
    return f"(Lúc {event.made:%H:%M} mất mạng nên giờ mới báo được.)\n" if waited > LATE else ""


def age(message, now: datetime | None = None) -> timedelta:
    """How long ago the user sent it, by the clock of this computer."""
    sent = getattr(message, "date", None)
    return (now or datetime.now(timezone.utc)) - sent if isinstance(sent, datetime) and sent.tzinfo else timedelta(0)
