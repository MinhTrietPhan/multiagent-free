
"""Run the existing Agent Hub graph through a private Telegram bot.

The bot uses long polling: it runs on the same machine as Agent Hub and does
not expose an inbound HTTP endpoint. Access is restricted by Telegram user ID.
"""
from __future__ import annotations

import asyncio
import itertools
import logging
import re
import os
import threading
import time
import uuid
from collections import deque
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from dotenv import load_dotenv
from langchain_core.messages import AIMessage, HumanMessage, RemoveMessage
from langgraph.types import Command

from ...graph import build_hub
from ...memory import MemoryStore
from ...model_router import TRACKER
from ...registry import AGENTS
from ...tools.builtin import register_builtin_tools
from ...tools.mcp import has_mcp_servers, load_mcp_tools
from ... import act, activity, background, cancel, guard, learn, projects, quick, side
from ...checkpoint import compact_thread, delete_thread, drop_pending, graph_messages, has_state, pending_interrupt
from ...questions import _SHORT_NO, FOLDER, TOOL, cancel_answer, classify, looks_like_answer
from ...memory.store import recall_report
from ...progress import listening
from ...agents.code.undo import undo_command
from ...doctor import run_doctor
from ...documents import DocumentError, answer_document, check_name, extract_text, max_upload_bytes
from ...images import (PRIVACY_NOTE, ImageError, answer_images, describe_images, images_enabled, is_image_path,
                       load_image, max_image_bytes, with_image_text)
from ...privacy import is_secret_name
from ... import menu, retention, speak, video, voice
from ...attachments import attachments_in, safe_upload_name
from ...faults import swallowed
from ...review import run_review
from .buttons import buttons_for, decode, encode, question_token
from . import delivery
from .line import Line, make_processor
from .status import STOPPING, ProgressRelay, run_with_status
from .text import clean_agent_output, render_telegram_html, split_telegram_text
from ...usage import privacy_report, record_turn, usage_report
from ...schedules import ScheduleStore, StoreDamaged, catchup_minutes, inbox_for, missed_text, schedule_reply

if TYPE_CHECKING:                          # optional dependency: imported when the bot starts
    from telegram import Update
    from telegram.ext import ContextTypes

LOGGER = logging.getLogger("agent_hub.telegram")
NETWORK_WAIT = 300                                 # seconds a due job waits for the network
OLD_BUTTON = timedelta(hours=1)                    # after that a button that shuts down, closes or restores does nothing
DATA_UPLOADS = {".xlsx", ".xlsm", ".csv", ".tsv"}   # sent to /data instead of document Q&A


def parse_agent_message(text: str, agent_names: set[str]) -> tuple[str | None, str]:
    """Parse a direct agent prefix such as '/qa explain this'."""
    value = text.strip()
    if not value.startswith("/"):
        return None, value
    head, _, body = value[1:].partition(" ")
    name = head.split("@", 1)[0].lower()
    if name in agent_names:
        return name, body.strip()
    return None, value


class Failed(str):
    """An error shown as the reply: the bot offers to try again. ``again``: the message to run for that, when the work
    itself cannot run twice (the audio of a voice message is gone by then)."""

    again: str

    def __new__(cls, text: str, again: str = ""):
        self = super().__new__(cls, text)
        self.again = again
        return self


def _failed(exc: Exception) -> Failed:
    return Failed(f"Agent Hub gặp lỗi: {type(exc).__name__}: {exc}")


def _heard(on_progress):
    """Steps go to the status message of this request, and so does the answer while it is written."""
    return listening(on_progress, getattr(on_progress, "draft", None))


class TelegramSessionStore:
    """Persist Telegram chat -> LangGraph thread mapping across bot restarts."""

    def __init__(self, directory: Path):
        import sqlite3

        self.path = directory / "telegram_sessions.sqlite3"
        self._sqlite3 = sqlite3
        with closing(self._connect()) as db:
            with db:
                db.execute(
                    "CREATE TABLE IF NOT EXISTS sessions ("
                    "chat_key TEXT PRIMARY KEY, thread_id TEXT NOT NULL)"
                )

    def _connect(self):
        return self._sqlite3.connect(self.path, timeout=15)

    def get_thread(self, chat_key: str) -> str:
        with closing(self._connect()) as db:
            with db:
                row = db.execute(
                    "SELECT thread_id FROM sessions WHERE chat_key=?", (chat_key,)
                ).fetchone()
                if row:
                    return str(row[0])
                thread_id = f"telegram-{uuid.uuid4().hex}"
                db.execute(
                    "INSERT INTO sessions(chat_key, thread_id) VALUES (?, ?)",
                    (chat_key, thread_id),
                )
                return thread_id

    def reset_thread(self, chat_key: str) -> str:
        return self.set_thread(chat_key, f"telegram-{uuid.uuid4().hex}")

    def set_thread(self, chat_key: str, thread_id: str) -> str:
        with closing(self._connect()) as db:
            with db:
                db.execute(
                    "INSERT INTO sessions(chat_key, thread_id) VALUES (?, ?) "
                    "ON CONFLICT(chat_key) DO UPDATE SET thread_id=excluded.thread_id",
                    (chat_key, thread_id),
                )
        return thread_id


