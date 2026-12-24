"""The answer while the model still writes it.

An agent says which of its model calls writes an answer for the user: ``with draft.showing(): llm.invoke(...)``. When the
interface of this turn shows drafts (``progress.listening(fn, draft=...)``) the gateway reads that answer piece by piece and
hands over the text so far; everywhere else the call is what it always was. It costs no extra request.

Agents also talk to the hub in their answers (```do, ```handoff, {"need_file": …}): ``answer`` leaves that out, and the
``clean`` of an agent may hide more. A draft is only something to look at: the reply that follows takes its place.
"""
from __future__ import annotations

import json
import os
import re
import time
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Callable

from . import cancel, progress

EVERY = 0.09                       # seconds between two drafts of one answer
_clean: ContextVar[Callable[[str], str] | None] = ContextVar("hub_draft", default=None)

_FOR_THE_HUB = re.compile(r'```[ \t]*(?:do|look|mcp|hand[-_ ]?off)\b|```(?:json)?\s*\{\s*"(?:agent|need_file|search)"')
_OPENING = re.compile(r"(?:^|\n)[ \t]*`{1,3}[ \t]*\w*$")          # a fence whose first line is not complete yet
_HIDDEN = re.compile(r'"(?:agent|need_file|search|task)"\s*:|^\s*(?:task|agent)\s*:', re.MULTILINE)


def answer(raw: str) -> str:
    """The part of an unfinished answer that is certainly meant for the user."""
    text = (raw or "").lstrip()
    if found := _FOR_THE_HUB.search(text):
        text = text[:found.start()]
    text = _OPENING.sub("", text).rstrip()
    if text.startswith("{") or text.startswith("/") and "\n" not in text:
        return ""
    if text.startswith("```"):                                    # an answer may begin with code, a request to the hub does too
        head = text.splitlines()[:4]
        if len(head) < 4 or _HIDDEN.search("\n".join(head)):
            return ""
    return text


def field(name: str) -> Callable[[str], str]:
    """``clean`` for a model that answers in JSON: the text of one field. Page numbers are left out, the report numbers anew."""
    start = re.compile(rf'"{name}"\s*:\s*"')

    def clean(raw: str) -> str:
        found = start.search(raw or "")
        if not found:
            return ""
        body = re.match(r'(?:[^"\\]|\\.)*', raw[found.end():], re.DOTALL).group(0)
        body = re.sub(r"\\u[0-9a-fA-F]{0,3}$", "", body)
        try:
            text = json.loads(f'"{body}"', strict=False)
        except ValueError:                                        # "D:\Projects" written with one backslash
            text = body.replace("\\n", "\n").replace('\\"', '"')
        return re.sub(r"[ \t]*\[[\d,; ]*(?:\]|$)", "", text).strip()
    return clean


@contextmanager
def showing(clean: Callable[[str], str] = answer):
    """The model calls in here write what the user is waiting for."""
    token = _clean.set(clean)
    try:
        yield
    finally:
        _clean.reset(token)


class Writer:
    """Passes the text of one model call on, for as long as its turn runs."""

    def __init__(self, listener, clean: Callable[[str], str], restore: Callable[[str], str]):
        self.listener, self.clean, self.restore, self.turn = listener, clean, restore, cancel.mine()
        self.shown, self.last = "", 0.0

    def feed(self, raw: str) -> None:
        if self.turn is not None and self.turn.flag.is_set():      # /stop: nobody waits for this call any more, end the request
            raise cancel.Stopped()
        if time.monotonic() - self.last < EVERY:
            return
        held = raw.rfind("⟦")                                     # half of a placeholder of hub.privacy
        text = self.clean(self.restore(raw[:held] if held > raw.rfind("⟧") else raw))
        if text != self.shown:
            self.shown, self.last = text, time.monotonic()
            progress.draft(text, self.listener)

    def drop(self) -> None:
        """This model did not finish: the next one starts again."""
        if self.shown:
            self.shown = ""
            progress.draft("", self.listener)


def writer(restore: Callable[[str], str]) -> Writer | None:
    """For the gateway: None when this call is no answer, or nobody shows drafts."""
    clean, listener = _clean.get(), progress.drafting()
    if clean is None or listener is None or os.getenv("HUB_STREAM", "true").strip().lower() in {"0", "false", "no", "off"}:
        return None
    return Writer(listener, clean, restore)
