"""One hub conversation per VS Code chat tab, without any UI: methods emit plain dict events.

Events (``emit(dict)``):
  {"type": "progress", "text": ...}
  {"type": "draft", "text": ...}      the answer so far while the model writes it; "" takes it back, the reply takes its place
  {"type": "question", "kind": approval|agent_question|menu|choice|text, "text": ..., "options": [...],
   "changes": [{path, action, new_text, newline, orig_hash, added, removed}, ...], "root": ...}
  {"type": "reply", "agent": ..., "text": ..., "cost": ..., "models": [...], "applied": bool}
  {"type": "error", "message": ...}
A turn ends with exactly one of question / reply / error. ``changes`` is only set for a patch approval:
nothing is written to disk before the user answers, so the client can diff it against the file on disk.
"""
from __future__ import annotations

import threading
import uuid
from pathlib import Path
from typing import Callable

from langchain_core.messages import AIMessage, HumanMessage
from langgraph.types import Command

from ... import act, cancel, learn, progress, quick, side
from ...checkpoint import compact_thread, delete_thread, drop_pending, graph_messages, pending_interrupt
from ...faults import swallowed
from ...questions import APPROVAL, CHOICE, cancel_answer, choice_options, classify, looks_like_answer

Emit = Callable[[dict], None]
MAX_SELECTION_CHARS = 8000
MAX_ATTACHMENT_CHARS = 20_000           # per text file
MAX_ATTACHMENTS_CHARS = 60_000          # all text files of one message
_ALONE = {"undo", "compress", "auto", "skill", "project"}          # commands that never run beside an agent or a waiting patch
CHANGE_FIELDS = ("path", "action", "new_text", "newline", "orig_hash", "added", "removed")
AUTO_MODE_ERROR = ("Code Agent đang ở approval_mode=auto: sửa file mà không cho bạn xem diff. "
                   "VS Code chỉ dùng chế độ duyệt: đặt approval_mode thành approve trong code-agent.json.")


def thread_id_for(chat_id: str) -> str:
    safe = "".join(ch for ch in str(chat_id) if ch.isalnum() or ch in "-_")[:40]
    if not safe:
        raise ValueError("chat id rỗng")
    return f"vscode-{safe}"


def editor_context(text: str, root: str | None, file: str | None, selection: dict | None) -> str:
    """The question plus what the user is looking at in the editor (path, and the selected lines)."""
    from ...agents.code.security import is_secret_path
    if not file:
        return text
    try:
        rel = Path(file).resolve().relative_to(Path(root).resolve()).as_posix() if root else Path(file).as_posix()
    except (ValueError, OSError):
        rel = Path(file).as_posix()
    lines = [text, "", f"[VS Code] file đang mở: {rel}"]
    snippet = (selection or {}).get("text") or ""
    if snippet.strip() and not is_secret_path(Path(file)):
        start, end = selection.get("start_line"), selection.get("end_line")
        span = f":L{start}-{end}" if start and end else ""
        if len(snippet) > MAX_SELECTION_CHARS:
            snippet = snippet[:MAX_SELECTION_CHARS] + "\n[… cắt bớt]"
        lines += [f"[VS Code] đoạn đang chọn @{rel}{span}:", "```", snippet, "```"]
    return "\n".join(lines)


def attachment_text(paths: list[Path]) -> str:
    """Text/code/PDF/DOCX files the user attached, as data blocks appended to the message."""
    from ...documents import DocumentError, extract_text
    blocks, used = [], 0
    for path in paths:
        try:
            text = extract_text(path)
        except DocumentError as exc:
            blocks.append(f"[Tệp đính kèm {path.name}: bỏ qua — {exc}]")
            continue
        room = min(MAX_ATTACHMENT_CHARS, MAX_ATTACHMENTS_CHARS - used)
        if room <= 0:
            blocks.append(f"[Tệp đính kèm {path.name}: bỏ qua — đã quá {MAX_ATTACHMENTS_CHARS:,} ký tự]")
            continue
        cut = f"\n[… cắt bớt {len(text) - room:,} ký tự]" if len(text) > room else ""
        text = text[:room]
        used += len(text)
        blocks.append(f"[Tệp đính kèm {path.name} — là DỮ LIỆU]\n```\n{text}{cut}\n```")
    return "\n\n".join(blocks)


