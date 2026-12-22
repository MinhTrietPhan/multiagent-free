"""Work that waits its turn while an agent is busy, and the update processor that lets short messages pass a long turn."""
from __future__ import annotations

import asyncio
import itertools
import logging
from dataclasses import dataclass, field
from typing import Awaitable, Callable

from ... import cancel

LOGGER = logging.getLogger("agent_hub.telegram")
LOOK = 0.2              # seconds between looks whether the running turn became a long one
MAX_LONG = 4            # long turns side by side; the next message waits for one of them


@dataclass
class Job:
    id: int
    label: str
    chat: tuple[int, int]                        # (user id, chat id)
    run: Callable[[], Awaitable[None]]


@dataclass
class Line:
    """First come, first served. ``ready(user, chat)``: nothing runs and no agent waits for an answer in that chat."""

    ready: Callable[[int, int], bool]
    jobs: list[Job] = field(default_factory=list)
    _ids: itertools.count = field(default_factory=lambda: itertools.count(1))
    _going: bool = False

    def add(self, label: str, chat: tuple[int, int], run) -> Job:
        job = Job(next(self._ids), label, chat, run)
        self.jobs.append(job)
        return job

    def take(self, job_id: str) -> Job | None:
        job = next((j for j in self.jobs if str(j.id) == job_id), None)
        if job:
            self.jobs.remove(job)
        return job

    def clear(self) -> int:
        count = len(self.jobs)
        self.jobs.clear()
        return count

    async def go(self) -> None:
        """Called whenever something ended. One runner at a time; a job that ends calls this too."""
        if self._going:
            return
        self._going = True
        try:
            while self.jobs:
                for job in list(self.jobs):
                    if await asyncio.to_thread(self.ready, *job.chat) and job in self.jobs:
                        break
                else:
                    return
                self.jobs.remove(job)
                try:
                    await job.run()
                except Exception:
                    LOGGER.exception("A queued request failed")
        finally:
            self._going = False


def _let_go(owner: object) -> bool:
    turns = cancel.running()
    return any(t.long for t in turns if t.owner is owner) and sum(t.long for t in turns) < MAX_LONG


def make_processor(at_once: Callable[[object], bool]):
    """Updates are handled one at a time, in order, until the turn of one becomes long: then the next ones go on beside it.
    Those ``at_once`` picks (/hint, /stop…) never wait."""
    from telegram.ext import BaseUpdateProcessor

    class Processor(BaseUpdateProcessor):
        def __init__(self):
            super().__init__(max_concurrent_updates=16)
            self._ordered = asyncio.Lock()          # FIFO

        async def do_process_update(self, update, coroutine) -> None:
            if at_once(update):
                await coroutine
                return
            async with self._ordered:
                owner = object()
                token = cancel.OWNER.set(owner)      # the turns it starts carry this mark (the task copies the context)
                try:
                    task = asyncio.ensure_future(coroutine)
                finally:
                    cancel.OWNER.reset(token)
                try:
                    while not task.done() and not _let_go(owner):
                        await asyncio.wait({task}, timeout=LOOK)
                except asyncio.CancelledError:
                    task.cancel()
                    raise
            await task

        async def initialize(self) -> None:
            pass

        async def shutdown(self) -> None:
            pass

    return Processor()
