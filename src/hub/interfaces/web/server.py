"""The local server behind the chat window.

* Listens on 127.0.0.1 only. Every request needs the cookie that opening ``/?k=<token>`` sets (the token is new at each
  start), the right Host (no DNS rebinding), and for POST the header ``X-Agent-Hub`` (another site cannot send it).
* ``POST /api/<method>`` with a JSON object. ``send`` and ``answer`` return at once; what happens comes as events.
* ``GET /events``: server-sent events, each with the chat it belongs to: those of ``vscode.session``, plus "queued", "goto", "done".
* ``GET /file?path=``: a file an answer showed, nothing else.
* It ends by itself when the window is closed and nothing runs, so opening it again runs the code as it is then.
"""
from __future__ import annotations

import hmac
import json
import mimetypes
import os
import queue
import secrets
import socket
import sys
import threading
import time
import webbrowser
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

from ... import cancel
from ...faults import swallowed
from ..vscode.server import SCHEDULE_TICK, Server
from .session import WebSession

STATIC = Path(__file__).parent / "static"
PAGES = {"/": "index.html", **{f"/{n}": n for n in ("app.css", "settings.css", "app.js", "settings.js", "text.js", "markdown-it.min.js", "icon.svg")}}
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data: blob:; media-src 'self'; connect-src 'self'; "
       "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
MAX_JSON = 2_000_000
GONE = 6.0                  # seconds without a window (a reload is shorter) before the server ends
FIRST = 90.0                # seconds the first window may take to open


class Listeners:
    """The open windows: a queue of events for each."""

    def __init__(self):
        self._lock = threading.Lock()
        self._queues: dict[str, queue.Queue] = {}
        self.last_seen, self.ever = time.monotonic(), False

    def add(self, name: str) -> queue.Queue:
        box: queue.Queue = queue.Queue()
        with self._lock:
            self._queues[name], self.ever = box, True
        return box

    def drop(self, name: str, box: queue.Queue | None = None) -> None:
        with self._lock:
            if name in self._queues and box in (None, self._queues[name]):
                del self._queues[name]
                self.last_seen = time.monotonic()

    def tell(self, event: dict) -> None:
        with self._lock:
            for box in self._queues.values():
                box.put(event)

    def __len__(self) -> int:
        return len(self._queues)

    def gone_for(self) -> float:
        return 0.0 if self._queues else time.monotonic() - self.last_seen


class Hub(Server):
    """The request handler of the VS Code backend with other outputs: events go to every open window."""

    def __init__(self, session: WebSession | None = None):
        super().__init__(None, session or WebSession())
        self.listeners = Listeners()

    def write(self, event: dict) -> None:
        self.listeners.tell(event)

    def start(self, method: str, params: dict) -> None:
        """send / answer: on a thread of its own, its events carry the chat."""
        chat = str(params.get("chat") or "")
        self.session.thread(chat)                                  # a wrong id fails here, not in the thread

        def emit(event: dict) -> None:
            self.write({"chat": chat, "id": params.get("id"), **event})

        def work() -> None:
            try:
                if method == "send":
                    self.session.send(chat, str(params.get("text") or ""), emit, root=params.get("root"), attachments=params.get("attachments"))
                else:
                    self.session.answer(chat, str(params.get("text") or ""), emit)
            except Exception as exc:
                emit({"type": "error", "message": f"{type(exc).__name__}: {exc}"})
            emit({"type": "done"})
        threading.Thread(target=work, name=f"web-{method}", daemon=True).start()

    def call(self, method: str, params: dict) -> dict:
        """The other methods: the answer is the reply of the POST."""
        chat, session = str(params.get("chat") or ""), self.session
        if method == "chats":
            return session.chats()
        if method == "open":
            return session.open_chat(chat)
        if method == "delete":
            session.delete_chat(chat)
            return {}
        if method == "folders":
            return session.folders(str(params.get("path") or ""))
        if method == "choose":
            return session.choose(str(params.get("path") or ""))
        if method == "commands":
            from ..vscode.commands import command_list
            return {"commands": [c for c in command_list() if c["name"] != "settings"] + [{"name": "settings", "description": "Mở phần cài đặt", "hidden": True}]}
        if method == "hint":
            from ...agents.code.hints import add_hint
            return {"text": add_hint(str(params.get("text") or ""))}
        if method == "stop":
            return {"stopping": cancel.active(), "text": cancel.stop_reply()}
        if method == "visit":                                       # a link in an answer: the user's own browser, not this window
            url = str(params.get("url") or "")
            if urlsplit(url).scheme not in {"http", "https"}:
                raise ValueError("Chỉ mở được link http(s).")
            webbrowser.open(url)
            return {}
        if method.startswith("settings."):
            from . import settings
            return settings.handle(method, params)
        if method == "memory":
            return {"text": session.decide_memory(str(params.get("id") or ""), bool(params.get("accept")))}
        raise ValueError(f"Không có lệnh {method!r}.")

    def warm_up(self) -> None:
        """Load the agents while the user looks at the window."""
        try:
            _ = self.session.app
            self.write({"type": "ready"})
        except Exception as exc:
            self.write({"type": "broken", "message": f"{type(exc).__name__}: {exc}"})

    def background(self, stop: threading.Event) -> None:
        """Due /schedule jobs and reminders, as the VS Code backend does; results are shown in the window."""
        threading.Thread(target=self._background, args=(stop,), daemon=True).start()
        while not stop.wait(SCHEDULE_TICK if self.listeners.ever else 1):
            self.run_schedules()
            if len(self.listeners):
                for item in self.session.schedule_inbox(""):
                    self.write({"type": "notice", "title": item["title"], "text": item["text"]})

    def idle(self) -> bool:
        return not cancel.running() and not self.session.lock.locked()


class LocalServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = os.name != "nt"              # on Windows it would let two programs share the port

    def __init__(self, hub: Hub, port: int = 0, token: str = ""):
        self.hub, self.token, self.closing = hub, token or secrets.token_urlsafe(32), threading.Event()
        super().__init__(("127.0.0.1", port), Handler)

    @staticmethod
    def start_again(same: str) -> None:
        from .launch import _start_server
        _start_server(same=same)

    @property
    def port(self) -> int:
        return self.server_address[1]

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/?k={self.token}"

    def handle_error(self, request, client_address) -> None:
        if not isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):       # a window that was closed is no error
            super().handle_error(request, client_address)

    def end_when_closed(self, gone: float = GONE, first: float = FIRST) -> None:
        """Returns when no window is left and nothing runs (or when asked to leave)."""
        while not self.closing.wait(0.5):
            windows = self.hub.listeners
            if self.hub.idle() and windows.gone_for() > (gone if windows.ever else first):
                break
        self.closing.set()
        self.shutdown()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: LocalServer
    timeout = 60

    def log_message(self, *_args) -> None:             # the address holds the token
        pass

    # ------------------------------------------------------------------ who may ask
    def _host_ok(self) -> bool:
        return self.headers.get("Host", "") in {f"127.0.0.1:{self.server.port}", f"localhost:{self.server.port}"}

    def _is(self, token: str) -> bool:
        return hmac.compare_digest(token.encode(), self.server.token.encode())

    def _known(self) -> bool:
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
        except Exception:
            swallowed()
            return False
        name = f"hub{self.server.port}"
        return name in cookie and self._is(cookie[name].value)

    # ------------------------------------------------------------------ answers
    def _send(self, code: int, body: bytes = b"", kind: str = "text/plain; charset=utf-8", **headers: str) -> None:
        self.send_response(code)
        for name, value in {"Content-Type": kind, "Content-Length": str(len(body)), "Cache-Control": "no-store", "Content-Security-Policy": CSP,
                            "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
                            **{k.replace("_", "-"): v for k, v in headers.items()}}.items():
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, data: dict, code: int = 200) -> None:
        self._send(code, json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def do_GET(self) -> None:
        url = urlsplit(self.path)
        asked = parse_qs(url.query)
        if not self._host_ok():
            return self._send(403, b"Forbidden")
        if url.path == "/" and "k" in asked:
            if not self._is(asked["k"][0]):
                return self._send(403, "Địa chỉ này đã cũ. Mở lại bằng Agent Hub.bat.".encode())
            return self._send(302, Location="/", Set_Cookie=f"hub{self.server.port}={self.server.token}; Path=/; HttpOnly; SameSite=Strict")
        if not self._known():
            return self._send(403, "Mở trang này bằng Agent Hub.bat.".encode())
        if url.path in PAGES:
            path = STATIC / PAGES[url.path]
            kind = {".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml"}.get(path.suffix, "text/html")
            return self._send(200, path.read_bytes(), f"{kind}; charset=utf-8")
        if url.path == "/events":
            return self._events((asked.get("window") or ["window"])[0][:40])
        if url.path == "/file":
            return self._file((asked.get("path") or [""])[0])
        self._send(404, b"Not found")

    def _refuse(self, text: str, code: int, unread: int) -> None:
        """Takes in (and forgets) what was sent first: Windows drops the answer of a connection closed with unread data."""
        self.close_connection = True
        self.connection.settimeout(2)
        try:
            unread = min(unread, 1 << 29)
            while unread > 0 and (part := self.rfile.read(min(unread, 1 << 20))):
                unread -= len(part)
        except OSError:                                      # it announced more than it sent
            swallowed()
        self._json({"error": text}, code)

    def do_POST(self) -> None:
        url = urlsplit(self.path)
        size = max(0, int(self.headers.get("Content-Length") or 0))
        by_token = self._is(self.headers.get("X-Agent-Hub-Token", ""))          # the launcher of a new window
        origin = self.headers.get("Origin")
        if not self._host_ok() or not (by_token or self._known()) or origin not in (None, f"http://{self.headers.get('Host')}"):
            return self._refuse("Không được phép.", 403, min(size, 1 << 16))
        if url.path == "/bye":                                               # sendBeacon of a window that closes: no own headers
            self.rfile.read(min(size, 100))
            self.server.hub.listeners.drop((parse_qs(url.query).get("window") or [""])[0])
            return self._json({})
        if not by_token and "X-Agent-Hub" not in self.headers:
            return self._refuse("Không được phép.", 403, min(size, 1 << 16))
        try:
            if url.path == "/upload":
                return self._upload(size, (parse_qs(url.query).get("name") or ["file"])[0])
            if size > MAX_JSON:
                return self._refuse("Tin nhắn quá dài.", 413, size)
            params = json.loads(self.rfile.read(size) or b"{}")
            method = url.path.removeprefix("/api/")
            if method == "leave":                                            # a new start wants its place (and its code)
                free = self.server.hub.idle() and not len(self.server.hub.listeners)
                self._json({"leaving": free})
                if free:
                    self.server.closing.set()
                return None
            if method == "restart":                                          # new code and settings, the same window
                if not self.server.hub.idle():
                    return self._json({"error": "Agent đang làm việc. Đợi xong (hoặc bấm Dừng) rồi khởi động lại."}, 400)
                self.server.start_again(f"{self.server.port} {self.server.token}")
                self._json({})
                self.server.closing.set()
                return None
            if method in {"send", "answer"}:
                self.server.hub.start(method, params)
                return self._json({"ok": True})
            return self._json(self.server.hub.call(method, params))
        except Exception as exc:
            swallowed()
            return self._json({"error": str(exc) or type(exc).__name__}, 400)

    def _upload(self, size: int, name: str) -> None:
        from ...documents import max_upload_bytes
        from ...video import MOST_UPLOAD, is_video_path
        most = MOST_UPLOAD if is_video_path(name) else max_upload_bytes()
        if size > most:
            return self._refuse(f"{name} quá lớn (tối đa {most // 1024 // 1024} MB).", 413, size)
        return self._json(self.server.hub.session.save_upload(name, self.rfile.read(size)))

    def _file(self, path: str) -> None:
        if path not in self.server.hub.session.files or not Path(path).is_file():
            return self._send(404, b"Not found")
        kind = mimetypes.guess_type(path)[0] or "application/octet-stream"
        shown = kind.startswith(("image/", "audio/"))
        self._send(200, Path(path).read_bytes(), kind if shown else "application/octet-stream",
                   Content_Disposition=f"{'inline' if shown else 'attachment'}; filename*=UTF-8''{quote(Path(path).name)}")

    def _events(self, window: str) -> None:
        self.send_response(200)
        for name, value in (("Content-Type", "text/event-stream; charset=utf-8"), ("Cache-Control", "no-store"), ("Connection", "close")):
            self.send_header(name, value)
        self.end_headers()
        self.close_connection = True
        listeners = self.server.hub.listeners
        box = listeners.add(window)
        try:
            self.wfile.write(b"retry: 800\n\n")
            while not self.server.closing.is_set():
                try:
                    data = "data: " + json.dumps(box.get(timeout=2), ensure_ascii=False)
                except queue.Empty:
                    data = ":"                                                # finds out whether the window is still there
                self.wfile.write((data + "\n\n").encode("utf-8"))
                self.wfile.flush()
        except (OSError, socket.timeout):
            pass
        finally:
            listeners.drop(window, box)
