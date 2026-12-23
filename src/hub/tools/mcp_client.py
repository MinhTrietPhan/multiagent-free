"""Dependency-free MCP client used by the agents: keeps one session per server alive and calls tools.

* stdio servers are started once per hub process (first call) and stopped at exit or when they are changed,
  switched off or deleted (``stop_unused``); HTTP servers keep their ``Mcp-Session-Id`` until the server ends it.
* The tool list of each server is cached in ``<HUB_DATA_DIR>/mcp-tools.json`` (keyed by a hash of the
  server's config), so building a prompt never has to start a server. "Kiểm tra kết nối" on the settings
  page and the first use of a server refresh it.
* Tool results are plain text (MCP ``content`` blocks joined), cut to ``MAX_RESULT_CHARS``.
"""
from __future__ import annotations

import atexit
import hashlib
import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time

from ..faults import swallowed
from .mcp_http import BadAnswer, Refused, error_text, post, result, tidy_tools
from .mcp_probe import PROTOCOL, _kill, child_env

CALL_TIMEOUT = 60
START_TIMEOUT = 30
TRY_AGAIN = 300              # seconds a server that failed is left alone while prompts are built
MAX_RESULT_CHARS = 6000


def config_hash(entry: dict) -> str:
    keep = {k: entry.get(k) for k in ("command", "args", "env", "url", "headers")}
    if entry.get("auth"):
        keep["auth"] = entry["auth"]
    return hashlib.sha256(json.dumps(keep, sort_keys=True).encode("utf-8")).hexdigest()[:16]


class McpError(RuntimeError):
    pass


class _Ended(McpError):
    """The server forgot this session, so it did nothing with the message."""


