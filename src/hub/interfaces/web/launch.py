"""``python -m hub.interfaces.web``: open the chat window (what Agent Hub.bat and ``hub web`` do).

The server runs hidden, writes to ``<data dir>/logs/web.log`` and ends by itself once the window is closed. Its address is in
``<data dir>/web.json`` while it runs. When an agent still works for a window that was closed, that server is used again;
otherwise a new one starts, with the code as it is now.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

PORT = 47615                 # the same one each time, so the page keeps its settings (theme, drafts)
WAIT = 60.0
SAME = "HUB_WEB_SAME"            # "<port> <token>": a server that starts itself again keeps its open window


def _paths() -> tuple[Path, Path]:
    from ...memory.store import data_dir
    (data_dir() / "logs").mkdir(exist_ok=True)
    return data_dir() / "web.json", data_dir() / "logs" / "web.log"


def _running() -> dict | None:
    try:
        found = json.loads(_paths()[0].read_text(encoding="utf-8"))
        return found if isinstance(found, dict) and found.get("port") and found.get("token") else None
    except (OSError, ValueError):
        return None


def _ask_to_leave(server: dict) -> bool | None:
    """True: it ends now. False: it is in use. None: nobody there."""
    request = urllib.request.Request(f"http://127.0.0.1:{int(server['port'])}/api/leave", b"{}",
                                     {"X-Agent-Hub-Token": str(server["token"]), "Content-Type": "application/json"})
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=5) as reply:
            return bool(json.load(reply).get("leaving"))
    except (OSError, ValueError, urllib.error.URLError):
        return None


def _address(server: dict) -> str:
    return f"http://127.0.0.1:{int(server['port'])}/?k={server['token']}"


def browser() -> str:
    """Edge, else Chrome: both can show a page as a window without an address bar. "" when there is none."""
    from ...player import browser_path
    if os.name == "nt":
        for root in map(os.getenv, ("PROGRAMFILES(X86)", "PROGRAMFILES")):
            if root and (path := Path(root) / r"Microsoft\Edge\Application\msedge.exe").is_file():
                return str(path)
    return browser_path()


def open_window(url: str, popen=subprocess.Popen) -> None:
    from ...memory.store import data_dir
    path = browser()
    if not path:
        webbrowser.open(url)
        return
    popen([path, f"--app={url}", f"--user-data-dir={data_dir() / 'web-window'}", "--no-first-run", "--no-default-browser-check",
           "--disable-extensions", "--disable-sync", "--disable-features=Translate,msEdgeTranslate", "--window-size=1240,860"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _start_server(popen=subprocess.Popen, same: str = "") -> subprocess.Popen:
    from ..telegram.service import _pythonw, hub_dir
    log = _paths()[1]
    if log.is_file() and log.stat().st_size > 2_000_000:
        os.replace(log, log.with_suffix(".log.1"))
    flags = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) | subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" \
        else {"start_new_session": True}
    python = sys.executable if os.name == "nt" else _pythonw()          # python.exe: programs the agents start share its hidden console
    env = dict(os.environ)
    if same:                                                           # the file as it is now, not as this process read it
        from ...settings_api import _read_env_file
        env = {k: v for k, v in env.items() if k not in _read_env_file(hub_dir() / ".env")} | {SAME: same}
    with log.open("ab") as out:
        return popen([python, "-m", "hub.interfaces.web", "serve"], cwd=str(hub_dir()), stdin=subprocess.DEVNULL, stdout=out, stderr=out,
                     env={**env, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}, **flags)


def _log_end() -> str:
    try:
        return "\n".join(_paths()[1].read_text(encoding="utf-8", errors="replace").splitlines()[-12:])
    except OSError:
        return ""


def launch(show=open_window, start=_start_server) -> int:
    old = _running()
    if old and _ask_to_leave(old) is False:
        show(_address(old))
        return 0
    print("Đang mở Agent Hub…", flush=True)
    child = start()
    end = time.monotonic() + WAIT
    while time.monotonic() < end:
        now = _running()
        if now and now != old:
            show(_address(now))
            return 0
        if child.poll() is not None:
            break
        time.sleep(0.1)
    print(f"Agent Hub không khởi động được. Nhật ký: {_paths()[1]}\n\n{_log_end()}", file=sys.stderr)
    return 1


def serve(port: int = PORT, hub=None, write: bool = True, wait_for_port: float = 8.0) -> int:
    from .server import Hub, LocalServer
    before, _, token = os.environ.pop(SAME, "").partition(" ")   # not for the programs the agents start
    port = int(before or port)
    hub, end = hub or Hub(), time.monotonic() + (30 if token else wait_for_port)
    while True:
        try:
            server = LocalServer(hub, port, token)
            break
        except OSError:                              # the server before this one is still closing, or another program has the port
            if time.monotonic() > end:
                port = 0
            time.sleep(0.2)
    place = _paths()[0]
    if write:
        fresh = place.with_suffix(".new")
        fresh.write_text(json.dumps({"port": server.port, "token": server.token, "pid": os.getpid()}), encoding="utf-8")
        if os.name != "nt":
            fresh.chmod(0o600)
        os.replace(fresh, place)
    stop = threading.Event()
    threading.Thread(target=hub.warm_up, daemon=True).start()
    threading.Thread(target=hub.background, args=(stop,), daemon=True).start()
    threading.Thread(target=server.end_when_closed, daemon=True).start()
    try:
        server.serve_forever(poll_interval=0.2)
    finally:
        stop.set()
        server.server_close()
        if write and (_running() or {}).get("pid") == os.getpid():
            place.unlink(missing_ok=True)
    return 0


def main(args: list[str] | None = None) -> int:
    from ..telegram.service import _load_env, hub_dir
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    _load_env(hub_dir())
    if (args if args is not None else sys.argv[1:])[:1] == ["serve"]:
        os.environ.setdefault("NO_COLOR", "1")
        os.environ["HUB_SPINNER"] = "false"
        return serve()
    return launch()