class TelegramHub:
    """Adapter that reuses the project's graph, agents, and SQLite history.

    With the durable checkpointer (``hub.checkpoint``) an agent question survives a bot restart:
    "is this chat waiting for an answer?" is read from the graph state, not from process memory.
    """

    def __init__(self, app: Any, store: MemoryStore, sessions: TelegramSessionStore):
        self.app = app
        self.store = store
        self.sessions = sessions
        self.agent_names = {agent.name for agent in AGENTS}
        # Original question per thread while an agent waits for an answer (for the saved history).
        self._pending_questions: dict[str, str] = {}
        # One turn of a conversation (and one agent that changes things) at a time; questions are answered beside it.
        self._invoke_lock = threading.Lock()
        self._main: cancel.Turn | None = None          # the turn that holds the lock
        self._main_thread = ""
        self._caught_up: set[str] = set()
        self._talked: dict[str, list[tuple[str, str]]] = {}       # thread → answered beside a turn, not in its graph state yet
        # Memory suggestion of the last finished turn per chat, sent under the answer with Lưu / Bỏ qua.
        self._memory_offers: dict[str, dict] = {}

    @staticmethod
    def _chat_key(user_id: int, chat_id: int) -> str:
        return f"{user_id}:{chat_id}"

    @contextmanager
    def _alone(self, label: str, on_progress=None, thread: str = ""):
        with self._invoke_lock, _heard(on_progress), cancel.turn(label) as turn:
            self._main, self._main_thread = turn, thread
            try:
                yield turn
            finally:
                self._main, self._main_thread = None, ""

    def busy(self) -> cancel.Turn | None:
        """The turn that is running now, unless that is the one asking."""
        main = self._main
        return main if main is not None and not cancel.inside(main) else None

    def ready(self, user_id: int, chat_id: int) -> bool:
        """May a queued request start: nothing runs, and no agent waits for an answer (a new request would drop it)."""
        return self.busy() is None and not guard.locked() and self.waiting_question(user_id, chat_id) is None

    def reset(self, user_id: int, chat_id: int) -> None:
        """A new conversation; the project of the old one stays chosen."""
        key, desk = self._chat_key(user_id, chat_id), self.desk(user_id, chat_id)
        old, project = desk.current(), desk.project
        self.store.keep_session(old, desk.owner, project or "")            # still listed in /sessions
        delete_thread(getattr(self.app, "checkpointer", None), old)
        desk.open(self.sessions.reset_thread(key), project or "")
        self._pending_questions.pop(old, None)
        self._talked.pop(old, None)

    def desk(self, user_id: int, chat_id: int) -> projects.Desk:
        """The project sessions of this chat (/project, /new, /sessions)."""
        key = self._chat_key(user_id, chat_id)
        return projects.Desk(f"telegram:{key}", self.store, lambda: self.sessions.get_thread(key),
                             lambda thread: self.sessions.set_thread(key, thread), "telegram", self.busy)

    def _offer_memory(self, key: str, message: str, root: str | None) -> None:
        from ...memory.suggest import offer
        try:
            item = offer(message, self.store, root)
        except Exception:
            LOGGER.exception("Memory suggestion failed")
            return
        if item:
            self._memory_offers[key] = item

    def compress(self, user_id: int, chat_id: int, arg: str = "") -> str:
        """/compress for this chat's thread (under the invoke lock: never during a running turn)."""
        from ...compress import compress_thread
        thread_id = self.sessions.get_thread(self._chat_key(user_id, chat_id))
        with self._alone("/compress"):
            TRACKER.begin_turn()
            return compress_thread(self.app, {"configurable": {"thread_id": thread_id}}, arg)

    def take_memory_offer(self, user_id: int, chat_id: int) -> dict | None:
        return self._memory_offers.pop(self._chat_key(user_id, chat_id), None)

    def decide_memory(self, suggestion_id: str, accept: bool) -> str:
        from ...memory.suggest import decide
        return decide(suggestion_id, accept, self.store)

    def waiting_question(self, user_id: int, chat_id: int) -> str | None:
        """The question an agent is still waiting for in this chat (also after a restart)."""
        config = {"configurable": {"thread_id": self.sessions.get_thread(self._chat_key(user_id, chat_id))}}
        return pending_interrupt(self.app, config)

    def active_project(self, user_id: int, chat_id: int) -> str | None:
        """Project this chat works on (the chosen one, then graph state, then the saved thread state)."""
        thread_id = self.sessions.get_thread(self._chat_key(user_id, chat_id))
        if chosen := projects.project_of(self.store, thread_id):
            return chosen
        try:
            root = self.app.get_state({"configurable": {"thread_id": thread_id}}).values.get("active_project_root")
        except Exception:
            swallowed()
            root = None
        return root or self.store.get_active_project(thread_id)

    def run_exclusive(self, user_id: int, chat_id: int, work, on_progress=None,
                      history: tuple[str, str] | None = None, alone: bool = False) -> str:
        """Run non-graph LLM work (documents, review, doctor ping) as a turn: progress, /stop, cost line; optionally
        save it to the chat history as ``(question, agent)``. ``alone``: it changes files or runs agents, so never while
        another agent works."""
        with self._alone(history[0] if history else "", on_progress) if alone else self._beside_turn(history[0] if history else "", on_progress):
            TRACKER.begin_turn()
            try:
                reply = work()
            except cancel.Stopped:
                return cancel.stopped_text()
            except Exception as exc:
                LOGGER.exception("Agent Hub Telegram command failed")
                return _failed(exc)
            if isinstance(reply, guard.Ask):         # nothing was done yet
                return reply
            if history:
                thread_id = self.sessions.get_thread(self._chat_key(user_id, chat_id))
                self.store.save_turn(thread_id, history[0], reply, history[1])
                self._talked.setdefault(thread_id, []).append((history[0], str(reply)[:2000]))     # the next turn knows of it
                record_turn(history[0], history[1], "telegram", source="command")
            return _with_cost(reply)

    @contextmanager
    def _beside_turn(self, label: str, on_progress=None):
        with _heard(on_progress), cancel.turn(label) as turn:
            yield turn

    def quick_context(self, user_id: int, chat_id: int, interface: str = "telegram") -> quick.Context:
        key = self._chat_key(user_id, chat_id)
        thread = self.sessions.get_thread(key)
        extra = {"desk": self.desk(user_id, chat_id), "bound": projects.project_of(self.store, thread)} if interface == "telegram" else {}
        return quick.Context(interface, chat_id, user_id, self.active_project(user_id, chat_id), self.store, thread, extra)

    def run_quick(self, user_id: int, chat_id: int, text: str, on_progress=None, interface: str = "telegram") -> str:
        """A quick command (hub.quick). Those that may call a model take the turn lock like an agent turn."""
        found = quick.find(text)
        if found is None:
            return "Không nhận diện được lệnh. Dùng /help để xem lệnh hỗ trợ."
        command, arg = found
        ctx = self.quick_context(user_id, chat_id, interface)
        if command.uses_llm(arg):
            alone = command.name in _ALONE
            if alone and interface == "telegram" and self.busy():
                return side.Later(text)
            return self.run_exclusive(user_id, chat_id, lambda: command.run(arg, ctx), on_progress,
                                      history=(text.strip(), command.name), alone=alone)
        try:
            reply = command.run(arg, ctx)
            return reply if interface != "telegram" else self._still_asked(user_id, chat_id, ctx.thread, reply)
        except quick.Busy:
            return side.Later(text)
        except Exception as exc:
            LOGGER.exception("Quick command /%s failed", command.name)
            return f"/{command.name} gặp lỗi: {type(exc).__name__}: {exc}"

    def _drop_if_new(self, thread_id: str, config: dict, text: str) -> None:
        """A new request typed while a question waits ("tạo file ra desktop" under "ở đâu? 1. Desktop…"): the question
        gets its cancel answer (no model call), and the message is handled as the new request it is."""
        asked = pending_interrupt(self.app, config)
        kind = classify(asked) if asked else ""
        if not asked or looks_like_answer(kind, text, asked) or cancel_answer(kind) is None:
            return
        with self._invoke_lock:
            for _ in range(4):                           # an agent asking again: cancel that too
                try:
                    if "__interrupt__" not in self.app.invoke(Command(resume=cancel_answer(kind)), config):
                        break
                except Exception:
                    swallowed()
                    break
            drop_pending(self.app, config)
        self._pending_questions.pop(thread_id, None)

    def _kept_question(self, thread_id: str, config: dict, forced: str | None, text: str) -> cancel.Turn | None:
        """A patch (or commands) waits for a yes and this message is about something else: the question stays, and the
        message is answered beside it. None = no such question, or this is the answer to it."""
        asked = pending_interrupt(self.app, config)
        kind = classify(asked) if asked else ""
        if kind not in side.KEPT or forced is None and looks_like_answer(kind, text, asked):
            return None
        values = self.app.get_state(config).values
        label = " ".join(self._pending_questions.get(thread_id, "").split())[:80]
        return cancel.Turn(label, agent=values.get("handoff") or values.get("next") or "", step=asked, waits=True)

    def drop_question(self, user_id: int, chat_id: int) -> None:
        """Say no to the patch that waits, so that the next work can start."""
        thread_id = self.sessions.get_thread(self._chat_key(user_id, chat_id))
        self._drop_if_new(thread_id, {"configurable": {"thread_id": thread_id}}, "/drop")

    def _answer_needs_pin(self, config: dict, answer: str) -> bool:
        """The waiting question is about something the PIN protects (a patch, a command, a folder), and this is not a no."""
        if answer.strip().casefold() in _SHORT_NO:
            return False
        values = self.app.get_state(config).values
        return (values.get("handoff") or values.get("next")) in guard.AGENTS \
            or classify(pending_interrupt(self.app, config) or "") in {FOLDER, TOOL}

    def _forget_last(self, config: dict, messages: list) -> None:
        """Take the refused request and "enter the PIN" out of the conversation: the request comes again right after it."""
        try:
            asked = max((i for i, m in enumerate(messages) if isinstance(m, HumanMessage)), default=len(messages))
            gone = [RemoveMessage(id=m.id) for m in messages[asked:] if getattr(m, "id", None)]
            self.app.update_state(config, {"messages": gone}, as_node="pin")
        except Exception:
            LOGGER.warning("Could not tidy the conversation after a PIN request", exc_info=True)

    def _still_asked(self, user_id: int, chat_id: int, before: str, reply: str) -> str:
        """After moving to another session whose agent was waiting for an answer: show its question again."""
        if self.sessions.get_thread(self._chat_key(user_id, chat_id)) == before:
            return reply
        question = self.waiting_question(user_id, chat_id)
        if not question:
            return reply
        text = f"{str(reply).replace(projects.NEW_TALK, '↩ Làm tiếp việc đang dở.')}\n\n⏸ Phiên này đang chờ bạn trả lời:\n{question}"
        return reply.with_text(text) if isinstance(reply, quick.Reply) else text

    def run_scheduled(self, user_id: int, chat_id: int, text: str) -> str:
        """Run a /schedule command in its own thread so it never answers a pending chat question."""
        key = f"{self._chat_key(user_id, chat_id)}:schedule"
        reply = self.run_message(user_id, chat_id, text, session_key=key, allow_resume=False)
        if self._pending_questions.pop(self.sessions.get_thread(key), None) is not None:
            reply += "\n\n(Lịch chạy không hỗ trợ bước hỏi lại; hãy gửi lệnh trực tiếp để trả lời.)"
        return reply

    def run_message(self, user_id: int, chat_id: int, text: str, session_key: str | None = None,
                    on_progress=None, allow_resume: bool = True, new_turn: bool = True, queued: bool = False) -> str:
        """Answer one message. While another turn runs: beside it, or ``side.Later`` when it has to wait.
        ``queued``: it waited in line, so it never cuts in on a running turn or on a question."""
        key = session_key or self._chat_key(user_id, chat_id)
        thread_id = self.sessions.get_thread(key)
        config = {"configurable": {"thread_id": thread_id}}
        forced, body = parse_agent_message(text, self.agent_names)
        if text.strip().startswith("/") and forced is None:
            if quick.find(text):
                return self.run_quick(user_id, chat_id, text, on_progress,
                                      "telegram" if session_key is None else "schedule")
            return "Không nhận diện được agent. Dùng /help để xem lệnh hỗ trợ."
        scheduled = session_key is not None and not allow_resume
        if session_key is None and allow_resume and (running := self.busy()):
            return side.Later(text, body) if queued else self._answer_beside(user_id, chat_id, text, running, on_progress, new_turn)
        if queued and pending_interrupt(self.app, config) is not None:
            return side.Later(text, body)
        if session_key is None and allow_resume and (waits := self._kept_question(thread_id, config, forced, body)):
            reply = self._answer_beside(user_id, chat_id, text, waits, on_progress, new_turn)
            if isinstance(reply, (side.Later, guard.Ask)):
                return reply
            note = f"{reply}\n\n⏸ {side.describe(waits)}"
            return reply.with_text(note) if isinstance(reply, quick.Reply) else note
        if forced is None and session_key is None and allow_resume:
            self._drop_if_new(thread_id, config, body)
        if forced is None and (scheduled or session_key is None and allow_resume and thread_id not in self._pending_questions
                               and pending_interrupt(self.app, config) is None):
            ctx = self.quick_context(user_id, chat_id, "schedule" if scheduled else "telegram")
            if command := quick.as_command(text, ctx):        # "lấy 20 quán … ra excel" = /collect …
                return self.run_quick(user_id, chat_id, command, on_progress, ctx.interface)
            done = quick.natural(text, ctx)
            if done:
                return done if scheduled else self._still_asked(user_id, chat_id, thread_id, done)
        if forced and not body:
            from ...registry import default_request
            body = default_request(forced)
        if forced and not body:
            return f"Thêm nội dung sau /{forced}. Ví dụ: /{forced} ..."

        ctx = self.quick_context(user_id, chat_id, "schedule" if scheduled else "telegram")
        bound = ctx.extra.get("bound")
        with self._alone(body or text, on_progress, thread_id) as turn, act.acting(ctx):
            if new_turn:        # run_image already began the turn (its vision call is counted too)
                TRACKER.begin_turn()
            try:
                # A plain message answers the agent that is waiting; an explicit /agent command
                # starts a new request instead (the waiting one is dropped by the new run).
                waiting = allow_resume and forced is None and (
                    thread_id in self._pending_questions or pending_interrupt(self.app, config) is not None)
                if waiting and guard.blocks(ctx) and self._answer_needs_pin(config, body):
                    return guard.Ask(text, "🔐 Cần mã PIN trước khi trả lời câu hỏi này.")
                if waiting:
                    original_question = self._pending_questions.get(thread_id) or f"(trả lời yêu cầu đang chờ) {body}"
                    values = self.app.get_state(config).values
                    turn.label, turn.agent = original_question[:80], values.get("handoff") or values.get("next") or ""
                    result = self.app.invoke(Command(resume=body), config)
                else:
                    original_question = body
                    self._pending_questions.pop(thread_id, None)
                    messages = [HumanMessage(content=body)]
                    if not has_state(self.app, config):
                        # Empty checkpoint (new bot database, HUB_CHECKPOINT=memory): replay the
                        # durable SQLite history once so the agents keep the conversation context.
                        messages = side.conversation(self.store, thread_id) + messages
                        self._talked.pop(thread_id, None)            # the saved history has them
                    else:
                        said = [m for q, a in self._talked.pop(thread_id, []) for m in (HumanMessage(q), AIMessage(a))]
                        if thread_id not in self._caught_up:         # the first turn since the bot was started
                            said = side.unseen(self.store, thread_id, graph_messages(self.app, config)) or said
                        messages = said + messages
                    self._caught_up.add(thread_id)
                    payload = {"messages": messages, "forced": forced}
                    if bound:                # back in the session's project, also after a turn about another folder
                        payload["active_project_root"] = bound
                    result = self.app.invoke(payload, config)

                if "__interrupt__" in result:
                    prompt = str(result["__interrupt__"][0].value)
                    self._pending_questions[thread_id] = original_question
                    record_turn(original_question, TRACKER.handoff or TRACKER.route_agent, "telegram", paused=True)
                    return f"{prompt}\n\nTrả lời tin nhắn này để tiếp tục."

                self._pending_questions.pop(thread_id, None)
                if need := (result["messages"][-1].additional_kwargs or {}).get("hub_pin"):
                    self._forget_last(config, result["messages"])
                    return guard.Ask(f"/{need} {body}", str(result["messages"][-1].content))
                made = act.unpack(result["messages"][-1])
                reply = clean_agent_output(str(made))
                if isinstance(made, quick.Reply):
                    reply = made.with_text(reply)
                agent = result.get("handoff") or result.get("next") or forced
                self.store.save_turn(thread_id, original_question, str(reply), agent)
                record_turn(original_question, agent, "telegram")
                compact_thread(getattr(self.app, "checkpointer", None), thread_id)
                if session_key is None:          # not for /schedule runs: nobody typed that message just now
                    learn.note_turn(ctx, original_question, reply)
                    self._offer_memory(key, original_question,
                                       result.get("active_project_root") or self.store.get_active_project(thread_id))
                    if agent in guard.AGENTS and (tip := guard.hint()):
                        reply = reply.with_text(f"{reply}{tip}") if isinstance(reply, quick.Reply) else reply + tip
                return _with_cost(reply, projects.where_line(bound, result.get("active_project_root")))
            except cancel.Stopped:
                self._pending_questions.pop(thread_id, None)
                drop_pending(self.app, config)         # stopped half way: the old question must not come back
                return cancel.stopped_text()
            except Exception as exc:
                LOGGER.exception("Agent Hub Telegram turn failed")
                return _failed(exc)

    def _answer_beside(self, user_id: int, chat_id: int, text: str, running: cancel.Turn, on_progress, new_turn: bool) -> str:
        """Answer while ``running`` goes on, in a throw-away graph thread that starts from the saved conversation."""
        forced, body = parse_agent_message(text, self.agent_names)
        if forced is None and side.asks_progress(body):
            return side.progress_text(running, self.queued())
        thread_id = self.sessions.get_thread(self._chat_key(user_id, chat_id))
        same = running.waits or thread_id == self._main_thread
        if forced and forced not in side.ALLOWED or not same and self.waiting_question(user_id, chat_id) is not None:
            return side.Later(text, body)
        ctx = self.quick_context(user_id, chat_id)
        if forced and not body:
            return f"Thêm nội dung sau /{forced}. Ví dụ: /{forced} ..."
        own = {"configurable": {"thread_id": f"{thread_id}:beside:{uuid.uuid4().hex}"}}
        with self._beside_turn(text, on_progress), act.acting(ctx), side.beside(running):
            if new_turn:
                TRACKER.begin_turn()
            try:
                if forced is None:
                    if command := quick.as_command(text, ctx):
                        return self.run_quick(user_id, chat_id, command, on_progress)
                    if done := quick.natural(text, ctx):
                        return done
                messages = side.conversation(self.store, thread_id, running if same else None)
                payload = {"messages": [*messages, HumanMessage(body)], "forced": forced}
                if root := ctx.extra.get("bound") or ctx.project:
                    payload["active_project_root"] = root
                result = self.app.invoke(payload, own)
                last = (result.get("messages") or [AIMessage("")])[-1]
                if "__interrupt__" in result:                 # it has to ask something: in its turn, not in between
                    return side.Later(text, body)
                if "hub_later" in (last.additional_kwargs or {}):
                    name = last.additional_kwargs["hub_later"]
                    return side.Later(f"/{name} {body}" if name in self.agent_names else text, body)
                made = act.unpack(last)
                reply = clean_agent_output(str(made))
                agent = result.get("handoff") or result.get("next") or forced
                self.store.save_turn(thread_id, body, reply, agent)
                record_turn(body, agent, "telegram")
                self._talked.setdefault(thread_id, []).append((body, reply[:2000]))
                return _with_cost(made.with_text(reply) if isinstance(made, quick.Reply) else reply, projects.where_line(ctx.extra.get("bound")))
            except quick.Busy:
                return side.Later(text, body)
            except cancel.Stopped:
                return cancel.stopped_text()
            except Exception as exc:
                LOGGER.exception("Agent Hub Telegram turn beside another failed")
                return _failed(exc)
            finally:
                delete_thread(getattr(self.app, "checkpointer", None), own["configurable"]["thread_id"])

    def queued(self) -> list[str]:
        """What waits in line (the bot fills it in)."""
        return []

    def work_on_upload(self, user_id: int, chat_id: int, path: Path, caption: str, on_progress=None) -> str | None:
        """The caption asks for something to be done with the file ("giảm dung lượng ảnh này"), else None."""
        from ... import filework
        from ...agents.task.words import on_file
        caption = " ".join((caption or "").split())
        if caption and not caption.startswith("/") and (done := filework.for_upload(caption, path, self.quick_context(user_id, chat_id))):
            return done
        if re.match(r"/task\s+\S", caption) or caption and not caption.startswith("/") and on_file(caption):
            return self.run_message(user_id, chat_id, f"/task {caption.removeprefix('/task').strip()}\nFile: {path}", on_progress=on_progress)
        return None

    def run_image(self, user_id: int, chat_id: int, path: Path, caption: str = "", on_progress=None,
                  name: str | None = None) -> str:
        """Photo / image file with an optional caption.

        Plain caption (or none): one vision request answers it. Caption `/code ...`, `/qa ...`: one vision
        request turns the image into text, then that agent runs on the caption + image text.
        """
        caption = (caption or "").strip()
        if (done := self.work_on_upload(user_id, chat_id, path, caption, on_progress)) is not None:
            return done
        forced, body = parse_agent_message(caption, self.agent_names)
        if caption.startswith("/") and forced is None:
            return ("Caption của ảnh chỉ nhận câu hỏi thường hoặc /" + ", /".join(sorted(self.agent_names))
                    + " (ví dụ: /code sửa lỗi này).")
        try:
            images = [load_image(path)]
        except ImageError as exc:
            return f"Không đọc được ảnh: {exc}"
        label = name or path.name
        if forced is None:
            return self.run_exclusive(user_id, chat_id, lambda: answer_images(images, caption), on_progress,
                                      history=(f"[ảnh {label}] {caption or 'ảnh này có gì?'}", "vision"))
        with self._beside_turn(f"đọc ảnh {label}", on_progress):
            TRACKER.begin_turn()
            try:
                description = describe_images(images, body)
            except cancel.Stopped:
                return cancel.stopped_text()
            except Exception as exc:
                LOGGER.exception("Reading an image for an agent failed")
                return f"Không đọc được nội dung ảnh: {type(exc).__name__}: {exc}"
        request = with_image_text(body or "Xem nội dung ảnh đính kèm và xử lý.", images, description)
        reply = self.run_message(user_id, chat_id, f"/{forced} {request}", on_progress=on_progress, new_turn=False)
        return reply if isinstance(reply, (guard.Ask, side.Later)) else f"{reply}\n\n{PRIVACY_NOTE}"

    def run_video(self, user_id: int, chat_id: int, path: Path, caption: str = "", on_progress=None, name: str = "") -> str:
        """A video sent to the bot: its caption is work to do with the file ("cắt video này …") or a question about it."""
        caption = " ".join((caption or "").split())
        if (done := self.work_on_upload(user_id, chat_id, path, caption, on_progress)) is not None:
            return done
        if caption.startswith("/"):
            return "Chú thích của video chỉ nhận câu hỏi thường (ví dụ: tóm tắt giúp tôi) hoặc việc với file (cắt video này từ 0:10 đến 0:30)."
        label = name or path.name

        def work() -> str:
            try:
                return video.watch_file(path, caption, label)
            except video.VideoError as exc:
                return f"🎬 {exc}"
        reply = self.run_exclusive(user_id, chat_id, work, on_progress, history=(f"[video {label}] {caption or 'video này có gì?'}", "video"))
        video.remember(self.quick_context(user_id, chat_id), str(path))
        return reply

    def run_voice(self, user_id: int, chat_id: int, path: Path, mime: str = "", on_progress=None,
                  transcriber=None) -> str:
        """Voice message: speech -> text (local Whisper or one Gemini request), then a normal message.
        The transcript is shown first so a mishearing is visible; it also answers a waiting question ("có")."""
        with self._beside_turn("tin nhắn thoại", on_progress):
            TRACKER.begin_turn()
            try:
                text, engine = (transcriber or voice.transcribe)(path, mime)
            except cancel.Stopped:
                return cancel.stopped_text()
            except voice.VoiceError as exc:
                return f"🎤 {exc}"
            except Exception as exc:
                LOGGER.exception("Voice transcription failed")
                return f"🎤 Không chuyển được giọng nói thành chữ: {type(exc).__name__}: {exc}"
            finally:
                path.unlink(missing_ok=True)          # the audio is not kept once it is text
        reply = self.run_message(user_id, chat_id, text, on_progress=on_progress, new_turn=False)
        if isinstance(reply, side.Later):
            return reply
        note = f"\n\n_{voice.PRIVACY_NOTE}_" if engine == "gemini" else ""
        shown = f"🎤 «{text}»\n\n{reply}{note}"
        if isinstance(reply, Failed):
            return Failed(shown, again=text)
        return reply.with_text(shown) if isinstance(reply, quick.Reply) else shown