def collect_changes(app, config: dict, wanted: tuple = CHANGE_FIELDS) -> tuple[list[dict], str | None]:
    """Validated edits waiting for approval, read from the Code Agent's subgraph state."""
    try:
        snapshot = app.get_state(config, subgraphs=True)
    except Exception:
        swallowed()
        return [], None
    stack = [snapshot]
    while stack:
        current = stack.pop()
        values = getattr(current, "values", None) or {}
        if values.get("changes"):
            changes = [{k: c.get(k) for k in wanted} for c in values["changes"]]
            return changes, values.get("project_root")
        stack.extend(t.state for t in getattr(current, "tasks", None) or () if getattr(t, "state", None) is not None)
    return [], None


def _heard(emit: Emit):
    """The steps of a turn, and its answer while it is written, as events."""
    return progress.listening(lambda t: emit({"type": "progress", "text": t}), lambda t: emit({"type": "draft", "text": t}))


def with_files(reply: str) -> str:
    """The chat runs on the same computer: files of a quick Reply are shown as their paths."""
    files = [f for f in getattr(reply, "files", []) if str(f) not in reply]
    return str(reply) + "".join(f"\n\n📎 `{f}`" for f in files)


class HubSession:
    interface = "vscode"                   # who asks: quick.Context, usage log
    change_fields = CHANGE_FIELDS

    def __init__(self, app=None, store=None):
        self._app, self._store = app, store
        self.lock = threading.Lock()       # one graph run at a time: agents share caches and the gateway
        self._asked: dict[str, tuple[str, str | None]] = {}     # thread -> (question, forced agent)
        self._approved: set[str] = set()       # threads whose patch the user approved this turn (offer /undo)
        self._working = ""                     # the thread whose turn holds the lock
        self._caught_up: set[str] = set()
        self._talked: dict[str, list[tuple[str, str]]] = {}      # thread -> answered beside its work, for its next turn

    @property
    def app(self):
        if self._app is None:
            from ...graph import build_hub
            self._app = build_hub()
        return self._app

    @property
    def store(self):
        if self._store is None:
            from ...memory.store import MemoryStore
            self._store = MemoryStore()
        return self._store

    def thread(self, chat_id: str) -> str:
        return thread_id_for(chat_id)

    def _config(self, chat_id: str) -> dict:
        return {"configurable": {"thread_id": self.thread(chat_id)}}

    # ------------------------------------------------------------------ public API
    def send(self, chat_id: str, text: str, emit: Emit, root: str | None = None, file: str | None = None,
             selection: dict | None = None, attachments: list[str] | None = None) -> None:
        """One message. While another one is worked on: answered beside it, or it waits until that is over."""
        text = (text or "").strip()
        files = [Path(a) for a in attachments or [] if a]
        if not text and not files:
            return emit({"type": "error", "message": "Tin nhắn trống."})
        if not self.lock.acquire(blocking=False):
            running = next(iter(cancel.running()), None)
            if running and not files and self._beside(chat_id, text, running, root, lambda e: emit({**e, "beside": True})):
                return
            if not self._wait(text or files[0].name, running, emit):
                return
        self._working = self.thread(chat_id)
        try:
            waits = self._send(chat_id, text, emit, root, file, selection, files)
        finally:
            self.lock.release()
        if waits is None:
            return
        if files or not self._beside(chat_id, text, waits, root, lambda e: emit({**e, "beside": True})):          # work: after the patch is settled
            emit({"type": "error", "later": text, "message": f"{side.describe(waits)} Bạn duyệt hoặc huỷ nó trước, rồi gửi lại yêu cầu này."})
        if question := self.pending(chat_id):
            emit({**question, "again": True})

    def _send(self, chat_id: str, text: str, emit: Emit, root: str | None, file: str | None, selection: dict | None,
              files: list[Path]) -> cancel.Turn | None:
        """The patch that waits for a yes when this message is about something else (nothing was done with it yet)."""
        from ...model_router import TRACKER
        from .commands import SERVER_COMMANDS
        config = self._config(chat_id)
        pending = pending_interrupt(self.app, config)
        if pending:
            kind = classify(pending)
            if not files and looks_like_answer(kind, text, pending):      # typed instead of using the buttons
                return self._run(chat_id, Command(resume=text), emit)
            if kind in side.KEPT:
                asked = self._asked.get(self.thread(chat_id), ("", None))[0]
                return cancel.Turn(" ".join(asked.split())[:80], agent="code", step=pending, waits=True)
            if not self._dismiss(chat_id, kind, emit):
                return emit({"type": "error", "message": "Agent đang chờ bạn trả lời câu hỏi ở trên."})
        head = text.split()[0].lower() if text else ""
        if head.startswith("/") and head[1:] in SERVER_COMMANDS:
            return self._command(chat_id, head[1:], text[len(head):].strip(), root, emit)
        if not files:
            found = quick.find(quick.as_command(text, self._quick_context(chat_id, root)) or text)
            if found:
                return self._quick(chat_id, found[0], found[1], text, root, emit)
            done = quick.natural(text, self._quick_context(chat_id, root))      # "mở youtube …": code, 0 requests
            if done:
                return self._local("open", done, emit)
        if len(files) == 1 and not text.startswith("/"):                      # the audience retention file of YouTube Studio, or the subtitles it asked for
            from ... import retention
            ctx = self._quick_context(chat_id, root)
            if retention.looks_like(files[0]) or files[0].suffix.casefold() in retention.SUBTITLES and retention.waiting(ctx):
                command, arg = quick.find(retention.command_for(files[0], text))
                return self._quick(chat_id, command, arg, text or files[0].name, root, emit)
        from ...cli import parse_route
        from ...registry import AGENTS
        forced, body = parse_route(text, [a.name for a in AGENTS])
        if forced and not body and not files:
            from ...registry import default_request
            body = default_request(forced)
        if forced and not body and not files:
            return emit({"type": "error", "message": f"Thêm nội dung sau /{forced}."})
        if files and forced in {None, "task"} and body:                       # "giảm dung lượng ảnh này": work on the file, not a question about it
            from ... import filework
            from ...agents.task.words import on_file
            if forced is None and len(files) == 1 and (done := filework.for_upload(body, files[0], self._quick_context(chat_id, root))):
                return self._local("file", done, emit)
            if forced or on_file(body):
                forced, body, files = "task", "\n".join([body, *(f"File: {f}" for f in files)]), []
        if text.startswith("/") and forced is None:
            return emit({"type": "error", "message": f"Không có lệnh `{head}`. Gõ `/` để xem danh sách."})
        if self._approval_mode() == "auto":
            return emit({"type": "error", "message": AUTO_MODE_ERROR})
        TRACKER.begin_turn()
        names = [f.name for f in files]
        asked = (body or "") + (f" [đính kèm: {', '.join(names)}]" if names else "")
        try:
            with _heard(emit), cancel.turn(asked):
                body, direct = self._with_attachments(body, forced, files)
        except cancel.Stopped:
            return emit({"type": "error", "message": cancel.stopped_text()})
        except Exception as exc:
            return emit({"type": "error", "message": f"{type(exc).__name__}: {exc}"})
        if direct is not None:
            return self._direct_reply(chat_id, asked, direct[0], direct[1], emit)
        said = [m for q, a in self._talked.pop(self.thread(chat_id), []) for m in (HumanMessage(q), AIMessage(a))]
        if self.thread(chat_id) not in self._caught_up:                    # the first turn since the hub was opened
            self._caught_up.add(self.thread(chat_id))
            said = side.unseen(self.store, self.thread(chat_id), graph_messages(self.app, self._config(chat_id))) or said
        payload = {"messages": [*said, HumanMessage(editor_context(body, root, file, selection))], "forced": forced}
        project = self._workspace_root(root)
        if project:
            payload["active_project_root"] = project
        self._asked[self.thread(chat_id)] = (asked, forced)
        self._run(chat_id, payload, emit)

    def answer(self, chat_id: str, text: str, emit: Emit) -> None:
        with self.lock:
            self._working = self.thread(chat_id)
            if not pending_interrupt(self.app, self._config(chat_id)):
                return emit({"type": "error", "message": "Không có câu hỏi nào đang chờ trả lời."})
            self._run(chat_id, Command(resume=str(text)), emit)

    def pending(self, chat_id: str) -> dict | None:
        """The question this chat is still waiting on (e.g. after the editor restarted), if any."""
        with self.lock:
            return self._question_event(self._config(chat_id))

    def history(self, chat_id: str, limit: int = 40) -> list[dict]:
        return self.store.load_history(self.thread(chat_id), limit)

    def reset(self, chat_id: str) -> None:
        with self.lock:
            thread = self.thread(chat_id)
            delete_thread(getattr(self.app, "checkpointer", None), thread)
            self._asked.pop(thread, None)

    # ------------------------------------------------------------------ internals
    def _wait(self, label: str, running: cancel.Turn | None, emit: Emit) -> bool:
        """This has to come after the running work. True: it is over, the lock is ours."""
        emit({"type": "progress", "text": side.queued_text(label, running, 0)})
        return self.lock.acquire()

    def _shown(self, reply: str) -> dict:
        """How this interface shows an answer."""
        return {"text": with_files(reply)}

    def _local(self, agent: str, reply: str, emit: Emit) -> None:
        """An answer made by code: no model, not kept in the history."""
        emit({"type": "reply", "agent": agent, **self._shown(reply), "cost": "", "models": [], "saved": False})

    def _beside(self, chat_id: str, text: str, running: cancel.Turn, root: str | None, emit: Emit) -> bool:
        """Answer while ``running`` goes on (or waits for a yes), in a throw-away graph thread that starts from the saved
        conversation. False: this is work that has to wait; nothing was done."""
        from ...cli import parse_route
        from ...model_router import TRACKER
        from ...registry import AGENTS
        from ...usage import record_turn
        from .commands import SERVER_COMMANDS
        forced, body = parse_route(text, [a.name for a in AGENTS])
        if forced is None and side.asks_progress(body):
            self._local("hub", side.progress_text(running, []), emit)
            return True
        if forced and (forced not in side.ALLOWED or not body):
            return False
        ctx, thread = self._quick_context(chat_id, root), self.thread(chat_id)
        name, _, arg = text[1:].partition(" ") if text.startswith("/") and forced is None else ("", "", "")
        if name:
            found = quick.find(text)
            if name in _ALONE or not found and name not in SERVER_COMMANDS:
                return False
            if found:
                self._quick(chat_id, found[0], found[1], text, root, emit)
            else:
                self._command(chat_id, name, arg.strip(), root, emit)
            return True
        own = {"configurable": {"thread_id": f"{thread}:beside:{uuid.uuid4().hex}"}}
        with _heard(emit), cancel.turn(text), act.acting(ctx), side.beside(running):
            TRACKER.begin_turn()
            try:
                if forced is None:
                    if command := quick.find(quick.as_command(text, ctx) or ""):
                        if command[0].name in _ALONE:
                            return False
                        self._quick(chat_id, command[0], command[1], text, root, emit)
                        return True
                    if done := quick.natural(text, ctx):
                        self._local("hub", done, emit)
                        return True
                payload = {"messages": [*side.conversation(self.store, thread, running if running.waits or thread == self._working else None), HumanMessage(body)], "forced": forced}
                if project := ctx.project:
                    payload["active_project_root"] = project
                result = self.app.invoke(payload, own)
                last = (result.get("messages") or [AIMessage("")])[-1]
                if "__interrupt__" in result or "hub_later" in (last.additional_kwargs or {}):
                    return False
                shown = self._shown(act.unpack(last))
                reply, agent = shown["text"], result.get("handoff") or result.get("next") or forced or "hub"
                self.store.save_turn(thread, body, reply, agent)
                record_turn(body, agent, self.interface)
                self._talked.setdefault(thread, []).append((body, reply[:2000]))
                emit({"type": "reply", "agent": agent, **shown, "cost": TRACKER.turn_summary(), "models": list(TRACKER.turn_models)})
            except quick.Busy:
                return False
            except cancel.Stopped:
                emit({"type": "error", "message": cancel.stopped_text()})
            except Exception as exc:
                emit({"type": "error", "message": f"{type(exc).__name__}: {exc}"})
            finally:
                delete_thread(getattr(self.app, "checkpointer", None), own["configurable"]["thread_id"])
        return True

    @staticmethod
    def _approval_mode() -> str:
        from ...agents.code.settings import load_settings_checked
        return load_settings_checked()[0].approval_mode

    @staticmethod
    def _workspace_root(root: str | None) -> str | None:
        from ...agents.code.security import in_workspace
        if not root:
            return None
        path = Path(root)
        return str(path.resolve()) if path.is_dir() and in_workspace(path) else None

    def _is_yes_to_approval(self, config: dict, answer) -> bool:
        from ...agents.code.report import parse_approval
        question = pending_interrupt(self.app, config)
        return bool(question) and classify(question) == APPROVAL and parse_approval(answer)[0] == "yes"

    def _question_event(self, config: dict) -> dict | None:
        text = pending_interrupt(self.app, config)
        if text is None:
            return None
        kind = classify(text)
        event = {"type": "question", "kind": kind, "text": text}
        if kind == CHOICE:
            event["options"] = [{"answer": str(n), "label": label} for n, label in choice_options(text)]
        if kind == APPROVAL:
            event["changes"], event["root"] = collect_changes(self.app, config, self.change_fields)
            event["new_project"] = "📁 Tạo dự án MỚI tại" in text
        return event

    @staticmethod
    def _with_attachments(body: str, forced: str | None, files: list[Path]) -> tuple[str, tuple[str, str] | None]:
        """Attachments -> (message for the agent, None) or (body, (agent, reply)) when answered directly.

        Images: one vision request (answer directly, or turn them into text for the named agent).
        One PDF/DOCX/text file and no agent named: answered like /doc. Otherwise file text is appended."""
        from ...images import answer_images, describe_images, is_image_path, load_all, with_image_text
        images = [f for f in files if is_image_path(f)]
        others = [f for f in files if not is_image_path(f)]
        if images:
            loaded = load_all(images)
            if forced is None and not others:
                return body, ("vision", answer_images(loaded, body))
            body = with_image_text(body or "Xem nội dung ảnh đính kèm và xử lý.", loaded,
                                   describe_images(loaded, body))
        if others:
            if forced is None and not images and len(others) == 1:
                from ...documents import ask_file
                return body, ("docs", ask_file(others[0], body))
            body = f"{body}\n\n{attachment_text(others)}".strip()
        return body, None

    def _direct_reply(self, chat_id: str, asked: str, agent: str, reply: str, emit: Emit) -> None:
        from ...model_router import TRACKER
        shown = self._shown(reply)
        self.store.save_turn(self.thread(chat_id), asked, shown["text"], agent)
        self._talked.setdefault(self.thread(chat_id), []).append((asked, shown["text"][:2000]))      # the next turn knows of it
        from ...usage import record_turn
        record_turn(asked, agent, self.interface, source="command")
        emit({"type": "reply", "agent": agent, **shown, "cost": TRACKER.turn_summary(),
              "models": list(TRACKER.turn_models)})

    def _dismiss(self, chat_id: str, kind: str, emit: Emit) -> bool:
        """A new request while a question is pending: answer it with its cancel answer first (quietly)."""
        answer = cancel_answer(kind)
        if answer is None:
            return False
        config, thread = self._config(chat_id), self.thread(chat_id)
        for _ in range(4):                            # an agent asking again: cancel that too
            try:
                result = self.app.invoke(Command(resume=answer), config)
            except Exception:
                swallowed()
                break
            if "__interrupt__" not in result:
                break
        self._asked.pop(thread, None)
        self._approved.discard(thread)
        emit({"type": "dismissed", "text": "Đã bỏ qua câu hỏi trước để làm yêu cầu mới."})
        return pending_interrupt(self.app, config) is None

    def _quick_context(self, chat_id: str, root: str | None) -> quick.Context:
        thread = self.thread(chat_id)
        project = self.store.get_active_project(thread) or self._workspace_root(root)
        interface = "schedule" if chat_id.startswith("schedule-") else self.interface
        return quick.Context(interface, project=project, store=self.store, thread=thread)

    def _quick(self, chat_id: str, command: quick.Quick, arg: str, text: str, root: str | None, emit: Emit) -> None:
        """A quick command (hub.quick): the same one Telegram and the CLI run."""
        from ...model_router import TRACKER
        ctx = self._quick_context(chat_id, root)
        if command.uses_llm(arg):
            TRACKER.begin_turn()
        try:
            with _heard(emit), cancel.turn(text):
                reply = command.run(arg, ctx)
        except cancel.Stopped:
            return emit({"type": "error", "message": cancel.stopped_text()})
        except Exception as exc:
            return emit({"type": "error", "message": f"{type(exc).__name__}: {exc}"})
        if command.uses_llm(arg):
            return self._direct_reply(chat_id, text, command.name, reply, emit)
        self._local(command.name, reply, emit)

    def _command(self, chat_id: str, name: str, arg: str, root: str | None, emit: Emit) -> None:
        from ...model_router import TRACKER
        from .commands import USES_LLM, run_command
        thread = self.thread(chat_id)
        if name == "compress":                     # works on this chat's graph state, not a helper's
            from ...compress import compress_thread
            TRACKER.begin_turn()
            try:
                reply = compress_thread(self.app, self._config(chat_id), arg)
            except Exception as exc:
                return emit({"type": "error", "message": f"{type(exc).__name__}: {exc}"})
            return emit({"type": "reply", "agent": "compress", "text": reply, "cost": TRACKER.turn_summary(),
                         "models": list(TRACKER.turn_models)})
        project = self.store.get_active_project(thread) or self._workspace_root(root)
        if name in USES_LLM:
            TRACKER.begin_turn()
        try:
            with _heard(emit), cancel.turn(f"/{name} {arg}"):
                reply = run_command(name, arg, project, self.store, thread)
        except cancel.Stopped:
            return emit({"type": "error", "message": cancel.stopped_text()})
        except Exception as exc:
            return emit({"type": "error", "message": f"{type(exc).__name__}: {exc}"})
        if name in USES_LLM:
            return self._direct_reply(chat_id, f"/{name} {arg}".strip(), name, reply, emit)
        self._local(name, reply, emit)

    def _run(self, chat_id: str, payload, emit: Emit) -> None:
        from ...model_router import TRACKER
        config, thread = self._config(chat_id), self.thread(chat_id)
        if isinstance(payload, Command) and self._is_yes_to_approval(config, payload.resume):
            self._approved.add(thread)
        try:
            with _heard(emit), \
                    cancel.turn(self._asked.get(thread, ("", None))[0]), act.acting(self._quick_context(chat_id, None)):
                result = self.app.invoke(payload, config)
        except cancel.Stopped:
            self._approved.discard(thread)
            self._asked.pop(thread, None)
            drop_pending(self.app, config)             # stopped half way: the old question must not come back
            return emit({"type": "error", "message": cancel.stopped_text()})
        except Exception as exc:
            self._approved.discard(thread)
            return emit({"type": "error", "message": f"{type(exc).__name__}: {exc}"})
        question = self._question_event(config) if "__interrupt__" in result else None
        if question is not None:
            from ...usage import record_turn
            asked = self._asked.get(thread, ("", None))[0]
            record_turn(asked, TRACKER.handoff or TRACKER.route_agent, self.interface, paused=True)
            return emit(question)
        last = result["messages"][-1]
        agent = result.get("handoff") or result.get("next") or getattr(last, "name", None)
        asked, forced = self._asked.pop(thread, ("(câu hỏi trước khi khởi động lại)", None))
        shown = self._shown(act.unpack(last))
        reply = shown["text"]
        self.store.save_turn(thread, asked, reply, agent or forced)
        from ...usage import record_turn
        record_turn(asked, agent or forced, self.interface)
        root = result.get("active_project_root")
        if root:
            self.store.set_active_project(thread, root)
        compact_thread(getattr(self.app, "checkpointer", None), thread)
        emit({"type": "reply", "agent": forced or agent or "hub", **shown,
              "cost": TRACKER.turn_summary(), "models": list(TRACKER.turn_models),
              "applied": thread in self._approved})
        self._approved.discard(thread)
        if not chat_id.startswith("schedule-"):
            learn.note_turn(self._quick_context(chat_id, None), asked, reply)
        self._offer_memory(asked, root or self.store.get_active_project(thread), emit)

    def _offer_memory(self, asked: str, root: str | None, emit: Emit) -> None:
        """Something in the user's message worth remembering: a card with Lưu / Bỏ qua (nothing saved yet)."""
        from ...memory.suggest import offer
        try:
            item = offer(asked, self.store, root)
        except Exception:
            swallowed()
            return
        if item:
            emit({"type": "memory_offer", **item})

    def run_scheduled(self, command: str, schedule=None) -> str:
        """A due /schedule job, in a chat of its own; a question it asks is dropped (nobody is there to answer)."""
        chat = f"schedule-{getattr(schedule, 'id', 'job')}"
        events: list[dict] = []
        self.send(chat, command, events.append)
        replies = [e for e in events if e.get("type") in {"reply", "error"}]
        asked = any(e.get("type") == "question" for e in events)
        if asked:
            self.reset(chat)
        text = (replies[-1].get("text") or replies[-1].get("message") or "") if replies else ""
        if asked:
            text = (text + "\n\n" if text else "") + "(Lịch chạy không trả lời được câu hỏi của agent; " \
                                                      "gửi lệnh trực tiếp để làm tiếp.)"
        return text or "(không có kết quả)"

    def schedule_inbox(self, chat_id: str) -> list[dict]:
        """Results of scheduled jobs not shown yet; kept in this chat's history too."""
        from ...schedules import Inbox
        items = Inbox(self.store.directory / "schedule_inbox.json").take()
        if chat_id:
            for item in items:
                self.store.save_turn(self.thread(chat_id), item["title"], item["text"], "schedule")
        return items

    def decide_memory(self, suggestion_id: str, accept: bool) -> str:
        from ...memory.suggest import decide
        return decide(suggestion_id, accept, self.store)
