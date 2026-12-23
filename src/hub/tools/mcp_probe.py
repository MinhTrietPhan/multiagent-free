"""Test an MCP server connection without extra packages: initialize, then list its tools.

stdio: start the command, speak newline-delimited JSON-RPC on its stdin/stdout, then stop it (whole process
tree). HTTP (streamable): POST JSON-RPC, accept a JSON or an SSE answer, keep the ``Mcp-Session-Id``.
Never raises: returns ``{"ok": bool, "tools": [...], "server": "...", "error": "...", "seconds": float}``.
"""
from __future__ import annotations

import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time

from .mcp_http import BadAnswer, Refused, error_text, post, result, tidy_tools

PROTOCOL = "2025-03-26"
TIMEOUT = 30


def _init_request() -> dict:
    return {"jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": PROTOCOL, "capabilities": {},
                       "clientInfo": {"name": "agent-hub", "version": "0.2"}}}


# Names of secrets, and everything of the hub's own: a program of someone else gets none of them
_SECRET = re.compile(r"KEY|TOKEN|SECRET|PASSW|PWD$|CREDENTIAL|CALENDAR_ICS|^HUB_", re.IGNORECASE)
_NEEDED = {"PATH", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "ALL_PROXY"}


def child_env(entry: dict) -> dict[str, str]:
    """The environment of a server on this computer: what every program gets, without the hub's keys and settings, plus what
    the user wrote down for this server."""
    from ..settings_api import _read_env_file, env_path
    ours = {name.upper() for name in _read_env_file(env_path())} - _NEEDED
    return {**{k: v for k, v in os.environ.items() if not _SECRET.search(k) and k.upper() not in ours}, **(entry.get("env") or {})}


def _summary(init: dict, listed: dict, started: float) -> dict:
    info = result(init).get("serverInfo")
    info = info if isinstance(info, dict) else {}
    full = tidy_tools(result(listed).get("tools"))
    return {"ok": True, "tools": [{"name": t["name"], "description": t["description"][:200]} for t in full], "full_tools": full,
            "server": f"{info.get('name', '')} {info.get('version', '')}".strip(),
            "error": "", "seconds": round(time.monotonic() - started, 1)}


def _fail(message: str, started: float) -> dict:
    return {"ok": False, "tools": [], "server": "", "error": message, "seconds": round(time.monotonic() - started, 1)}


def _kill(proc: subprocess.Popen) -> None:
    try:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
        proc.kill()
    except (OSError, subprocess.SubprocessError):
        pass


def probe_stdio(entry: dict, timeout: int = TIMEOUT) -> dict:
    started = time.monotonic()
    command = shutil.which(entry["command"]) or entry["command"]
    flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
    errfile = tempfile.TemporaryFile()
    try:
        proc = subprocess.Popen([command, *(entry.get("args") or [])], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=errfile, env=child_env(entry), **flags)
    except OSError as exc:
        errfile.close()
        return _fail(f"Không chạy được `{entry['command']}`: {exc}", started)
    lines: queue.Queue = queue.Queue()

    def reader() -> None:
        for raw in proc.stdout:
            lines.put(raw)
        lines.put(None)
    threading.Thread(target=reader, daemon=True).start()

    def send(message: dict) -> None:
        proc.stdin.write((json.dumps(message) + "\n").encode("utf-8"))
        proc.stdin.flush()

    def wait_for(rid: int) -> dict:
        deadline = started + timeout
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError(f"server không trả lời sau {timeout}s")
            try:
                raw = lines.get(timeout=left)
            except queue.Empty:
                continue
            if raw is None:
                raise ConnectionError("server đã thoát")
            try:
                message = json.loads(raw)
            except ValueError:
                continue                     # a log line printed on stdout
            if isinstance(message, dict) and message.get("id") == rid:
                if "error" in message:
                    raise ConnectionError(error_text(message))
                return message

    try:
        send(_init_request())
        init = wait_for(1)
        send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        send({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        return _summary(init, wait_for(2), started)
    except (TimeoutError, ConnectionError, OSError, ValueError) as exc:
        errfile.seek(0)
        stderr = errfile.read().decode("utf-8", errors="replace").strip()[-600:]
        return _fail(f"{exc}" + (f"\n{stderr}" if stderr else ""), started)
    finally:
        _kill(proc)
        errfile.close()


def probe_http(entry: dict, timeout: int = TIMEOUT) -> dict:
    started = time.monotonic()
    from .mcp_oauth import headers as login_headers
    headers = login_headers(entry)
    try:
        init, session = post(entry["url"], _init_request(), headers, timeout)
        if "error" in init:
            raise ConnectionError(error_text(init))
        if session:
            headers["Mcp-Session-Id"] = session
        post(entry["url"], {"jsonrpc": "2.0", "method": "notifications/initialized"}, headers, timeout)
        listed, _ = post(entry["url"], {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}, headers, timeout)
        if "error" in listed:
            raise ConnectionError(error_text(listed))
        return _summary(init, listed, started)
    except Refused as exc:
        return _fail(f"{exc}" + (" (cần đăng nhập hoặc token)" if exc.code in (401, 403) else ""), started)
    except (BadAnswer, ConnectionError) as exc:
        return _fail(str(exc), started)
    except (OSError, ValueError) as exc:
        return _fail(f"{type(exc).__name__}: {exc}", started)


def probe(entry: dict, timeout: int = TIMEOUT) -> dict:
    return probe_http(entry, timeout) if entry.get("url") else probe_stdio(entry, timeout)
