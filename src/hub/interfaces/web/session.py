"""The conversations of the chat window: the hub session VS Code uses too (approvals, stop, answers beside running work),
plus projects, a list of conversations, buttons and files.

A chat id is its thread id ("web-…"). Conversations are kept in the store under the owner "web", so /project, /new and
/sessions work as on Telegram; when such a command moves to another conversation, the page gets a "goto" event."""
from __future__ import annotations

import re
import threading
from pathlib import Path

from ... import cancel, projects, quick, side
from ...attachments import attachments_in, safe_upload_name
from ...checkpoint import delete_thread
from ..telegram.buttons import buttons_for
from ..vscode import session as base

OWNER = "web"
MAX_DIFF_LINES = 1500                      # of one file; the page says how many are left out
MAX_FOLDERS = 200
KEEP_UPLOADS = 60
PICTURES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg"}


def diff_lines(diff: str) -> dict:
    """A unified diff without its two file lines."""
    lines = [line for line in (diff or "").splitlines() if not line.startswith(("--- ", "+++ "))]
    return {"diff": lines[:MAX_DIFF_LINES], "more": max(0, len(lines) - MAX_DIFF_LINES)}


class WebSession(base.HubSession):
    interface = OWNER
    change_fields = ("path", "action", "diff", "added", "removed")

    def __init__(self, app=None, store=None):
        super().__init__(app, store)
        self._moves: dict[str, str] = {}             # thread -> the conversation a command moved to
        self.files: set[str] = set()                 # the only files the page may load: those an answer showed
        self._building = threading.Lock()

    @property
    def app(self):
        with self._building:                         # built in the background when the window opens
            return super().app

    def thread(self, chat_id: str) -> str:
        if chat_id.startswith("schedule-"):
            return base.thread_id_for(chat_id)
        if not re.fullmatch(r"web-[\w-]{4,60}", chat_id):
            raise ValueError("Mã cuộc trò chuyện không hợp lệ.")
        return chat_id

    # ------------------------------------------------------------------ messages
    def send(self, chat_id: str, text: str, emit: base.Emit, root: str | None = None, attachments=None, **more) -> None:
        thread = self.thread(chat_id)
        mine = self.uploads().resolve()
        attachments = [a for a in attachments or [] if Path(a).resolve().parent == mine]          # only what the page uploaded
        said = (text or "").strip()

        def out(event: dict) -> None:
            moved = self._moves.pop(thread, None) if event.get("type") == "reply" else None
            if moved:
                emit({"type": "goto", "to": moved, "project": self._project(moved)})
                event = {**event, "chat": moved}
            elif event.get("saved") is False and said:
                self.store.save_turn(thread, said, event["text"], event["agent"])
            emit(event)
        project = projects.project_of(self.store, thread) or self._workspace_root(root) or ""
        if not chat_id.startswith("schedule-"):
            self.store.keep_session(thread, OWNER, project)
            self.store.name_session(thread, said or "Hỏi về file")
        super().send(chat_id, text, out, root=project or None, attachments=attachments, **more)

    def answer(self, chat_id: str, text: str, emit: base.Emit) -> None:
        if self.lock.locked():
            running = next(iter(cancel.running()), None)
            emit({"type": "progress", "text": side.queued_text("câu trả lời của bạn", running, 0)})
        thread = self.thread(chat_id)
        if thread not in self._asked:                        # asked before the program was closed
            self._asked[thread] = (self.store.session_title(thread) or "(yêu cầu trước đó)", None)
        super().answer(chat_id, text, emit)

    def _wait(self, label, running, emit) -> bool:
        """The page keeps the line itself (it can show it, drop a message, or make it a hint)."""
        emit({"type": "queued", "text": side.describe(running) if running else "Đang có việc khác chạy.",
              "code": bool(running and running.agent == "code")})
        return False

    def _shown(self, reply: str) -> dict:
        files = [Path(f) for f in getattr(reply, "files", [])] + attachments_in(str(reply))
        text, buttons = str(reply), list(getattr(reply, "buttons", []))
        undo = re.search(r"/undo yes (\d[\w-]+)", text)
        if undo and not buttons:                             # the preview of /undo: agree with a click
            buttons = [[("Hoàn tác lần sửa này", f"/undo yes {undo.group(1)}")]]
            text = re.sub(r"\n?Gõ /undo yes \S+ để hoàn tác\.", "", text)
        return {"text": text, "buttons": buttons, "files": self.show(files)}

    def show(self, files: list[Path]) -> list[dict]:
        out = []
        for path in dict.fromkeys(files):
            if path.is_file():
                self.files.add(str(path))
                kind = "image" if path.suffix.lower() in PICTURES else "audio" if path.suffix.lower() in {".wav", ".mp3", ".ogg"} else "file"
                out.append({"path": str(path), "name": path.name, "kind": kind})
        return out

    def _question_event(self, config: dict) -> dict | None:
        event = super()._question_event(config)
        if event:
            event["answers"] = [(label.lstrip("✅❌▶✖✓⏹🖥 "), answer) for row in buttons_for(event["text"]) for label, answer in row
                                if not answer.startswith("diff")]
        if event and event.get("changes"):
            event["changes"] = [{**c, **diff_lines(c.get("diff"))} for c in event["changes"]]
        return event

    def _quick_context(self, chat_id: str, root: str | None) -> quick.Context:
        ctx = super()._quick_context(chat_id, root)
        if ctx.interface == OWNER:
            thread = ctx.thread
            desk = projects.Desk(OWNER, self.store, lambda: self._moves.get(thread, thread),
                                 lambda to: self._moves.__setitem__(thread, to), OWNER)
            ctx.extra.update(desk=desk, bound=projects.project_of(self.store, thread))
        return ctx

    # ------------------------------------------------------------------ the page
    def _project(self, thread: str) -> dict | None:
        root = projects.project_of(self.store, thread)
        return {"root": root, "label": projects.label(root)} if root else None

    def open_chat(self, chat_id: str) -> dict:
        """Everything the page needs to show a conversation, also while an agent works in it."""
        thread = self.thread(chat_id)
        items = [{**m, "files": self.show(attachments_in(m["content"])) if m["role"] != "user" else []}
                 for m in self.store.load_history(thread, 200)]
        here = self.lock.locked() and self._working == thread
        turn = next(iter(cancel.running()), None) if here else None
        return {"chat": chat_id, "history": items, "project": self._project(thread), "asked": self._asked.get(thread, (self.store.session_title(thread) if not items else "", None))[0],
                "running": {"label": turn.label, "seconds": int(turn.seconds), "step": turn.step} if turn else None,
                "question": None if here else self._question_event(self._config(chat_id))}

    def chats(self) -> dict:
        rows = self.store.all_sessions(OWNER)
        labels = {r["project"]: projects.label(r["project"]) for r in rows if r["project"]}
        return {"chats": [{"id": r["thread_id"], "title": r["title"], "project": r["project"], "label": labels.get(r["project"], ""),
                           "last": r["last"]} for r in rows if re.fullmatch(r"web-[\w-]{4,60}", r["thread_id"])],
                "projects": [{"root": p, "label": projects.label(p)} for p in self.store.recent_projects(OWNER) if Path(p).is_dir()]}

    def delete_chat(self, chat_id: str) -> None:
        thread = self.thread(chat_id)
        if self.lock.locked() and self._working == thread:
            raise ValueError("Agent đang làm việc trong cuộc trò chuyện này. Dừng nó trước rồi hãy xoá.")
        delete_thread(getattr(self.app, "checkpointer", None), thread)
        self.store.forget_session(thread)
        self._asked.pop(thread, None)
        self._talked.pop(thread, None)

    def folders(self, path: str = "") -> dict:
        """The project list ("" = known projects and drives), or what is inside a folder."""
        if not path:
            return {"path": "", "up": None, "projects": [{"root": str(p), "label": projects.label(p)} for p in projects.known(self.store, OWNER)],
                    "folders": [{"path": str(p), "name": p.name or str(p), "project": False} for p in projects.starts()]}
        folder = Path(path).expanduser().resolve()
        if not folder.is_dir():
            raise ValueError(f"Không thấy thư mục {path}")
        inside = [{"path": str(p), "name": p.name, "project": projects.is_project(p)} for p in projects.subfolders(folder)]
        inside.sort(key=lambda f: not f["project"])
        return {"path": str(folder), "up": str(folder.parent) if folder.parent != folder else "", "projects": [], "folders": inside[:MAX_FOLDERS],
                "choose": not projects.too_broad(folder)}

    def choose(self, path: str) -> dict:
        """The user picked this folder: that is the permission to work in it, as with /project."""
        root, new = projects.choose(Path(path))
        return {"root": str(root), "label": projects.label(root), "note": projects.ALLOWED_NOW if new else ""}

    def uploads(self) -> Path:
        return self.store.directory / "uploads" / OWNER

    def save_upload(self, name: str, data: bytes) -> dict:
        folder = self.uploads()
        folder.mkdir(parents=True, exist_ok=True)
        target, number = folder / safe_upload_name(name), 1
        while target.exists():
            target, number = folder / f"{Path(safe_upload_name(name)).stem}-{number}{Path(name).suffix}", number + 1
        target.write_bytes(data)
        for old in sorted((p for p in folder.iterdir() if p.is_file()), key=lambda p: p.stat().st_mtime)[:-KEEP_UPLOADS]:
            old.unlink(missing_ok=True)
        return {"path": str(target), "name": target.name}
