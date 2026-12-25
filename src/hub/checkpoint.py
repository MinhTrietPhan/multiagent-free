"""Durable LangGraph checkpoints: a pending patch approval or project question survives a restart.

``make_checkpointer()`` returns a ``SqliteSaver`` on ``<HUB_DATA_DIR>/checkpoints.sqlite3``
(``HUB_CHECKPOINT=memory`` or a missing ``langgraph-checkpoint-sqlite`` falls back to the old
in-process ``MemorySaver``).

SqliteSaver stores the *whole* state at every step, so a long conversation would grow the file
quadratically. ``compact_thread`` keeps only the newest checkpoint of each namespace (and its
pending writes, which hold interrupts); it runs after every turn while the graph is idle.
The readable conversation history stays in ``MemoryStore`` (``hub.sqlite3``) as before.
"""
from __future__ import annotations

import logging
import os
import sqlite3
import threading
from pathlib import Path

from langgraph.checkpoint.memory import MemorySaver

from .faults import swallowed
from .memory.store import data_dir

logger = logging.getLogger(__name__)

_SAVERS: dict[str, object] = {}
_SAVERS_LOCK = threading.Lock()


def checkpoint_mode() -> str:
    raw = os.getenv("HUB_CHECKPOINT", "sqlite").strip().lower()
    return "memory" if raw in {"memory", "off", "false", "0", "no"} else "sqlite"


def checkpoint_path() -> Path:
    return data_dir() / "checkpoints.sqlite3"


def sqlite_available() -> bool:
    try:
        from langgraph.checkpoint.sqlite import SqliteSaver  # noqa: F401
    except ImportError:
        return False
    return True


def make_checkpointer(path: str | Path | None = None):
    """One shared saver per database file and process (the CLI and the bot each open it once)."""
    if checkpoint_mode() == "memory":
        return MemorySaver()
    try:
        from langgraph.checkpoint.sqlite import SqliteSaver
    except ImportError:
        logger.warning("langgraph-checkpoint-sqlite chưa cài: dùng MemorySaver (mất yêu cầu đang chờ khi restart). "
                       "Cài: pip install langgraph-checkpoint-sqlite")
        return MemorySaver()
    target = Path(path) if path else checkpoint_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    key = str(target.resolve())
    with _SAVERS_LOCK:
        saver = _SAVERS.get(key)
        if saver is None:
            conn = sqlite3.connect(str(target), check_same_thread=False, timeout=30)
            saver = SqliteSaver(conn)
            saver.setup()
            _SAVERS[key] = saver
    return saver


def graph_messages(app, config: dict) -> list:
    """The messages the checkpointer holds for this thread."""
    try:
        return list(app.get_state(config).values.get("messages") or [])
    except Exception:
        swallowed()
        return []


def has_state(app, config: dict) -> bool:
    """True when the checkpointer already holds this thread's messages (no need to replay history)."""
    return bool(graph_messages(app, config))


def pending_interrupt(app, config: dict) -> str | None:
    """The question an agent is still waiting for on this thread (from a previous run), if any."""
    try:
        state = app.get_state(config)
    except Exception:
        swallowed()
        return None
    found = list(getattr(state, "interrupts", None) or [])
    if not found:
        for task in getattr(state, "tasks", None) or []:
            found.extend(getattr(task, "interrupts", None) or [])
    for item in found:
        value = getattr(item, "value", item)
        if value is not None:
            return str(value)
    return None


def drop_pending(app, config: dict) -> None:
    """Forget a question that is still waiting on this thread (a turn stopped half way must not ask it again)."""
    if pending_interrupt(app, config) is None:
        return
    try:
        app.update_state(config, None, as_node="__end__")       # LangGraph: clears the waiting tasks, keeps the messages
    except Exception as exc:
        logger.debug("could not drop the waiting question: %s", exc)


def compact_thread(saver, thread_id: str) -> int:
    """Keep only the newest checkpoint per namespace (+ its writes) for one thread. Returns rows deleted."""
    conn = getattr(saver, "conn", None)
    cursor = getattr(saver, "cursor", None)
    if conn is None or cursor is None:
        return 0                     # MemorySaver: nothing persisted
    thread = str(thread_id)
    try:
        with cursor() as cur:
            cur.execute(
                "DELETE FROM checkpoints WHERE thread_id = ? AND checkpoint_id NOT IN ("
                " SELECT MAX(c2.checkpoint_id) FROM checkpoints c2"
                " WHERE c2.thread_id = checkpoints.thread_id AND c2.checkpoint_ns = checkpoints.checkpoint_ns)",
                (thread,))
            deleted = cur.rowcount or 0
            cur.execute(
                "DELETE FROM writes WHERE thread_id = ? AND NOT EXISTS ("
                " SELECT 1 FROM checkpoints c WHERE c.thread_id = writes.thread_id"
                " AND c.checkpoint_ns = writes.checkpoint_ns AND c.checkpoint_id = writes.checkpoint_id)",
                (thread,))
            deleted += cur.rowcount or 0
        return deleted
    except sqlite3.Error as exc:     # compaction is housekeeping: never break a turn
        logger.debug("checkpoint compaction skipped: %s", exc)
        return 0


def delete_thread(saver, thread_id: str) -> None:
    remove = getattr(saver, "delete_thread", None)
    if callable(remove):
        try:
            remove(str(thread_id))
        except Exception as exc:
            logger.debug("checkpoint delete skipped: %s", exc)
