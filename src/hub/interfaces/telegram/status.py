"""The live message while the hub works on a Telegram request: "⏳ <bước> · Ns", then the answer as it is written.

``ProgressRelay`` is the pure part (what to show, how often: tested without Telegram);
``run_with_status`` sends that message, edits it while the work runs in a worker thread, keeps the "typing…"
indicator alive, and deletes it once the answer has been delivered, so the screen is never empty in between.
Work that is done at once gets no such message.
"""
from __future__ import annotations

import asyncio
import threading
import time
from typing import Awaitable, Callable

from ... import cancel
from ...faults import swallowed
from .text import render_telegram_html

EDIT_INTERVAL = 2.5          # seconds between status edits (Telegram tolerates ~1 edit/s per chat)
DRAFT_INTERVAL = 1.5         # the same while the answer is written: each edit brings something to read
REFRESH_INTERVAL = 15        # re-edit an unchanged step this often so the elapsed time moves
TYPING_INTERVAL = 4          # Telegram hides "typing…" after ~5 s
TYPING_AFTER, SHOW_AFTER = 0.2, 0.7          # most commands are done by then: no message that only flashes
DRAFT_LENGTH = 3600          # a longer answer is shown up to here until it is complete (Telegram: 4096 per message)
STOPPING = "⏹ Đang dừng…"


class Draft(str):
    """Text of the answer itself (Markdown), not of a step."""


class ProgressRelay:
    """The listener of one request (``hub.progress``): call it with a step, ``draft`` with the answer so far."""

    def __init__(self, min_interval: float | None = None, refresh: float = REFRESH_INTERVAL,
                 clock: Callable[[], float] = time.monotonic):
        self.min_interval = EDIT_INTERVAL if min_interval is None else min_interval
        self.refresh = refresh
        self.clock = clock
        self.started = clock()
        self.stage, self.written = "", ""
        self.turn: cancel.Turn | None = None
        self.stopping = False
        self._shown: str | None = None
        self._last_edit = self.started
        self._lock = threading.Lock()

    def update(self, stage: str) -> None:
        """Progress listener (called from the worker thread)."""
        self._note_turn()
        with self._lock:
            self.stage = stage

    __call__ = update

    def draft(self, text: str) -> None:
        """The answer so far; "" takes it back."""
        self._note_turn()
        with self._lock:
            self.written = text

    def _note_turn(self) -> None:
        self.turn = cancel.mine() or self.turn
        if self.stopping and self.turn is not None:              # pressed before the work had begun
            self.turn.flag.set()

    def stop(self) -> None:
        """Stop this request only; other work goes on."""
        self.stopping = True
        if self.turn is not None:
            self.turn.flag.set()

    def text(self) -> str:
        with self._lock:
            stage, written = self.stage, self.written
        if self.stopping:
            return STOPPING
        if written:
            return Draft(written if len(written) <= DRAFT_LENGTH else written[:DRAFT_LENGTH].rsplit("\n", 1)[0] + "\n\n…")
        return f"⏳ {stage or 'Đang xử lý…'} · {int(self.clock() - self.started)}s"

    def first(self) -> str:
        """What the message starts with."""
        self._shown, self._last_edit = self.written or self.stage, self.clock()
        return self.text()

    def due(self) -> str | None:
        """New text when the step or the answer changed (or a refresh is due) and edits are not too frequent."""
        now = self.clock()
        with self._lock:
            state, writing = self.written or self.stage, bool(self.written)
        quiet = now - self._last_edit
        if self.stopping or quiet < (min(self.min_interval, DRAFT_INTERVAL) if writing else self.min_interval):
            return None
        if state == self._shown and (writing or quiet < self.refresh):
            return None
        self._shown = state
        self._last_edit = now
        return self.text()

    def pause(self, seconds: float) -> None:
        """Telegram asked for fewer edits."""
        self._last_edit = self.clock() + seconds


async def _show(send, text: str, **extra):
    """Send or edit: the answer formatted (as plain text when Telegram refuses that), a step as it is."""
    if not isinstance(text, Draft):
        return await send(text, **extra)
    try:
        return await send(render_telegram_html(text) + " ▍", parse_mode="HTML", disable_web_page_preview=True, **extra)
    except Exception as exc:
        if exc.__class__.__name__ != "BadRequest" or "not modified" in str(exc):
            raise
        return await send(f"{text} ▍", disable_web_page_preview=True, **extra)


async def run_with_status(message, work: Callable[[ProgressRelay], str], *, relay: ProgressRelay | None = None,
                          interval: float | None = None, markup=None,
                          deliver: Callable[[str, Callable[[], Awaitable[None]]], Awaitable[None]] | None = None) -> str:
    """Run ``work(relay)`` in a thread; show and update a status message meanwhile (``markup``: its buttons).
    ``deliver(reply, clear)`` sends the reply; it may call ``clear`` to take the status message away early."""
    relay = relay or ProgressRelay(min_interval=interval)
    pause = min(0.4, relay.min_interval)
    buttons = {"reply_markup": markup} if markup is not None else {}
    status = None

    async def clear() -> None:
        nonlocal status
        old, status = status, None
        if old is not None:
            try:
                await old.delete()
            except Exception:
                swallowed()
    task = asyncio.ensure_future(asyncio.to_thread(work, relay))
    typed: float | None = None
    began = time.monotonic()
    tried = False
    try:
        while not (await asyncio.wait({task}, timeout=TYPING_AFTER if typed is None else pause))[0]:
            now = time.monotonic()
            if typed is None or now - typed >= TYPING_INTERVAL:
                typed = now
                try:
                    await message.chat.send_action("typing")
                except Exception:
                    swallowed()
            try:
                if status is None and not tried and now - began >= SHOW_AFTER:
                    tried = True                                  # it cannot be sent: still answer normally
                    status = await _show(message.reply_text, relay.first(), disable_notification=True, **buttons)
                elif status is not None and (text := relay.due()):
                    await _show(status.edit_text, text, **buttons)
            except Exception as exc:
                wait = getattr(exc, "retry_after", None)
                if wait is not None:
                    relay.pause(getattr(wait, "total_seconds", lambda: wait)())
                swallowed()
        reply = task.result()
        if deliver is not None:
            await deliver(reply, clear)
        return reply
    finally:
        await clear()
