"""Live "⏳ <bước> · Ns" status message while the hub works on a Telegram request.

``ProgressRelay`` is the pure part (what to show, how often: tested without Telegram);
``run_with_status`` sends the status message, edits it while the work runs in a worker thread,
keeps the "typing…" indicator alive, and deletes the status message when the answer is ready.
"""
from __future__ import annotations

import asyncio
import threading
import time
from typing import Callable

from ...faults import swallowed

EDIT_INTERVAL = 2.5          # seconds between status edits (Telegram tolerates ~1 edit/s per chat)
REFRESH_INTERVAL = 15        # re-edit an unchanged step this often so the elapsed time moves
TYPING_INTERVAL = 4          # Telegram hides "typing…" after ~5 s


class ProgressRelay:
    def __init__(self, min_interval: float = EDIT_INTERVAL, refresh: float = REFRESH_INTERVAL,
                 clock: Callable[[], float] = time.monotonic):
        self.min_interval = min_interval
        self.refresh = refresh
        self.clock = clock
        self.started = clock()
        self.stage = ""
        self._shown: str | None = None
        self._last_edit = self.started
        self._lock = threading.Lock()

    def update(self, stage: str) -> None:
        """Progress listener (called from the worker thread)."""
        with self._lock:
            self.stage = stage

    def text(self) -> str:
        with self._lock:
            stage = self.stage
        elapsed = int(self.clock() - self.started)
        return f"⏳ {stage or 'Đang xử lý…'} · {elapsed}s"

    def due(self) -> str | None:
        """New status text when the step changed (or a refresh is due) and edits are not too frequent."""
        now = self.clock()
        with self._lock:
            stage = self.stage
        if now - self._last_edit < self.min_interval:
            return None
        if stage == self._shown and now - self._last_edit < self.refresh:
            return None
        self._shown = stage
        self._last_edit = now
        return self.text()


async def run_with_status(message, work: Callable[[Callable[[str], None]], str], *,
                          relay: ProgressRelay | None = None, interval: float = EDIT_INTERVAL) -> str:
    """Run ``work(on_progress)`` in a thread; show and update a status message meanwhile."""
    relay = relay or ProgressRelay(min_interval=interval)
    status = None
    try:
        status = await message.reply_text(relay.text(), disable_notification=True)
    except Exception:
        swallowed()
        status = None                    # no status message: still answer normally
    task = asyncio.ensure_future(asyncio.to_thread(work, relay.update))
    last_typing = 0.0
    try:
        while True:
            done, _ = await asyncio.wait({task}, timeout=interval)
            if done:
                break
            now = time.monotonic()
            if now - last_typing >= TYPING_INTERVAL:
                last_typing = now
                try:
                    await message.chat.send_action("typing")
                except Exception:
                    swallowed()
            text = relay.due()
            if text and status is not None:
                try:
                    await status.edit_text(text)
                except Exception:
                    swallowed()
        return task.result()
    finally:
        if status is not None:
            try:
                await status.delete()
            except Exception:
                swallowed()
