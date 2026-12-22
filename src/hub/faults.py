"""Errors the hub lives with, written down instead of lost.

Many places carry on when something small fails (a picture, a cache, a badge). ``swallowed()`` in such an ``except``
puts one line in ``<data dir>/logs/faults.log``: when, where, which error, secrets hidden. The same error from the
same place is written once in ten minutes. Never raises and never prints.
"""
from __future__ import annotations

import sys
import threading
import time
from datetime import datetime

EVERY, MAX_BYTES, KEPT_PLACES = 600.0, 500_000, 500
_lock = threading.Lock()
_told: dict[tuple, float] = {}


def path():
    from .memory.store import data_dir
    return data_dir() / "logs" / "faults.log"


def swallowed(note: str = "") -> None:
    """Call it in an ``except`` block that goes on."""
    try:
        kind, error, _trace = sys.exc_info()
        if kind is None:
            return
        frame = sys._getframe(1)
        where = f"{frame.f_globals.get('__name__', '?').removeprefix('hub.')}:{frame.f_code.co_name}:{frame.f_lineno}"
        key, now = (where, kind.__name__), time.monotonic()
        with _lock:
            if now - _told.get(key, -EVERY) < EVERY:
                return
            if len(_told) >= KEPT_PLACES:
                _told.clear()
            _told[key] = now
        from .privacy import redact_text
        text = redact_text(" ".join(str(error).split())[:400])[0]
        line = f"{datetime.now():%Y-%m-%d %H:%M:%S} {where} {kind.__name__}: {text}{f' ({note})' if note else ''}\n"
        with _lock:
            log = path()
            log.parent.mkdir(parents=True, exist_ok=True)
            if log.exists() and log.stat().st_size > MAX_BYTES:
                log.replace(log.with_suffix(".log.1"))
            with log.open("a", encoding="utf-8") as out:
                out.write(line)
    except Exception:  # noqa: S110 - the last place that may stay silent: a log that cannot be written must not break the hub
        pass


def today() -> list[str]:
    """The lines written today."""
    try:
        lines = path().read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    return [line for line in lines if line.startswith(f"{datetime.now():%Y-%m-%d}")]