def _with_cost(reply: str, where: str = "") -> str:
    """The reply plus the project and "N request · model" line, keeping the files and buttons of a quick Reply."""
    summary = " · ".join(filter(None, (where, TRACKER.turn_summary())))
    if not summary:
        return reply
    text = f"{reply}\n\n{summary}"
    return reply.with_text(text) if isinstance(reply, quick.Reply) else text


def _allowed_user_id() -> int:
    raw = os.getenv("HUB_TELEGRAM_ALLOWED_USER_ID", "").strip()
    if not raw:
        raise RuntimeError(
            "Thiếu HUB_TELEGRAM_ALLOWED_USER_ID trong .env. "
            "Bot không được khởi chạy nếu chưa giới hạn người dùng."
        )
    try:
        return int(raw)
    except ValueError as exc:
        raise RuntimeError("HUB_TELEGRAM_ALLOWED_USER_ID phải là số nguyên.") from exc


def uploads_dir(store: MemoryStore, chat_id: int) -> Path:
    return store.directory / "uploads" / str(chat_id)


def latest_upload(store: MemoryStore, chat_id: int) -> Path | None:
    folder = uploads_dir(store, chat_id)
    files = [p for p in folder.glob("*") if p.is_file()] if folder.is_dir() else []
    return max(files, key=lambda p: p.stat().st_mtime) if files else None


def clear_uploads(store: MemoryStore, chat_id: int, keep: int = 0) -> int:
    """Delete uploaded files of a chat, newest ``keep`` files excepted; returns how many were removed."""
    folder = uploads_dir(store, chat_id)
    files = [p for p in folder.glob("*") if p.is_file()] if folder.is_dir() else []
    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    for path in files[keep:]:
        path.unlink(missing_ok=True)
    return max(0, len(files) - keep)


