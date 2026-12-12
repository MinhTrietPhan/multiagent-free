"""`browse` for the Code Agent: open the web app it is working on, like a developer checks the page (0 requests).

* `http://localhost:3000/...` (any local dev host): the app the user already runs.
* A project HTML file (`index.html`, `public/app.html`): Python serves the project folder itself on 127.0.0.1 for the
  few seconds the check takes. Private files (.env, keys, .hubignore) and dotfiles answer 404.

The page is opened with the /browse agent's headless Chromium (browse/page.py): console errors, uncaught exceptions,
failed requests, a few clicks by visible text, the start of the text and a screenshot. Public sites are refused
here: looking things up on the web is the `research` tool's job.
"""
from __future__ import annotations

import contextlib
import functools
import re
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

from .security import check_read, is_private_path, normalize_rel

TEXT_CAP = 1500
_LOCAL_URL = re.compile(r"^(?:https?://)?(?:localhost|127\.0\.0\.1|\[::1\]|[\w.-]+\.(?:localhost|test))(?::\d+)?(?:/|$)",
                        re.IGNORECASE)


class _Handler(SimpleHTTPRequestHandler):
    root: Path = Path()

    def log_message(self, *args) -> None:        # quiet: the hub prints its own progress
        pass

    def send_head(self):
        rel = unquote(urlparse(self.path).path).lstrip("/") or "index.html"
        parts = [p for p in rel.split("/") if p]
        if any(p.startswith(".") for p in parts) or is_private_path(rel, self.root):
            self.send_error(404)
            return None
        return super().send_head()


@contextlib.contextmanager
def static_server(root: Path):
    """Serve the project folder on 127.0.0.1 (random port) while the block runs."""
    handler = type("Handler", (_Handler,), {"root": Path(root)})
    server = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(handler, directory=str(root)))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()


def clicks_of(pattern: str) -> list[str]:
    return [c.strip() for c in re.split(r"[;|]", pattern or "") if c.strip()][:5]


def tool_browse(root: Path, target: str, pattern: str, settings) -> str:
    from ..browse.page import BrowseError, is_local, normalize, open_page, render

    if not settings.auto_run_tests:
        raise ValueError("auto_run_tests=false: người dùng tắt chạy chương trình")
    target = (target or "").strip()
    clicks = clicks_of(pattern)
    try:
        if _LOCAL_URL.match(target):
            url = normalize(target)
            if not is_local(url):
                raise ValueError("browse chỉ mở web app chạy ở máy (localhost)")
            report = open_page(url, clicks)
        elif re.match(r"^https?://", target, re.IGNORECASE):
            raise ValueError("browse chỉ mở web app chạy ở máy (localhost) hoặc file HTML của dự án; tra web dùng research")
        else:
            rel = normalize_rel(target or "index.html")
            if not rel.endswith((".html", ".htm")):
                raise ValueError("browse cần URL localhost hoặc một file .html của dự án")
            if not check_read(root, rel).is_file():
                raise ValueError(f"không thấy {rel}")
            with static_server(Path(root)) as port:
                report = open_page(f"http://127.0.0.1:{port}/{rel}", clicks)
    except BrowseError as exc:
        return f"LỖI: {exc}"
    text = render(report)
    return text if len(text) <= TEXT_CAP * 3 else text[: TEXT_CAP * 3] + "…"