class _Session:
    def __init__(self, name: str, entry: dict):
        self.name, self.entry, self.hash = name, entry, config_hash(entry)
        self.lock = threading.Lock()
        self.proc: subprocess.Popen | None = None
        self.lines: queue.Queue = queue.Queue()
        self.http_session: str | None = None
        self.next_id = 1
        self.started = False
        self.over = False                    # switched off, deleted or changed: never started again
        self.errfile = None

    # ---------------------------------------------------------------- transport
    def _start_stdio(self) -> None:
        entry = self.entry
        command = shutil.which(entry["command"]) or entry["command"]
        flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
        self.errfile = tempfile.TemporaryFile()
        try:
            self.proc = subprocess.Popen([command, *(entry.get("args") or [])], stdin=subprocess.PIPE,
                                         stdout=subprocess.PIPE, stderr=self.errfile,
                                         env=child_env(entry), **flags)
        except OSError as exc:
            raise McpError(f"không chạy được `{entry['command']}`: {exc}") from exc
        lines = self.lines

        def reader(stream=self.proc.stdout) -> None:
            for raw in stream:
                lines.put(raw)
            lines.put(None)
        threading.Thread(target=reader, daemon=True).start()

    def _stderr_tail(self) -> str:
        if not self.errfile:
            return ""
        try:
            self.errfile.seek(0)
            return self.errfile.read().decode("utf-8", errors="replace").strip()[-400:]
        except (OSError, ValueError):
            return ""

    def _rpc_stdio(self, method: str, params: dict | None, timeout: int, notify: bool) -> dict:
        message = {"jsonrpc": "2.0", "method": method, **({"params": params} if params is not None else {})}
        rid = None
        if not notify:
            rid = self.next_id
            self.next_id += 1
            message["id"] = rid
        try:
            self.proc.stdin.write((json.dumps(message) + "\n").encode("utf-8"))
            self.proc.stdin.flush()
        except OSError as exc:
            raise McpError(f"server đã dừng ({exc})") from exc
        if notify:
            return {}
        deadline = time.monotonic() + timeout
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise McpError(f"server không trả lời sau {timeout}s")
            try:
                raw = self.lines.get(timeout=left)
            except queue.Empty:
                continue
            if raw is None:
                tail = self._stderr_tail()
                raise McpError("server đã thoát" + (f": {tail}" if tail else ""))
            try:
                reply = json.loads(raw)
            except ValueError:
                continue
            if isinstance(reply, dict) and reply.get("id") == rid:
                return reply

    def _rpc_http(self, method: str, params: dict | None, timeout: int, notify: bool, again: bool = False) -> dict:
        from .mcp_oauth import headers as login_headers
        message = {"jsonrpc": "2.0", "method": method, **({"params": params} if params is not None else {})}
        if not notify:
            message["id"] = self.next_id
            self.next_id += 1
        try:
            reply, session = post(self.entry["url"], message, {**({"Mcp-Session-Id": self.http_session} if self.http_session else {}),
                                                               **login_headers(self.entry, renew=again)}, timeout)
        except Refused as exc:
            if exc.code == 401 and self.entry.get("auth") == "oauth":
                if not again:                    # refused before anything was done: once more with a new token
                    return self._rpc_http(method, params, timeout, notify, again=True)
                raise McpError(f"{self.name} cần đăng nhập lại: Cài đặt > Kết nối trong cửa sổ chat") from exc
            if self.http_session and (exc.code == 404 or exc.code == 400 and "session" in exc.body.casefold()):
                raise _Ended("server đã kết thúc phiên kết nối") from exc
            raise McpError(str(exc)) from exc
        except BadAnswer as exc:
            raise McpError(str(exc)) from exc
        except (OSError, ValueError) as exc:
            raise McpError(f"{type(exc).__name__}: {exc}") from exc
        self.http_session = session or self.http_session
        return reply

    def rpc(self, method: str, params: dict | None = None, timeout: int = CALL_TIMEOUT, notify: bool = False) -> dict:
        send = self._rpc_http if self.entry.get("url") else self._rpc_stdio
        reply = send(method, params, timeout, notify)
        if "error" in reply:
            raise McpError(error_text(reply))
        return result(reply)

    # ---------------------------------------------------------------- lifecycle
    def ensure(self) -> None:
        if self.over:
            raise McpError(f"{self.name} đã được tắt hoặc sửa")
        if self.started and (self.entry.get("url") or (self.proc and self.proc.poll() is None)):
            return
        self.close()
        if not self.entry.get("url"):
            self._start_stdio()
        try:
            self.rpc("initialize", {"protocolVersion": PROTOCOL, "capabilities": {},
                                    "clientInfo": {"name": "agent-hub", "version": "0.3"}}, timeout=START_TIMEOUT)
            self.rpc("notifications/initialized", notify=True)
        except McpError:
            self.close()
            raise
        self.started = True

    def _in_session(self, act):
        """Run ``act``; when the server ended the session meanwhile, once more in a new one."""
        with self.lock:
            self.ensure()
            try:
                return act()
            except _Ended:
                self.close()
                self.ensure()
                return act()

    def _all_tools(self) -> list[dict]:
        tools, cursor = [], None
        for _ in range(10):
            page = self.rpc("tools/list", {"cursor": cursor} if cursor else {})
            tools.extend(tidy_tools(page.get("tools")))
            cursor = page.get("nextCursor")
            if not cursor:
                break
        return tools

    def list_tools(self) -> list[dict]:
        return self._in_session(self._all_tools)

    def call(self, tool: str, arguments: dict) -> str:
        return render_result(self._in_session(lambda: self.rpc("tools/call", {"name": tool, "arguments": arguments or {}})))

    def discard(self) -> None:
        """Stop for good; a call that waits for an answer ends with an error."""
        self.over = True
        self.close()

    def close(self) -> None:
        if self.proc is not None:
            try:
                self.proc.stdin.close()
            except OSError:
                pass
            _kill(self.proc)
            self.proc = None
        if self.errfile:
            try:
                self.errfile.close()
            except OSError:
                pass
            self.errfile = None
        self.lines = queue.Queue()
        self.http_session = None
        self.started = False


def render_result(result: dict) -> str:
    parts = []
    content = result.get("content")
    for block in content if isinstance(content, list) else []:
        if not isinstance(block, dict):
            continue
        kind = block.get("type")
        if kind == "text":
            parts.append(str(block.get("text") or ""))
        elif kind == "resource":
            resource = block["resource"] if isinstance(block.get("resource"), dict) else {}
            parts.append(str(resource.get("text") or f"[resource {resource.get('uri', '')}]"))
        else:
            parts.append(f"[{kind} — không hiển thị]")
    if not parts and result.get("structuredContent") is not None:
        parts.append(json.dumps(result["structuredContent"], ensure_ascii=False))
    text = "\n".join(p for p in parts if p).strip() or "(tool không trả về nội dung)"
    if len(text) > MAX_RESULT_CHARS:
        text = text[:MAX_RESULT_CHARS] + f"\n…(cắt bớt, tổng {len(text)} ký tự)"
    return ("LỖI từ tool: " + text) if result.get("isError") else text


