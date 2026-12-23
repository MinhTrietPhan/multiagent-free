"""Test an MCP server connection without extra packages: initialize, then list its tools.

stdio: start the command, speak newline-delimited JSON-RPC on its stdin/stdout, then stop it (whole process
tree). HTTP (streamable): POST JSON-RPC, accept a JSON or an SSE answer, keep the ``Mcp-Session-Id``.
Never raises: returns ``{"ok": bool, "tools": [...], "server": "...", "error": "...", "seconds": float}``.
"""
from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

PROTOCOL = "2025-03-26"
AGENT = "agent-hub/0.3"          # some services refuse the name urllib gives itself
TIMEOUT = 30


def _init_request() -> dict:
    return {"jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": PROTOCOL, "capabilities": {},
                       "clientInfo": {"name": "agent-hub", "version": "0.2"}}}


def _summary(init: dict, listed: dict, started: float) -> dict:
    info = (init.get("result") or {}).get("serverInfo") or {}
    raw = [t for t in (listed.get("result") or {}).get("tools") or [] if t.get("name")]
    tools = [{"name": t["name"], "description": " ".join(str(t.get("description") or "").split())[:200]} for t in raw]
    full = [{"name": t["name"], "description": " ".join(str(t.get("description") or "").split())[:300],
             "schema": t.get("inputSchema") or {}} for t in raw]
    return {"ok": True, "tools": tools, "full_tools": full,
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
    env = {**os.environ, **(entry.get("env") or {})}
    flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
    errfile = tempfile.TemporaryFile()
    try:
        proc = subprocess.Popen([command, *(entry.get("args") or [])], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=errfile, env=env, **flags)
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
                    raise ConnectionError(str(message["error"].get("message") or message["error"]))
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


def _post(url: str, message: dict, headers: dict, session: str | None, timeout: int) -> tuple[dict | None, str | None]:
    body = json.dumps(message).encode("utf-8")
    request = urllib.request.Request(url, data=body, method="POST", headers={
        "Content-Type": "application/json", "Accept": "application/json, text/event-stream", "User-Agent": AGENT,
        **({"Mcp-Session-Id": session} if session else {}), **headers})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        session = response.headers.get("Mcp-Session-Id") or session
        text = response.read().decode("utf-8", errors="replace")
    if "id" not in message:
        return None, session
    if "text/event-stream" in (response.headers.get("Content-Type") or ""):
        for line in text.splitlines():
            if line.startswith("data:"):
                data = json.loads(line[5:].strip() or "{}")
                if data.get("id") == message["id"]:
                    return data, session
        raise ConnectionError("không thấy câu trả lời trong luồng SSE")
    return json.loads(text), session


def probe_http(entry: dict, timeout: int = TIMEOUT) -> dict:
    started = time.monotonic()
    from .mcp_oauth import headers as login_headers
    headers = login_headers(entry)
    try:
        init, session = _post(entry["url"], _init_request(), headers, None, timeout)
        if "error" in init:
            raise ConnectionError(str(init["error"].get("message")))
        _post(entry["url"], {"jsonrpc": "2.0", "method": "notifications/initialized"}, headers, session, timeout)
        listed, _ = _post(entry["url"], {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
                          headers, session, timeout)
        return _summary(init, listed, started)
    except urllib.error.HTTPError as exc:
        return _fail(f"HTTP {exc.code}: {exc.reason}" + (" (cần đăng nhập hoặc token)" if exc.code in (401, 403) else ""), started)
    except (urllib.error.URLError, OSError, ValueError, ConnectionError) as exc:
        return _fail(f"{type(exc).__name__}: {exc}", started)


def probe(entry: dict, timeout: int = TIMEOUT) -> dict:
    return probe_http(entry, timeout) if entry.get("url") else probe_stdio(entry, timeout)
