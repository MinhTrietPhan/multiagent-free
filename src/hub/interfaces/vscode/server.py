"""`hub-serve`: JSON lines on stdin/stdout for the VS Code extension.

Request:  {"id": 1, "method": "send", "params": {"chat": "<id>", "text": ..., "root": ..., "file": ..., "selection": {...}}}
          methods: send (+ attachments: [paths]) · answer {chat, text} · pending · history · reset · commands · ping
                   · memory {id, accept} (a "memory_offer" event: save it or drop it)
                   · stop: end the running turn at its next safe point (hub.cancel)
                   · schedules.inbox {chat}: results of /schedule jobs not shown yet
          Due /schedule jobs also run here (on the request worker, between requests) while VS Code is open.
Events:   {"id": 1, "type": "progress" | "question" | "reply" | "error" | "result", ...} then {"id": 1, "type": "done"}
First line from the server: {"type": "ready", ...}.

stdout is the protocol channel and nothing else: at start fd 1 is moved to a private handle and the
process-wide stdout (Python prints and C-level writes) is pointed at stderr. Requests run one at a time.
"""
from __future__ import annotations

import json
import os
import queue
import sys
import threading
from pathlib import Path

from .session import HubSession

PROTOCOL_VERSION = 1
SCHEDULE_TICK = 30          # seconds between looks at due /schedule jobs
TICK = object()             # worker queue marker: run due schedules


def claim_stdio():
    """Private handles on the real stdin/stdout; the process-wide ones are replaced.

    * stdout (fd 1) -> stderr: a print() anywhere in the hub cannot corrupt the protocol.
    * stdin (fd 0) -> NUL: child processes (git, pytest...) never inherit the protocol pipe. On Windows a
      child that touches a pipe handle while this process is blocked reading it can hang forever
      (seen with `git rev-parse` under VS Code).
    """
    channel = os.fdopen(os.dup(1), "w", encoding="utf-8", newline="\n")
    requests = os.fdopen(os.dup(0), "r", encoding="utf-8")
    devnull = os.open(os.devnull, os.O_RDONLY)
    os.dup2(devnull, 0)
    os.close(devnull)
    os.dup2(2, 1)
    if os.name == "nt":                      # subprocess uses the Win32 std handles, not the CRT fds
        import ctypes
        import msvcrt
        kernel32 = ctypes.windll.kernel32
        kernel32.SetStdHandle(-10, msvcrt.get_osfhandle(0))
        kernel32.SetStdHandle(-11, msvcrt.get_osfhandle(1))
    sys.stdout = sys.stderr
    sys.stdin = open(os.devnull, encoding="utf-8")
    return requests, channel