# ---------------------------------------------------------------- manager
_SESSIONS: dict[str, _Session] = {}
_LOCK = threading.Lock()
_CACHE_LOCK = threading.Lock()
_FAILED: dict[str, tuple[str, float]] = {}          # server: (hash of its config, when to try it again)


def _cache_path():
    from ..memory.store import data_dir
    return data_dir() / "mcp-tools.json"


def _read_cache() -> dict:
    try:
        found = json.loads(_cache_path().read_text(encoding="utf-8"))
        return {k: v for k, v in found.items() if isinstance(v, dict)} if isinstance(found, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_cache(cache: dict) -> None:
    path = _cache_path()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def remember_tools(name: str, entry: dict, tools: list[dict]) -> None:
    with _CACHE_LOCK:
        cache = _read_cache()
        cache[name] = {"hash": config_hash(entry), "tools": tools, "at": int(time.time())}
        _write_cache(cache)
        _FAILED.pop(name, None)


def _session(name: str, entry: dict) -> _Session:
    with _LOCK:
        session = _SESSIONS.get(name)
        if session is None or session.hash != config_hash(entry):
            if session is not None:
                session.discard()
            session = _SESSIONS[name] = _Session(name, entry)
        return session


def enabled_servers() -> dict[str, dict]:
    from .mcp import load_mcp_servers
    from ..plugins import is_on
    return {n: e for n, e in load_mcp_servers().items() if e.get("enabled", True) and (not e.get("plugin") or is_on(e["plugin"]))}


def stop_unused() -> None:
    """End the servers that were switched off, deleted or changed (also from another program) since they were started."""
    if not _SESSIONS:
        return
    wanted = {name: config_hash(entry) for name, entry in enabled_servers().items()}
    with _LOCK:
        gone = [_SESSIONS.pop(name) for name, session in list(_SESSIONS.items()) if wanted.get(name) != session.hash]
    for session in gone:
        session.discard()


def stop_plugin(plugin: str) -> None:
    """End the servers that run from a plugin's folder, so that its files can be replaced."""
    with _LOCK:
        gone = [_SESSIONS.pop(name) for name, session in list(_SESSIONS.items()) if session.entry.get("plugin") == plugin]
    for session in gone:
        session.discard()


def available_tools(refresh_missing: bool = True) -> dict[str, list[dict]]:
    """{server: [tool...]} for enabled servers. Uses the cache; lists a server only when its cache is stale.
    A server that fails is left out, and not asked again for a while: every message of the chat comes here."""
    stop_unused()
    cache = _read_cache()
    out: dict[str, list[dict]] = {}
    for name, entry in enabled_servers().items():
        cached = cache.get(name) or {}
        if cached.get("hash") == config_hash(entry):
            out[name] = cached.get("tools") or []
        elif refresh_missing and not (_FAILED.get(name, ("", 0))[0] == config_hash(entry) and time.monotonic() < _FAILED[name][1]):
            try:
                tools = _session(name, entry).list_tools()
            except Exception:                    # whatever one server does, the others stay
                swallowed()
                _FAILED[name] = (config_hash(entry), time.monotonic() + TRY_AGAIN)
                continue
            remember_tools(name, entry, tools)
            out[name] = tools
    return out


def call_tool(server: str, tool: str, arguments: dict) -> str:
    entry = enabled_servers().get(server)
    if entry is None:
        raise McpError(f"không có MCP server `{server}` (hoặc đang tắt)")
    # No automatic retry: a tool may have side effects. A server that died between calls is restarted by ensure().
    return _session(server, entry).call(tool, arguments)


def close_all() -> None:
    with _LOCK:
        for session in _SESSIONS.values():
            session.discard()
        _SESSIONS.clear()
    _FAILED.clear()


atexit.register(close_all)