def document_answer(path: Path, question: str, name: str | None = None) -> str:
    """Extract + answer one uploaded document, image or video (runs in a worker thread)."""
    if video.is_video_path(path):
        try:
            return video.watch_file(path, question, name or "")
        except video.VideoError as exc:
            return f"🎬 {exc}"
    if is_image_path(path):
        try:
            return answer_images([load_image(path)], question)
        except ImageError as exc:
            return f"Không đọc được ảnh: {exc}"
    try:
        return answer_document(name or path.name, extract_text(path), question)
    except DocumentError as exc:
        return f"Không đọc được tài liệu: {exc}"


def _quick_markup(reply):
    """The buttons of a quick Reply (each runs its command), or None."""
    rows = getattr(reply, "buttons", None)
    if not rows:
        return None
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup
    return InlineKeyboardMarkup([[InlineKeyboardButton(label, callback_data=f"q|{command}") for label, command in row] for row in rows])


async def _send_to_chat(bot, chat_id: int, text: str, reply_markup=None) -> None:
    """Like ``_send_text`` but without a message to reply to (scheduled runs, reminders)."""
    chunks = split_telegram_text(clean_agent_output(text))
    for index, chunk in enumerate(chunks):
        extra = {"reply_markup": reply_markup} if reply_markup is not None and index == len(chunks) - 1 else {}
        try:
            await delivery.send(lambda: bot.send_message(chat_id=chat_id, text=render_telegram_html(chunk),
                                                         parse_mode="HTML", disable_web_page_preview=True, **extra))
        except Exception as exc:
            if exc.__class__.__name__ not in {"BadRequest", "TelegramError"}:
                raise
            await delivery.send(lambda: bot.send_message(chat_id=chat_id, text=chunk, disable_web_page_preview=True, **extra))


async def run_due_schedules(hub, schedules: ScheduleStore, bot, allowed_user_id: int, now=None, outbox: delivery.Outbox | None = None,
                            since: datetime | None = None) -> int:
    """One scheduler tick: run the due jobs of the allowed user (and those made in the CLI / VS Code on this
    machine, user 0), send each result here and leave a copy in the VS Code inbox. ``outbox``: sends what could not be
    sent now; the jobs after it run all the same. ``since``: the bot was locked from then on, what was due waited."""
    ran, missed = 0, []
    inbox = inbox_for(schedules)
    try:
        ready = await asyncio.to_thread(schedules.due, now, {allowed_user_id, 0}, missed, since)
    except StoreDamaged as exc:
        await _send_to_chat(bot, allowed_user_id, f"⚠️ {exc}")
        return 0
    for item in [*missed, *ready]:
        chat_id = item.chat_id or allowed_user_id
        try:
            reply = missed_text(item) if item in missed else \
                await asyncio.to_thread(hub.run_scheduled, item.user_id or allowed_user_id, chat_id, item.command)
        except Exception as exc:          # one broken schedule must not stop the loop
            reply = f"Lịch {item.id} lỗi: {type(exc).__name__}: {exc}"
        try:
            inbox.add(item, reply, now)
        except Exception:
            LOGGER.exception("Could not keep the result for VS Code")
        ran += 1
        text = f"⏰ {item.when} · {item.command}\n\n{reply}"
        try:
            await _send_to_chat(bot, chat_id, text, _quick_markup(reply))
        except Exception as exc:
            LOGGER.warning("Could not send the result of schedule %s: %s", item.id, type(exc).__name__)
            if outbox is not None and delivery.passing(exc):
                outbox.add([background.Event(f"⏰ {item.when}", quick.Reply(text, buttons=getattr(reply, "buttons", ())), chat_id)], kept=True)
    return ran


async def _send_text(message, text: str, reply_markup=None, quote: bool = False) -> None:
    # Split before formatting so Telegram never receives a partial HTML tag.
    chunks = split_telegram_text(clean_agent_output(text))
    for index, chunk in enumerate(chunks):
        markup = reply_markup if index == len(chunks) - 1 else None   # buttons under the last part
        rendered = render_telegram_html(chunk)
        extra = {"do_quote": True} if quote and index == 0 else {}      # other messages stand in between: show what it answers
        try:
            await delivery.send(lambda: message.reply_text(
                rendered, parse_mode="HTML", disable_web_page_preview=True, reply_markup=markup, **extra))
        except Exception as exc:
            # A malformed/unsupported entity must not make the whole reply disappear.
            if exc.__class__.__name__ not in {"BadRequest", "TelegramError"}:
                exc.unsent = "\n\n".join(chunks[index:])                    # for the outbox
                raise
            LOGGER.warning("Telegram HTML rendering failed; sending plain text: %s", exc)
            await delivery.send(lambda: message.reply_text(chunk, disable_web_page_preview=True, reply_markup=markup, **extra))




async def _send_attachments(message, text: str) -> None:
    await _send_files(message, attachments_in(text))


async def _send_files(message, paths) -> None:
    for path in paths:
        if speak.is_speech(path):
            try:
                with path.open("rb") as handle:
                    await message.reply_voice(voice=handle)
                continue
            except Exception as exc:          # voice messages can be blocked by the user's privacy setting
                LOGGER.info("Sending a voice message failed (%s); sending the file", exc)
        if path.suffix.lower() in {".png", ".jpg", ".jpeg"} and path.stat().st_size < 9_000_000:
            try:
                with path.open("rb") as handle:
                    await message.reply_photo(photo=handle, caption=path.name)
                continue
            except Exception as exc:          # very tall full-page shots are refused as photos: send the file
                LOGGER.info("Sending %s as a photo failed (%s); sending it as a file", path.name, exc)
        try:
            with path.open("rb") as handle:
                await message.reply_document(document=handle, filename=path.name)
        except Exception as exc:
            LOGGER.warning("Could not send attachment %s: %s", path.name, exc)


_ALONE = {"auto", "skill", "project"}          # commands that run agents or change the session while they work
_STOP_WORDS = {"stop", "dừng", "dừng lại", "dung", "dung lai", "huỷ", "hủy", "huy", "thôi", "thoi", "ngưng"}


def is_stop_word(text: str, chat_id: int = 0, user_id: int = 0) -> bool:
    """A bare "dừng" while an agent works means /stop; with nothing running it stays the media key. So it does for music
    put on in this chat after the work had started."""
    turns = cancel.running()
    if not turns or " ".join((text or "").casefold().split()).strip(" .!") not in _STOP_WORDS:
        return False
    played = activity.latest(quick.Context("telegram", chat_id, user_id), 7200)
    return not (played and played["at"] >= turns[0].started and played["done"].startswith(("▶️", "⏸")))


def is_hint_update(update) -> bool:
    """Messages about the running turn, which must not wait behind it: /hint, /stop, /lock, a bare "dừng", «Dừng»."""
    if (getattr(getattr(update, "callback_query", None), "data", None) or "").startswith("s|"):       # the button «Dừng»
        return True
    message = getattr(update, "effective_message", None)
    text = (getattr(message, "text", None) or "").lstrip()
    return text.casefold().startswith(("/hint", "/stop", "/lock")) or guard.is_lock_word(text) \
        or is_stop_word(text, *(getattr(getattr(update, name, None), "id", 0) for name in ("effective_chat", "effective_user")))


def hint_first_processor():
    """In order, but nobody waits behind a long turn (see line.py); `/hint …`, `/stop`, `/lock` never wait."""
    return make_processor(is_hint_update)