class Server:
    def __init__(self, out, session: HubSession | None = None):
        self.out, self.session = out, session or HubSession()
        self._out_lock = threading.Lock()
        self._jobs: queue.Queue = queue.Queue()
        self._tick_queued = threading.Event()

    def write(self, event: dict) -> None:
        line = json.dumps(event, ensure_ascii=False)
        with self._out_lock:
            self.out.write(line + "\n")
            self.out.flush()

    def handle(self, request: dict) -> None:
        rid, method, params = request.get("id"), request.get("method"), request.get("params") or {}

        def emit(event: dict) -> None:
            self.write({"id": rid, **event})

        try:
            chat = str(params.get("chat") or "")
            if method == "send":
                self.session.send(chat, params.get("text", ""), emit, root=params.get("root"),
                                  file=params.get("file"), selection=params.get("selection"),
                                  attachments=params.get("attachments"))
            elif method == "answer":
                self.session.answer(chat, params.get("text", ""), emit)
            elif method == "pending":
                emit({"type": "result", "question": self.session.pending(chat)})
            elif method == "history":
                emit({"type": "result", "history": self.session.history(chat)})
            elif method == "reset":
                self.session.reset(chat)
                emit({"type": "result"})
            elif method == "commands":
                from .commands import command_list
                emit({"type": "result", "commands": command_list()})
            elif str(method).startswith("settings."):
                from ...settings_api import handle as settings_handle
                emit({"type": "result", **settings_handle(method, params)})
            elif method == "hint":
                from ...agents.code.hints import add_hint
                emit({"type": "result", "text": add_hint(str(params.get("text") or ""))})
            elif method == "stop":
                from ...cancel import active, stop_reply
                emit({"type": "result", "stopping": active(), "text": stop_reply()})
            elif method == "schedules.inbox":
                emit({"type": "result", "items": self.session.schedule_inbox(chat)})
            elif method == "memory":
                emit({"type": "result", "text": self.session.decide_memory(str(params.get("id") or ""),
                                                                           bool(params.get("accept")))})
            elif method == "ping":
                emit({"type": "result", "version": PROTOCOL_VERSION})
            else:
                emit({"type": "error", "message": f"Không có lệnh {method!r}."})
        except Exception as exc:          # a bad request must never kill the server
            emit({"type": "error", "message": f"{type(exc).__name__}: {exc}"})
        emit({"type": "done"})

    def _worker(self) -> None:
        while True:
            request = self._jobs.get()
            if request is None:
                return
            if request is TICK:
                self._tick_queued.clear()
                self.run_schedules()
                continue
            self.handle(request)

    def run_schedules(self, now=None) -> int:
        """Run due /schedule jobs: result to the VS Code inbox and to Telegram (Bot API over HTTP)."""
        from ...schedules import ScheduleStore, run_due
        try:
            return run_due(lambda command, item: self.session.run_scheduled(command, item), now=now,
                           store=ScheduleStore(self.session.store.directory / "schedules.json"))
        except Exception as exc:          # the scheduler must never take the backend down
            print(f"schedule tick failed: {type(exc).__name__}: {exc}", file=sys.stderr)
            return 0

    def _ticker(self, stop: threading.Event) -> None:
        while not stop.wait(SCHEDULE_TICK):
            if not self._tick_queued.is_set():        # one tick waiting at most, behind the user's requests
                self._tick_queued.set()
                self._jobs.put(TICK)

    def _background(self, stop: threading.Event) -> None:
        """Reminders, timers, watched pages…: on a thread of their own, never behind a busy agent."""
        from ... import background
        while not stop.wait(background.TICK):
            try:
                background.deliver(background.collect())
            except Exception as exc:
                print(f"background tick failed: {type(exc).__name__}: {exc}", file=sys.stderr)

    def serve(self, lines) -> None:
        worker = threading.Thread(target=self._worker, daemon=True)
        worker.start()
        stop = threading.Event()
        if os.getenv("HUB_VSCODE_SCHEDULES", "1").strip().lower() not in {"0", "false", "no", "off"}:
            threading.Thread(target=self._ticker, args=(stop,), daemon=True).start()
            threading.Thread(target=self._background, args=(stop,), daemon=True).start()
        side: list[threading.Thread] = []
        self.write({"type": "ready", "version": PROTOCOL_VERSION})
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                request = json.loads(line)
                if not isinstance(request, dict):
                    raise ValueError("request phải là object")
            except ValueError as exc:
                self.write({"type": "error", "message": f"JSON không hợp lệ: {exc}"})
                continue
            method = str(request.get("method") or "")
            if method.startswith("settings.") or method in {"hint", "stop", "memory", "schedules.inbox"}:
                # The settings page must answer while an agent is busy on the worker thread.
                thread = threading.Thread(target=self.handle, args=(request,), daemon=True)
                thread.start()
                side.append(thread)
            else:
                self._jobs.put(request)
        stop.set()
        self._jobs.put(None)
        worker.join()
        for thread in side:
            thread.join(timeout=60)


def open_folders(raw: str) -> None:
    """Folders open in VS Code: remembered as workspaces (CLI and Telegram may use them later).

    A folder too broad to remember (a drive root, the home folder) is still allowed for this VS Code session only,
    as before: the user opened it in the editor."""
    from ...workspace import remember_folders, too_broad
    folders = [item.strip().strip('"') for item in (raw or "").split(";") if item.strip()]
    if not folders:
        return
    try:
        remember_folders(folders)
    except OSError:
        pass
    broad = [f for f in folders if Path(f).is_dir() and too_broad(Path(f))]
    if broad:
        current = os.getenv("HUB_WORKSPACE_ROOTS", "").strip() or str(Path.cwd())
        os.environ["HUB_WORKSPACE_ROOTS"] = ";".join([current, *broad])


def main() -> None:
    from dotenv import load_dotenv
    load_dotenv()
    os.environ.setdefault("NO_COLOR", "1")
    os.environ.setdefault("HUB_SPINNER", "false")
    open_folders(os.getenv("HUB_VSCODE_FOLDERS", ""))
    requests, out = claim_stdio()
    Server(out).serve(requests)


if __name__ == "__main__":
    main()