class BotHandlers:
    """What the bot does with each kind of message; one object per running bot."""

    def __init__(self, hub: TelegramHub, store: MemoryStore, allowed_user_id: int):
        from telegram import InlineKeyboardButton, InlineKeyboardMarkup          # optional dependency: main() has checked it
        self.InlineKeyboardButton, self.InlineKeyboardMarkup = InlineKeyboardButton, InlineKeyboardMarkup
        self.hub, self.store, self.allowed_user_id = hub, store, allowed_user_id
        self.schedules = ScheduleStore(store.directory / "schedules.json")
        self.agent_names = sorted(hub.agent_names)
        self.pad = guard.Pad()
        self.latest_message: dict[int, int] = {}                       # chat → the user's newest message
        self.line = Line(hub.ready)
        self._ids = itertools.count(1)
        self.shown: dict[str, ProgressRelay] = {}                      # requests with a status message now, for «Dừng»
        self.retries: dict[str, tuple] = {}                            # what failed: (work, thread, waiting question)
        self.outbox = delivery.Outbox(lambda: inbox_for(self.schedules), store.directory / "telegram_outbox.json")
        self.pressed: deque[tuple[int, int]] = deque(maxlen=200)       # messages whose command button was used: (chat, message)
        self.locked_from: datetime | None = None                       # schedules due since then wait for the PIN
        self.late: dict[str, Any] = {}                                 # updates that came too late, until the user decides
        self.wanted: set[int] = set()                                  # … and the ones to run after all
        self.clock = timedelta(0)                                      # how far the clock of this computer is ahead of Telegram's
        self.offline_since: float | None = None
        hub.queued = lambda: [job.label for job in self.line.jobs]

    async def only_new(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Before every handler. An edited message was acted on already, and one from hours ago (the computer was off)
        may not be wanted any more: "tắt máy" must not shut down the computer the user has just switched on."""
        from telegram.ext import ApplicationHandlerStop
        if update.edited_message is not None:
            raise ApplicationHandlerStop
        message, user = update.message, update.effective_user
        if message is None or user is None or user.id != self.allowed_user_id or guard.locked():       # locked: only the keypad
            return
        if update.update_id in self.wanted:
            self.wanted.discard(update.update_id)
            return
        text = message.text or message.caption or ""
        if delivery.age(message) - self.clock <= delivery.LATE or guard.is_lock_word(text) or re.match(r"/lock\b", text):
            return
        if re.match(r"/pin\S*\s", text):                                # the handler deletes it, but it may not unlock any more
            try:
                await message.delete()
            except Exception:
                LOGGER.warning("Could not delete a message that may hold the PIN")
            raise ApplicationHandlerStop
        key = str(update.update_id)
        shown = " ".join(text.split())
        shown = f"«{shown[:120]}{'…' if len(shown) > 120 else ''}»" if shown else "tin này"
        try:
            asked = await delivery.send(lambda: message.reply_text(
                f"🕓 Bạn gửi {shown} lúc {message.date.astimezone():%H:%M %d/%m}, khi tôi chưa chạy. Bây giờ còn muốn làm không?", do_quote=True,
                reply_markup=self.InlineKeyboardMarkup([[self.InlineKeyboardButton("▶ Làm đi", callback_data=f"l|{key}|y"),
                                                         self.InlineKeyboardButton("Bỏ qua", callback_data=f"l|{key}|n")]])))
        except Exception as error:                 # after any other exception the library goes on to the real handler
            LOGGER.exception("Could not ask about a late message; it was not run")
            raise ApplicationHandlerStop from error
        sent = getattr(asked, "date", None)
        if isinstance(sent, datetime) and sent.year > 2000 and sent - message.date <= delivery.LATE:
            self.clock = datetime.now(timezone.utc) - sent               # the message is new: this computer's clock is wrong
            try:
                await asked.delete()
            except Exception:
                swallowed()
            return
        self.late[key] = update
        while len(self.late) > 50:
            self.late.pop(next(iter(self.late)))
        raise ApplicationHandlerStop

    async def late_pressed(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        _l, key, choice = ((query.data or "").split("|") + ["", ""])[:3]
        old = self.late.pop(key, None)
        await query.answer(None if old or choice != "y" else "Tin này không còn, bạn gửi lại giúp tôi.")
        try:
            await query.edit_message_reply_markup(reply_markup=None)
        except Exception:
            swallowed()
        if old is not None and choice == "y":
            self.wanted.add(old.update_id)
            await context.application.process_update(old)

    async def authorized(self, update: Update, pin: str = "") -> bool:
        """The owner's account, and the bot is not locked. `pin`: what this is called when it needs the PIN first."""
        user = update.effective_user
        if user is None or user.id != self.allowed_user_id:
            LOGGER.warning("Rejected Telegram update from user_id=%s", getattr(user, "id", None))
            return False
        if update.callback_query is None and update.effective_message is not None:
            self.latest_message[update.effective_chat.id] = update.effective_message.message_id
        if guard.locked():
            if update.callback_query is None and update.effective_message is not None:
                await self.ask_pin(update, guard.pin_command("", quick.Context("telegram")))
            return False
        if pin and guard.blocks(quick.Context("telegram")):
            await self.ask_pin(update, guard.Ask(pin))
            return False
        return True

    async def ask_pin(self, update: Update, asked: str, then=None) -> None:
        """The keypad; `then` runs after the right PIN (default: what `asked` says to run again)."""
        user, chat = update.effective_user, update.effective_chat
        if not isinstance(asked, guard.Ask):                  # locked and only the computer opens it, or no PIN
            await _send_text(update.effective_message, asked)
            return
        text = asked.again
        if then is None and text.startswith("/") and not quick.find(text) and parse_agent_message(text, self.hub.agent_names)[0] is None:
            text = ""                                         # a command of this file (/undo): typed again by the user
        if then is None and text:
            async def then() -> None:
                await self.answer_with_status(update, lambda progress: self.hub.run_message(user.id, chat.id, text, on_progress=progress))
        again = "" if text or not asked.again else " Đúng mã rồi thì gửi lại lệnh này."
        markup = self.InlineKeyboardMarkup([[self.InlineKeyboardButton(label, callback_data=data) for label, data in row]
                                       for row in self.pad.open(then)])
        await update.effective_message.reply_text(f"{asked}{again}", reply_markup=markup)

    async def pin_pressed(self, update: Update) -> None:
        query = update.callback_query
        press = await asyncio.to_thread(self.pad.press, query.data or "")
        await query.answer(press.toast or None, show_alert=press.alert)
        if press.text:
            await query.edit_message_text(press.text)
        if press.run is not None:
            await press.run()

    async def start(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await self.authorized(update) or update.effective_message is None:
            return
        await _send_text(
            update.effective_message,
            "**Agent Hub đã sẵn sàng.** Cứ nhắn việc bạn cần, tôi tự chọn cách làm. Ví dụ:\n"
            "- sửa lỗi ở trang đăng nhập\n- giá vàng hôm nay\n- 30 phút nữa nhắc tôi gọi cho mẹ\n\n"
            "Gửi link, PDF, Word, Excel, ảnh hay tin nhắn thoại cũng được, câu hỏi viết ở chú thích.\n"
            "Gõ / để xem các lệnh hay dùng, /help để xem hướng dẫn.",
            self.InlineKeyboardMarkup([[self.InlineKeyboardButton(label, callback_data=f"q|{command}") for label, command in row] for row in (
                (("Chọn dự án", "/project"), ("Cuộc trò chuyện cũ", "/sessions")), (("Máy tính thế nào", "/status"), ("Chụp màn hình", "/screen")))]),
        )

    async def help_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await self.authorized(update) or update.effective_message is None:
            return
        if not menu.wants_all(" ".join(context.args or [])):
            await _send_text(update.effective_message, menu.short_help())
            return
        lines = ["Agent Hub Telegram", "Cứ nhắn bình thường, tôi tự chọn cách làm. Muốn chỉ định thì gõ:", ""]
        lines.extend(f"/{name} <nội dung>" for name in self.agent_names)
        lines.extend(["/agents — danh sách agent", "/usage [routes] — lượng dùng LLM hôm nay · định tuyến 7 ngày",
                      "/privacy — dữ liệu đã gửi lên LLM",
                      "/allow — thư mục agent được làm việc (xem · thêm · bỏ)",
                      "/hint <gợi ý> — nhắn thêm cho Code Agent đang chạy (vd: lỗi nằm ở hàm update)",
                      "/recall <từ khoá> — tìm lại hội thoại cũ (không gọi LLM)",
                      "/schedule <khi nào> <lệnh> · list · del <id> — lịch bằng lời: 8h, mỗi thứ 2 9h, mỗi 2 tiếng…",
                      "/model [agent] [số | tên | reset] — đổi model ngay trong chat (Gemini, groq:, openrouter:, ollama:, openai:…)",
                      "/compress [ai] [giữ N] — nén các lượt cũ của hội thoại dài thành 1 bản tóm tắt",
                      "/open <trang | link> — mở trang trên máy tính ở nhà "
                      "(hoặc nói: \"mở youtube hoạt hình cho bé\")",
                      "/research deep <câu hỏi> — research sâu (tối đa 6 lần gọi LLM)",
                      "/git [diff | branch <tên> | commit | commit push | push | pr | merge] — git có bước duyệt",
                      "/code plan <yêu cầu> — việc lớn: lập kế hoạch, duyệt một lần, làm từng bước · /code tiếp",
                      "/run [test | build | install | <lệnh>] — chạy lệnh trong project (không gọi LLM)",
                      "/data <file> | <câu hỏi> — phân tích CSV/Excel; gửi file .xlsx/.csv vào đây cũng được",
                      "/browse <url> [mobile] [| câu hỏi] — mở trang, báo lỗi, gửi ảnh chụp",
                      "/web <việc> — bấm nút, điền form trên web giúp bạn; hỏi trước khi gửi · /web lưu <tên> · /web chạy <tên>",
                      "Gửi link (https://…) — tóm tắt trang đó (1 lần gọi LLM)",
                      "Gửi file PDF/DOCX/TXT/MD/code — caption là câu hỏi (1 lần gọi LLM)",
                      "Gửi tin nhắn thoại — chuyển thành chữ rồi xử lý như tin nhắn thường",
                      "Gửi ảnh — caption là câu hỏi (1 lần gọi LLM); caption /code … hoặc /qa … để agent "
                      "dùng nội dung ảnh (+1 lần gọi). Chữ trong ảnh không được che.",
                      "/doc <câu hỏi> — hỏi tiếp file vừa gửi · /doc clear — xoá file đã tải",
                      "/review [đường dẫn] — review thay đổi chưa commit (1 lần gọi LLM)",
                      "/review pr <số> [gửi] — review PR GitHub; gửi = đăng góp ý lên PR",
                      "/undo · /undo list · /undo yes <id> — hoàn tác lần sửa code",
                      "/doctor [ping] — kiểm tra cài đặt (không in giá trị key)",
                      "/reset — bắt đầu cuộc trò chuyện mới", "/help — trợ giúp", "", "Việc hằng ngày:", *quick.help_lines()])
        await _send_text(update.effective_message, "\n".join(lines))

    async def agents_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await self.authorized(update) or update.effective_message is None:
            return
        descriptions = [f"/{a.name} — {a.description}" for a in AGENTS]
        await _send_text(update.effective_message, "\n".join(descriptions))

    async def usage_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await self.authorized(update) or update.effective_message is None:
            return
        await _send_text(update.effective_message, "```\n" + usage_report(" ".join(context.args or [])) + "\n```")

    async def compress_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await self.authorized(update) or update.effective_message is None:
            return
        user, chat = update.effective_user, update.effective_chat

        async def do() -> None:
            text = await asyncio.to_thread(self.hub.compress, user.id, chat.id, " ".join(context.args or []))
            await _send_text(update.effective_message, text)
        await self.when_free(update, "/compress", do)

    async def open_cmd(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await self.authorized(update) or update.effective_message is None:
            return
        from ...opener import open_command
        await _send_text(update.effective_message, await asyncio.to_thread(open_command, " ".join(context.args or [])))

    async def model_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await self.authorized(update) or update.effective_message is None:
            return
        from ...model_choice import model_command as model_reply
        await _send_text(update.effective_message, model_reply(" ".join(context.args or [])))

    async def privacy_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await self.authorized(update) or update.effective_message is None:
            return
        await _send_text(update.effective_message, "```\n" + privacy_report() + "\n```")

    async def allow_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await self.authorized(update, pin="/allow") or update.effective_message is None:
            return
        from ...workspace import allow_command as allow_text
        await _send_text(update.effective_message, allow_text(" ".join(context.args or [])))

    async def recall_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await self.authorized(update) or update.effective_message is None:
            return
        query = " ".join(context.args or [])
        await _send_text(update.effective_message, recall_report(self.store, query))

    async def schedule_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await self.authorized(update, pin="/schedule") or update.effective_message is None:
            return
        args = (update.effective_message.text or "").partition(" ")[2]      # keep ":" "|" and line breaks
        text = await asyncio.to_thread(schedule_reply, args, self.schedules, update.effective_chat.id,
                                       update.effective_user.id)
        await _send_text(update.effective_message, text)

    async def scheduler_loop(self, app) -> None:
        while True:
            await asyncio.sleep(30)
            try:
                if await self.look_at_schedules(app.bot) and self.line.jobs:
                    app.create_task(self.line.go())
            except Exception:
                LOGGER.exception("Scheduled run failed")

    async def look_at_schedules(self, bot, now: datetime | None = None) -> int:
        now = now or datetime.now()
        if guard.locked():                                 # they run once the bot is unlocked
            self.locked_from = self.locked_from or now
            return 0
        if await self.wait_for_network(bot, now):
            return 0
        ran = await run_due_schedules(self.hub, self.schedules, bot, self.allowed_user_id, now, self.outbox, self.locked_from)
        self.locked_from = None
        return ran

    async def wait_for_network(self, bot, now: datetime | None = None) -> bool:
        """A job is due but the network is not there yet (the computer has just woken up): give it a few minutes, a
        search would only fail. Never so long that the job gets too old to run."""
        now = now or datetime.now()
        late = [now - at for item in await asyncio.to_thread(self.schedules.list)
                if item.user_id in {self.allowed_user_id, 0} and (at := item.next_at) is not None and at <= now]
        if not late:
            return False
        try:
            await bot.get_me()
        except Exception as error:
            since = self.offline_since = self.offline_since or time.monotonic()
            soon_too_old = any(timedelta(0) < timedelta(minutes=catchup_minutes()) - x < timedelta(minutes=2) for x in late)
            return delivery.passing(error) and time.monotonic() - since < NETWORK_WAIT and not soon_too_old
        self.offline_since = None
        return False

    async def background_loop(self, app) -> None:
        """Reminders, timers, watched pages…: not behind the turn lock, an agent at work must not delay them."""
        while True:
            await asyncio.sleep(background.TICK)
            try:
                self.outbox.add(await asyncio.to_thread(background.collect))
                if guard.locked():                          # what comes up while the bot is locked waits
                    self.outbox.hold("bot đang khoá")
                else:
                    await self.outbox.flush(lambda event: self.deliver_event(app.bot, event))
            except Exception:
                LOGGER.exception("Background delivery failed")

    async def deliver_event(self, bot, event) -> None:
        chat_id = event.chat_id or self.allowed_user_id
        rows = getattr(event.text, "buttons", None)
        markup = self.InlineKeyboardMarkup([[self.InlineKeyboardButton(label, callback_data=f"q|{command}")
                                        for label, command in row] for row in rows]) if rows else None
        if event.title == "Câu trả lời" and markup is None:                      # it may be the question of an agent that still waits
            question = await asyncio.to_thread(self.hub.waiting_question, self.allowed_user_id, chat_id)
            markup = self.question_markup(question) if question and question in event.text else None
        await _send_to_chat(bot, chat_id, delivery.late_note(event) + event.text, markup)
        for path in getattr(event.text, "files", []):
            try:
                with Path(path).open("rb") as handle:
                    await bot.send_document(chat_id=chat_id, document=handle, filename=Path(path).name)
            except Exception:                               # the text is there: do not say everything again
                LOGGER.exception("Could not send %s", Path(path).name)

    async def start_scheduler(self, app) -> None:
        from telegram import BotCommand

        from .service import mark_ready
        mark_ready(getattr(app.bot, "username", "") or "")        # Telegram accepted the token
        try:          # the "/" menu in Telegram; a failure here must not stop the bot
            await app.bot.set_my_commands([BotCommand(name, text) for name, text in menu.MAIN])
        except Exception:
            LOGGER.warning("Could not set the Telegram command menu", exc_info=True)
        app.create_task(self.scheduler_loop(app))
        app.create_task(self.background_loop(app))

    async def reset_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await self.authorized(update) or update.effective_message is None:
            return
        user, chat = update.effective_user, update.effective_chat

        async def do() -> None:
            self.hub.reset(user.id, chat.id)
            project = self.hub.desk(user.id, chat.id).project
            await _send_text(update.effective_message, "Đã bắt đầu hội thoại mới" + (f" trong dự án {projects.label(project)}" if project else "")
                             + ". Hội thoại cũ vẫn được giữ: /sessions")
        await self.when_free(update, "/reset", do)

    async def put_in_line(self, update: Update, label: str, run) -> None:
        """This has to wait for the running work: say so, with a way out."""
        from ...agents.code import hints
        ahead, running = len(self.line.jobs), self.hub.busy()
        job = self.line.add(label, (update.effective_user.id, update.effective_chat.id), run)
        rows = [[("✖ Bỏ việc này", f"w|{job.id}|x")]]
        if running is not None and running.agent == "code" and hints.running() and not label.startswith("/"):
            rows.insert(0, [("💡 Đưa luôn vào việc đang làm", f"w|{job.id}|h")])
        waits = running is None and await asyncio.to_thread(self.hub.waiting_question, *job.chat)
        if waits:
            rows.insert(0, [("↪ Huỷ bản sửa cũ, làm việc này luôn", f"w|{job.id}|r")])
        markup = self.InlineKeyboardMarkup([[self.InlineKeyboardButton(text, callback_data=data) for text, data in row] for row in rows])
        await _send_text(update.effective_message, side.queued_text(label, running, ahead, bool(waits)), markup)
        await self.line.go()                                       # the work may have ended just now

    async def when_free(self, update: Update, label: str, do) -> None:
        """Commands that change the conversation or files: right away, or in line behind the running agent."""
        await (self.put_in_line(update, label, do) if self.hub.busy() else do())

    async def line_pressed(self, query) -> None:
        from ...agents.code import hints
        _w, job_id, choice = ((query.data or "").split("|") + ["", ""])[:3]
        job = self.line.take(job_id)
        await query.answer(None if job else "Việc này đã được làm hoặc đã bỏ.")
        if job is None:
            text = None
        elif choice == "h" and hints.running():
            text = f"💡 «{job.label}»\n{hints.add_hint(job.label)}"
        elif choice == "r":                                   # no to the patch that waits; this one comes next
            await asyncio.to_thread(self.hub.drop_question, *job.chat)
            self.line.jobs.insert(0, job)
            text = f"✖ Đã huỷ bản sửa cũ. Làm ngay: «{job.label}»"
        elif choice == "h":                                   # the agent has just finished: it keeps its place
            self.line.jobs.insert(0, job)
            text = f"Việc trước đã xong, «{job.label}» được làm ngay sau đây."
        else:
            text = f"✖ Đã bỏ «{job.label}»."
        try:
            await (query.edit_message_text(text) if text else query.edit_message_reply_markup(reply_markup=None))
        except Exception:
            LOGGER.debug("Could not update the queue message", exc_info=True)
        await self.line.go()

    def drop_line(self) -> str:
        count = self.line.clear()
        return f"\nĐã bỏ {count} việc đang xếp hàng." if count else ""

    def question_markup(self, question: str | None):
        rows = buttons_for(question or "")
        if not rows:
            return None
        token = question_token(question)
        return self.InlineKeyboardMarkup([[self.InlineKeyboardButton(label, callback_data=encode(answer, token))
                                      for label, answer in row] for row in rows])

    async def answer_with_status(self, update: Update, work) -> None:
        """Show a live "⏳ <bước> · Ns" status while ``work(on_progress)`` runs, then send the answer.
        When the answer is an agent question (approve patch, choose project...), buttons are attached."""
        before, key, relay = update.effective_message.message_id, str(next(self._ids)), ProgressRelay()
        stop = self.InlineKeyboardMarkup([[self.InlineKeyboardButton("⏹ Dừng", callback_data=f"s|{key}")]])

        async def deliver(reply: str, clear) -> None:
            if isinstance(reply, side.Later):          # it goes in line below, which may take long
                return
            quote = self.latest_message.get(update.effective_chat.id, before) != before and update.callback_query is None
            markup = await self.retry_markup(update, reply, work) if isinstance(reply, Failed) else None
            await self.deliver(update, reply, quote, markup, clear)
        self.shown[key] = relay
        try:
            reply = await run_with_status(update.effective_message, work, relay=relay, markup=stop, deliver=deliver)
            if isinstance(reply, side.Later):
                await self.deliver(update, reply)
            await self.send_memory_offer(update)
        except Exception:                          # what waits in line must go on
            LOGGER.exception("An answer could not be delivered")
        finally:
            self.shown.pop(key, None)
        await self.line.go()

    async def stop_pressed(self, query) -> None:
        """«Dừng» under a status message: that request only (/stop is for everything)."""
        relay = self.shown.get((query.data or "")[2:])
        if relay is not None:
            relay.stop()
        await query.answer(None if relay else "Việc này đã xong.")
        try:
            await (query.edit_message_text(STOPPING) if relay else query.edit_message_reply_markup(reply_markup=None))
        except Exception:
            LOGGER.debug("Could not update the status message", exc_info=True)

    async def _standing(self, user_id: int, chat_id: int) -> tuple[str, str]:
        """The conversation and the question that waits in it."""
        question = await asyncio.to_thread(self.hub.waiting_question, user_id, chat_id)
        return self.hub.sessions.get_thread(self.hub._chat_key(user_id, chat_id)), question or ""

    async def retry_markup(self, update: Update, reply: Failed, work):
        user, chat = update.effective_user, update.effective_chat
        if reply.again:
            def work(progress):
                return self.hub.run_message(user.id, chat.id, reply.again, on_progress=progress)
        try:
            standing = await self._standing(user.id, chat.id)
        except Exception:
            LOGGER.exception("Could not offer to try again")
            return None
        key = str(next(self._ids))
        self.retries[key] = (work, *standing)
        for old in list(self.retries)[:-20]:
            del self.retries[old]
        return self.InlineKeyboardMarkup([[self.InlineKeyboardButton("↻ Thử lại", callback_data=f"r|{key}")]])

    async def retry_pressed(self, update: Update) -> None:
        """The same request again, only where it failed: a repeated "y" must never answer another question."""
        query, user, chat = update.callback_query, update.effective_user, update.effective_chat
        work, *standing = self.retries.pop((query.data or "")[2:], (None,))
        fresh = work is not None and tuple(standing) == await self._standing(user.id, chat.id)
        await query.answer(None if fresh else "Nút này đã cũ. Bạn gửi lại yêu cầu nhé.")
        try:
            await query.edit_message_reply_markup(reply_markup=None)
        except Exception:
            swallowed()
        if fresh:
            await self.answer_with_status(update, work)

    async def deliver(self, update: Update, reply: str, quote: bool = False, markup=None, sent=None) -> None:
        if isinstance(reply, side.Later):
            user, chat, request = update.effective_user, update.effective_chat, str(reply)
            await self.put_in_line(update, reply.label, lambda: self.answer_with_status(
                update, lambda progress: self.hub.run_message(user.id, chat.id, request, on_progress=progress, queued=True)))
            return
        markup = markup or await self.waiting_markup(update, reply)
        if self.line.jobs and not isinstance(reply, guard.Ask) and await asyncio.to_thread(self.hub.waiting_question, update.effective_user.id, update.effective_chat.id):      # it stands still until then
            text = f"{reply}\n\n⏭ Bạn trả lời xong tôi làm tiếp: «{self.line.jobs[0].label}»"
            reply = reply.with_text(text) if isinstance(reply, quick.Reply) else text
        await self.send_reply(update, reply, markup, quote, sent)

    async def waiting_markup(self, update: Update, reply: str):
        """Buttons of the agent's question when the reply shows it."""
        user, chat = update.effective_user, update.effective_chat
        try:
            question = await asyncio.to_thread(self.hub.waiting_question, user.id, chat.id)
            return self.question_markup(question) if question and question in reply else None
        except Exception:
            LOGGER.exception("Could not build answer buttons")
            return None

    async def send_reply(self, update: Update, reply: str, markup=None, quote: bool = False, sent=None) -> None:
        """Text, then screenshots/charts named in it and the files of a quick Reply. ``sent``: called once the text is there."""
        if isinstance(reply, guard.Ask):
            await self.ask_pin(update, reply)
            return
        buttons = getattr(reply, "buttons", None)
        if markup is None and buttons:
            markup = self.InlineKeyboardMarkup([[self.InlineKeyboardButton(label, callback_data=f"q|{command}")
                                            for label, command in row] for row in buttons])
        unsent = ""
        try:
            await _send_text(update.effective_message, reply, markup, quote)
        except Exception as error:
            unsent = getattr(error, "unsent", "")
            if not unsent or not delivery.passing(error):
                raise
            LOGGER.warning("Telegram is not reachable, the answer waits: %s", type(error).__name__)
            self.outbox.pause(error)
        if sent is not None:
            await sent()
        if unsent:                                                   # the rest of it, once there is a network again
            files = dict.fromkeys([*attachments_in(reply), *getattr(reply, "files", [])])
            self.outbox.add([background.Event("Câu trả lời", quick.Reply(unsent, files, buttons or ()), update.effective_chat.id)], kept=True)
            return
        await _send_attachments(update.effective_message, reply)
        await _send_files(update.effective_message, getattr(reply, "files", []))
        await self.send_spoken(update, reply)

    async def send_spoken(self, update: Update, reply: str) -> None:
        """/voice: the answer read aloud after its text; a failure only goes to the log."""
        message, chat = update.effective_message, update.effective_chat
        from_voice = update.callback_query is None and bool(getattr(message, "voice", None))
        if any(speak.is_speech(p) for p in getattr(reply, "files", [])) or not speak.wanted(chat.id, from_voice):
            return
        text = reply.split("\n\n", 1)[-1] if from_voice and reply.startswith("🎤 «") else reply      # not the transcript
        try:
            path = await asyncio.to_thread(speak.make, text)
        except speak.SpeakError as exc:
            LOGGER.info("No spoken reply: %s", exc)
            return
        await _send_files(message, [path])

    async def send_memory_offer(self, update: Update) -> None:
        """The agent's suggestion of something to remember: saved only when the user taps Lưu."""
        from ...memory.suggest import offer_text
        user, chat = update.effective_user, update.effective_chat
        item = self.hub.take_memory_offer(user.id, chat.id)
        if not item:
            return
        markup = self.InlineKeyboardMarkup([[self.InlineKeyboardButton("💾 Lưu", callback_data=f"m|{item['id']}|y"),
                                        self.InlineKeyboardButton("Bỏ qua", callback_data=f"m|{item['id']}|n")]])
        await delivery.send(lambda: update.effective_message.reply_text(offer_text(item), reply_markup=markup))

    async def button_pressed(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if query is None:
            return
        user = update.effective_user
        if (query.data or "").startswith("p|") and user is not None and user.id == self.allowed_user_id:      # also when locked
            await self.pin_pressed(update)
            return
        if not await self.authorized(update):
            await query.answer("🔒 Bot đang khoá: /pin" if user is not None and user.id == self.allowed_user_id else None)
            return
        if (query.data or "").startswith("l|"):                   # a message that came too late: Làm đi / Bỏ qua
            await self.late_pressed(update, context)
            return
        user, chat = update.effective_user, update.effective_chat
        if (query.data or "").startswith("m|"):                   # memory suggestion: Lưu / Bỏ qua
            _m, suggestion_id, choice = ((query.data or "").split("|") + ["", ""])[:3]
            text = await asyncio.to_thread(self.hub.decide_memory, suggestion_id, choice == "y")
            await query.answer()
            try:
                await query.edit_message_text(text)
            except Exception:
                swallowed()
                await query.message.reply_text(text)
            return
        if (query.data or "").startswith("s|"):
            await self.stop_pressed(query)
            return
        if (query.data or "").startswith("r|"):
            await self.retry_pressed(update)
            return
        if (query.data or "").startswith("w|"):                   # a queued request: drop it, or hand it to the running agent
            await self.line_pressed(query)
            return
        if (query.data or "").startswith("q|"):                   # a button of a quick command: runs that command
            tapped = (chat.id, getattr(query.message, "message_id", 0))
            old = delivery.age(query.message) - self.clock > OLD_BUTTON and quick.is_serious(query.data[2:])
            again = tapped in self.pressed                         # a second tap before the keyboard has gone
            self.pressed.append(tapped)
            await query.answer("Nút này đã cũ. Bạn nhắn lại nếu vẫn muốn làm." if old else None)
            if again:
                return
            try:
                await query.edit_message_reply_markup(reply_markup=None)
            except Exception:
                swallowed()
            if not old:
                await self.run_quick_update(update, (query.data or "")[2:])
            return
        parsed = decode(query.data or "")
        question = await asyncio.to_thread(self.hub.waiting_question, user.id, chat.id)
        stale = parsed is None or question is None or question_token(question) != parsed[0]
        await query.answer("Nút này thuộc yêu cầu đã xong hoặc đã đổi; dùng tin nhắn mới nhất." if stale else None)
        try:
            await query.edit_message_reply_markup(reply_markup=None)    # one tap per question
        except Exception:
            swallowed()
        if stale:
            return
        answer = parsed[1]
        await self.answer_with_status(update, lambda progress: self.hub.run_message(user.id, chat.id, answer,
                                                                          on_progress=progress))

    async def run_quick_update(self, update: Update, text: str) -> None:
        user, chat = update.effective_user, update.effective_chat
        found = quick.find(text)
        if found and found[0].uses_llm(found[1]):
            await self.answer_with_status(update, lambda progress: self.hub.run_quick(user.id, chat.id, text, progress))
            return
        reply = await asyncio.to_thread(self.hub.run_quick, user.id, chat.id, text)
        if found and found[0].name in {"stop", "lock"}:
            reply = str(reply) + self.drop_line()
        await self.deliver(update, reply)

    async def quick_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        text = (update.effective_message.text or "") if update.effective_message is not None else ""
        if re.match(r"/pin\S*\s", text) and update.effective_user is not None and update.effective_user.id == self.allowed_user_id:
            try:
                await update.effective_message.delete()       # somebody typed the PIN into the chat: do not leave it there
            except Exception:
                LOGGER.warning("Could not delete a message that may hold the PIN")
        if not await self.authorized(update) or update.effective_message is None:
            return
        await self.run_quick_update(update, text)

    async def agent_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await self.authorized(update) or update.effective_message is None:
            return
        text = update.effective_message.text or ""
        user, chat = update.effective_user, update.effective_chat
        await self.answer_with_status(
            update, lambda progress: self.hub.run_message(user.id, chat.id, text, on_progress=progress))

    async def text_message(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await self.authorized(update) or update.effective_message is None:
            return
        text = update.effective_message.text or ""
        user, chat = update.effective_user, update.effective_chat
        if is_stop_word(text, chat.id, user.id):
            await _send_text(update.effective_message, cancel.stop_reply() + self.drop_line())
            return
        if guard.is_lock_word(text):
            await _send_text(update.effective_message, guard.lock_command("", None) + self.drop_line())
            return
        await self.answer_with_status(
            update, lambda progress: self.hub.run_message(user.id, chat.id, text, on_progress=progress))

    async def undo_cmd(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await self.authorized(update, pin="/undo") or update.effective_message is None:
            return
        user, chat = update.effective_user, update.effective_chat
        args = " ".join(context.args or [])

        def work() -> str:
            return undo_command(args, self.hub.active_project(user.id, chat.id))

        async def do() -> None:          # never restore files while a code-agent turn is writing them
            reply = await asyncio.to_thread(lambda: self.hub.run_exclusive(user.id, chat.id, work, alone=True))
            await _send_text(update.effective_message, reply)
        await self.when_free(update, f"/undo {args}".strip(), do)

    async def doctor_cmd(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await self.authorized(update) or update.effective_message is None:
            return
        ping = any(arg.lower() == "ping" for arg in context.args or [])
        if ping:
            user, chat = update.effective_user, update.effective_chat
            reply = await asyncio.to_thread(self.hub.run_exclusive, user.id, chat.id, lambda: run_doctor(ping=True))
        else:
            reply = await asyncio.to_thread(run_doctor)
        await _send_text(update.effective_message, reply)

    async def review_cmd(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        posts = len(context.args or []) > 2                    # /review pr 12 gửi: writes on GitHub
        if not await self.authorized(update, pin="/review" if posts else "") or update.effective_message is None:
            return
        user, chat = update.effective_user, update.effective_chat
        args = " ".join(context.args or [])

        def work(progress) -> str:
            return self.hub.run_exclusive(
                user.id, chat.id, lambda: run_review(args, self.hub.active_project(user.id, chat.id)),
                on_progress=progress, history=(f"/review {args}".strip(), "review"))

        await self.answer_with_status(update, work)

    def ask_document(self, update: Update, path: Path, question: str, name: str):
        user, chat = update.effective_user, update.effective_chat
        label = f"[tài liệu {name}] {question or 'tóm tắt'}"

        def work(progress) -> str:
            if (done := self.hub.work_on_upload(user.id, chat.id, path, question, progress)) is not None:
                return done
            return self.hub.run_exclusive(user.id, chat.id, lambda: document_answer(path, question, name),
                                     on_progress=progress, history=(label, "docs"))

        return self.answer_with_status(update, work)

    async def doc_cmd(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await self.authorized(update) or update.effective_message is None:
            return
        chat = update.effective_chat
        args = " ".join(context.args or []).strip()
        if args.lower() in {"clear", "xoá", "xóa"}:
            removed = clear_uploads(self.store, chat.id)
            await _send_text(update.effective_message,
                             f"Đã xoá {removed} file đã tải lên." if removed else "Không có file nào để xoá.")
            return
        path = latest_upload(self.store, chat.id)
        if path is None:
            await _send_text(update.effective_message,
                             "Chưa có tài liệu nào. Gửi file PDF/DOCX/TXT (caption là câu hỏi), "
                             "sau đó dùng /doc <câu hỏi> để hỏi tiếp.")
            return
        await self.ask_document(update, path, args, path.name)

    async def document_message(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await self.authorized(update) or update.effective_message is None:
            return
        message, chat = update.effective_message, update.effective_chat
        document = message.document
        if document is None:
            return
        name = document.file_name or "document"
        if is_image_path(name):              # image sent "as file" (uncompressed): same flow as a photo
            await self.image_message(update, document, name, getattr(document, "file_size", None))
            return
        if video.is_video_path(name) or str(getattr(document, "mime_type", "") or "").startswith("video/"):      # sent "as file"
            await self.receive_video(update, document, name)
            return
        data_file = Path(name).suffix.lower() in DATA_UPLOADS     # spreadsheets go to the Data Agent
        words = Path(name).suffix.lower() in retention.SUBTITLES and retention.waiting(self.hub.quick_context(update.effective_user.id, chat.id))
        from_studio = words or Path(name).suffix.lower() in retention.KINDS       # YouTube Studio: a csv or a zip
        try:
            if (data_file or from_studio) and is_secret_name(Path(name).name):
                raise DocumentError(f"Từ chối đọc {Path(name).name}: tên file giống file bí mật.")
            if not data_file and not from_studio:
                check_name(name)             # secret-looking names are refused before any download
        except DocumentError as exc:
            await _send_text(message, str(exc))
            return
        limit = max_upload_bytes()
        too_big = (f"File quá lớn. Giới hạn {limit / 1048576:.0f} MB (HUB_DOC_MAX_MB, tối đa 20 MB "
                   "vì Telegram không cho bot tải file lớn hơn).")
        if document.file_size and document.file_size > limit:
            await _send_text(message, too_big)
            return
        folder = uploads_dir(self.store, chat.id)
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / safe_upload_name(name)
        try:
            telegram_file = await document.get_file()
            await telegram_file.download_to_drive(custom_path=target)
        except Exception as exc:
            LOGGER.exception("Telegram document download failed")
            await _send_text(message, f"Không tải được file từ Telegram: {type(exc).__name__}: {exc}")
            return
        if target.stat().st_size > limit:
            target.unlink(missing_ok=True)
            await _send_text(message, too_big)
            return
        clear_uploads(self.store, chat.id, keep=5)       # keep only the newest few uploads per chat
        if words or from_studio and await asyncio.to_thread(retention.looks_like, target):
            user, request = update.effective_user, retention.command_for(target, message.caption or "")
            await self.answer_with_status(update, lambda progress: self.hub.run_message(user.id, chat.id, request, on_progress=progress))
            return
        if Path(name).suffix.lower() == ".zip":          # any other zip: refused as before
            target.unlink(missing_ok=True)
            try:
                check_name(name)
            except DocumentError as exc:
                await _send_text(message, str(exc))
            return
        if data_file:                                # 0 requests for the overview and plain questions
            request = f'/data "{target}" | {(message.caption or "").strip()}'.rstrip(" |")
            user = update.effective_user
            await self.answer_with_status(update, lambda progress: self.hub.run_message(user.id, chat.id, request,
                                                                              on_progress=progress))
            return
        await self.ask_document(update, target, (message.caption or "").strip(), name)

    async def image_message(self, update: Update, telegram_object, name: str, size: int | None) -> None:
        message, chat, user = update.effective_message, update.effective_chat, update.effective_user
        if not images_enabled():
            await _send_text(message, "Gửi ảnh đang tắt (HUB_IMAGES=false).")
            return
        if is_secret_name(name):
            await _send_text(message, f"Từ chối {name}: tên file giống file bí mật.")
            return
        limit = max_image_bytes()
        if size and size > limit:
            await _send_text(message, f"Ảnh quá lớn. Giới hạn {limit / 1048576:.0f} MB (HUB_IMAGE_MAX_MB).")
            return
        folder = uploads_dir(self.store, chat.id)
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / safe_upload_name(name)
        try:
            telegram_file = await telegram_object.get_file()
            await telegram_file.download_to_drive(custom_path=target)
        except Exception as exc:
            LOGGER.exception("Telegram image download failed")
            await _send_text(message, f"Không tải được ảnh từ Telegram: {type(exc).__name__}: {exc}")
            return
        clear_uploads(self.store, chat.id, keep=5)
        caption = (message.caption or "").strip()
        await self.answer_with_status(update, lambda progress: self.hub.run_image(
            user.id, chat.id, target, caption, on_progress=progress, name=name))

    async def video_message(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """A video, a round video message or a GIF (Telegram makes it a silent mp4)."""
        if not await self.authorized(update) or update.effective_message is None:
            return
        message = update.effective_message
        if clip := message.video or message.video_note or message.animation:
            await self.receive_video(update, clip, getattr(clip, "file_name", None) or f"video-{clip.file_unique_id}.mp4")

    async def receive_video(self, update: Update, telegram_object, name: str) -> None:
        message, chat, user = update.effective_message, update.effective_chat, update.effective_user
        if not video.enabled():
            await _send_text(message, "Xem video đang tắt (HUB_VIDEO=false).")
            return
        if is_secret_name(name):
            await _send_text(message, f"Từ chối {name}: tên file giống file bí mật.")
            return
        size = getattr(telegram_object, "file_size", None)
        if size and size > video.TELEGRAM_BYTES:
            await _send_text(message, f"🎬 Video nặng {size / 1048576:.0f} MB, Telegram chỉ cho bot tải file tới 20 MB. Bạn gửi link YouTube, "
                             "hoặc nếu video có trên máy tính thì nhắn đường dẫn của nó, ví dụ: tóm tắt video \"D:\\Quay\\buổi 3.mp4\"")
            return
        folder = uploads_dir(self.store, chat.id)
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / safe_upload_name(name if video.is_video_path(name) else f"{name}.mp4")
        try:
            telegram_file = await telegram_object.get_file()
            await telegram_file.download_to_drive(custom_path=target)
        except Exception as exc:
            LOGGER.exception("Telegram video download failed")
            await _send_text(message, f"Không tải được video từ Telegram: {type(exc).__name__}: {exc}")
            return
        clear_uploads(self.store, chat.id, keep=5)
        caption = (message.caption or "").strip()
        await self.answer_with_status(update, lambda progress: self.hub.run_video(
            user.id, chat.id, target, caption, on_progress=progress, name=name))

    async def voice_message(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await self.authorized(update) or update.effective_message is None:
            return
        message, chat, user = update.effective_message, update.effective_chat, update.effective_user
        audio = message.voice or message.audio
        if audio is None:
            return
        try:
            voice.check(getattr(audio, "duration", None), getattr(audio, "file_size", None))
        except voice.VoiceError as exc:
            await _send_text(message, f"🎤 {exc}")
            return
        mime = getattr(audio, "mime_type", "") or "audio/ogg"
        suffix = next((ext for ext, m in voice.AUDIO_MIME.items() if m == mime), ".ogg")
        folder = uploads_dir(self.store, chat.id)
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / f"voice-{audio.file_unique_id}{suffix}"
        try:
            telegram_file = await audio.get_file()
            await telegram_file.download_to_drive(custom_path=target)
        except Exception as exc:
            LOGGER.exception("Telegram voice download failed")
            await _send_text(message, f"Không tải được tin nhắn thoại: {type(exc).__name__}: {exc}")
            return
        await self.answer_with_status(update, lambda progress: self.hub.run_voice(user.id, chat.id, target, mime,
                                                                        on_progress=progress))

    async def photo_message(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await self.authorized(update) or update.effective_message is None or not update.effective_message.photo:
            return
        photo = update.effective_message.photo[-1]          # largest size Telegram kept
        await self.image_message(update, photo, f"photo-{photo.file_unique_id}.jpg", photo.file_size)

    async def hint_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await self.authorized(update) or update.effective_message is None:
            return
        from ...agents.code.hints import add_hint
        await _send_text(update.effective_message, add_hint(" ".join(context.args or [])))

    def register(self, application) -> None:
        from telegram import Update
        from telegram.ext import CallbackQueryHandler, CommandHandler, MessageHandler, TypeHandler, filters
        application.add_handler(TypeHandler(Update, self.only_new), group=-1)
        application.add_handler(CommandHandler("start", self.start))
        application.add_handler(CommandHandler("recall", self.recall_command))
        application.add_handler(CommandHandler("schedule", self.schedule_command))
        application.add_handler(CommandHandler("model", self.model_command))
        application.add_handler(CommandHandler("compress", self.compress_command))
        application.add_handler(CommandHandler("open", self.open_cmd))
        application.add_handler(CommandHandler("help", self.help_command))
        application.add_handler(CommandHandler("agents", self.agents_command))
        application.add_handler(CommandHandler("reset", self.reset_command))
        application.add_handler(CommandHandler("usage", self.usage_command))
        application.add_handler(CommandHandler("privacy", self.privacy_command))
        application.add_handler(CommandHandler("allow", self.allow_command))
        application.add_handler(CommandHandler("hint", self.hint_command))
        application.add_handler(CommandHandler("undo", self.undo_cmd))
        application.add_handler(CommandHandler("doctor", self.doctor_cmd))
        application.add_handler(CommandHandler("review", self.review_cmd))
        application.add_handler(CommandHandler("doc", self.doc_cmd))
        for name in self.agent_names:
            application.add_handler(CommandHandler(name, self.agent_command))
        application.add_handler(CommandHandler([c.name for c in quick.COMMANDS], self.quick_command))
        application.add_handler(CallbackQueryHandler(self.button_pressed))
        application.add_handler(MessageHandler(filters.PHOTO, self.photo_message))
        application.add_handler(MessageHandler(filters.VOICE | filters.AUDIO, self.voice_message))
        application.add_handler(MessageHandler(filters.VIDEO | filters.VIDEO_NOTE | filters.ANIMATION, self.video_message))
        application.add_handler(MessageHandler(filters.Document.ALL, self.document_message))
        application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, self.text_message))


def main() -> None:
    """Console entry point: `hub-telegram`."""
    load_dotenv()
    token = os.getenv("HUB_TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        raise SystemExit("Thiếu HUB_TELEGRAM_BOT_TOKEN trong file .env.")
    allowed_user_id = _allowed_user_id()
    # One bot per data dir: a second one polling the same token gets 409 Conflict from Telegram.
    from .service import hold_bot_lock
    _instance_lock = hold_bot_lock()  # noqa: F841 (held until the process exits)

    try:
        from telegram import Update
        from telegram.ext import Application
    except ImportError as exc:
        raise SystemExit(
            'Chưa cài Telegram dependency. Chạy: pip install -e ".[telegram]"'
        ) from exc

    logging.basicConfig(
        level=os.getenv("HUB_TELEGRAM_LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    from .service import quiet_logs
    quiet_logs(token)

    # Match CLI startup: register built-in tools and optional MCP tools once.
    tool_registry = register_builtin_tools()
    if has_mcp_servers():
        try:
            asyncio.run(load_mcp_tools(tool_registry))
        except Exception:
            LOGGER.exception("MCP startup warning; bot will continue without MCP tools")

    store = MemoryStore()
    sessions = TelegramSessionStore(store.directory)
    hub = TelegramHub(build_hub(), store, sessions)
    handlers = BotHandlers(hub, store, allowed_user_id)
    application = (Application.builder().token(token).post_init(handlers.start_scheduler)
                   .concurrent_updates(hint_first_processor()).build())
    handlers.register(application)

    LOGGER.info("Starting private Agent Hub Telegram bot; allowed user_id=%s", allowed_user_id)
    from telegram.error import InvalidToken

    from .service import BAD_TOKEN
    try:
        application.run_polling(allowed_updates=Update.ALL_TYPES)
    except InvalidToken:
        LOGGER.error("Telegram từ chối HUB_TELEGRAM_BOT_TOKEN (sai hoặc đã bị thu hồi). Lấy token mới ở @BotFather, "
                     "sửa trong .env (Cài đặt > Telegram) rồi chạy lại.")
        raise SystemExit(BAD_TOKEN) from None


if __name__ == "__main__":
    main()

