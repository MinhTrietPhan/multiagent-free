"""MCP client side: the servers the hub connects to, and the bridge into the tool registry.

Servers come from ``<HUB_DATA_DIR>/mcp.json`` (edited from the VS Code settings page) and, for backwards
compatibility, the ``HUB_MCP_SERVERS`` JSON env var. File format (same fields as Claude Desktop/Code)::

    {"servers": {"github": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-github"],
                            "env": {"GITHUB_TOKEN": "..."}, "enabled": true},
                 "docs":   {"url": "https://example.com/mcp", "enabled": false}}}

Agents call the tools through `hub.tools.mcp_client` (no extra package). ``allowed_tools`` lists the tools the
user chose to "always allow"; every other call asks first.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from .registry import ToolRegistry, ToolSpec

_NAME = re.compile(r"^[A-Za-z0-9][\w.-]{0,63}$")
_lock = threading.RLock()


def mcp_config_path() -> Path:
    from ..memory.store import data_dir
    return data_dir() / "mcp.json"


def _clean(name: str, raw: dict) -> dict:
    """Validate one server entry; raises ValueError with a readable message."""
    if not _NAME.match(name or ""):
        raise ValueError("tên server chỉ gồm chữ, số, . _ - (tối đa 64 ký tự)")
    if not isinstance(raw, dict):
        raise ValueError(f"{name}: cấu hình phải là object")
    url = str(raw.get("url") or "").strip()
    command = str(raw.get("command") or "").strip()
    if bool(url) == bool(command):
        raise ValueError(f"{name}: cần đúng một trong hai: command (chạy local qua stdio) hoặc url (HTTP)")
    if url and not re.match(r"^https?://", url):
        raise ValueError(f"{name}: url phải bắt đầu bằng http:// hoặc https://")
    args = raw.get("args") or []
    if isinstance(args, str):
        args = args.split()
    env = raw.get("env") or {}
    if not isinstance(env, dict):
        raise ValueError(f"{name}: env phải là object KEY: value")
    headers = raw.get("headers") or {}
    if not isinstance(headers, dict):
        raise ValueError(f"{name}: headers phải là object")
    entry = {"enabled": bool(raw.get("enabled", True))}
    if url:
        entry.update(url=url, headers={str(k): str(v) for k, v in headers.items()})
        if raw.get("auth") == "oauth":               # signed in with the browser: hub.tools.mcp_oauth has the token
            entry["auth"] = "oauth"
    else:
        entry.update(command=command, args=[str(a) for a in args], env={str(k): str(v) for k, v in env.items()})
    allowed = raw.get("allowed_tools") or []
    if isinstance(allowed, list) and allowed:
        entry["allowed_tools"] = sorted({str(t) for t in allowed})
    if raw.get("description"):
        entry["description"] = str(raw["description"])[:200]
    if raw.get("plugin"):
        entry["plugin"] = str(raw["plugin"])[:64]      # it came with this plugin and leaves with it
    return entry


class Damaged(ValueError):
    """mcp.json is there but cannot be understood."""


def _file() -> dict:
    """What mcp.json holds, {} when there is none yet. Raises Damaged, or OSError when it cannot be read now."""
    try:
        text = mcp_config_path().read_text(encoding="utf-8-sig")               # Notepad puts a mark in front
        data = json.loads(text) if text.strip() else {}
    except FileNotFoundError:
        return {}
    except ValueError as exc:
        raise Damaged(str(exc)) from exc
    if not isinstance(data, dict) or not isinstance(data.get("servers") or {}, dict):
        raise Damaged("servers")
    return data


def _sorted_out(data: dict) -> tuple[dict[str, dict], dict[str, str]]:
    """(servers that can be used, why each of the others cannot)."""
    servers, wrong = {}, {}
    for name, raw in (data.get("servers") or {}).items():
        try:
            servers[name] = _clean(name, raw)
        except ValueError as exc:
            wrong[name] = str(exc)
    return servers, wrong


def file_warning() -> str:
    """What the settings page says about mcp.json when something in it is not used."""
    try:
        wrong = _sorted_out(_file())[1]
    except Damaged:
        return ("File mcp.json bị hỏng nên các kết nối cũ không hiện ra. Bạn sửa file đó thì chúng trở lại. "
                "Nếu bạn lưu một kết nối ở đây trước, bản hỏng được cất riêng bên cạnh, không mất.")
    except OSError:
        return "Chưa đọc được file mcp.json (chương trình khác đang giữ nó?)."
    return "Có mục trong mcp.json không dùng được: " + "; ".join(f"«{name}» ({why})" for name, why in wrong.items()) + "." if wrong else ""


def load_mcp_servers() -> dict[str, dict]:
    """All configured servers (file first; env entries the file does not define are added)."""
    try:
        servers = _sorted_out(_file())[0]
    except (OSError, ValueError):
        servers = {}
    raw_env = os.getenv("HUB_MCP_SERVERS", "").strip()
    if raw_env:
        try:
            for name, raw in json.loads(raw_env).items():
                if name not in servers:
                    try:
                        servers[name] = {**_clean(name, raw), "source": "env"}
                    except ValueError:
                        continue
        except (ValueError, AttributeError):
            pass
    return servers


def put_in_place(tmp: Path, path: Path) -> None:
    """os.replace that waits a moment: Windows refuses it while another program (a virus scanner, a reader) has the file open."""
    for wait in (0.02, 0.05, 0.1, 0.2, 0.4, 0.8):
        try:
            return os.replace(tmp, path)
        except PermissionError:
            time.sleep(wait)
    os.replace(tmp, path)


def _write(servers: dict[str, dict]) -> Path:
    """Entries that came from HUB_MCP_SERVERS are not copied into the file; what is in it and cannot be used is not thrown away."""
    clean = {name: _clean(name, raw) for name, raw in servers.items() if (raw or {}).get("source") != "env"}
    path = mcp_config_path()
    try:
        data = _file()
    except Damaged:
        os.replace(path, path.with_name(f"mcp.hong-{time.strftime('%Y%m%d-%H%M%S')}.json"))
        data = {}
    except OSError as exc:
        raise ValueError("Chưa đọc được file mcp.json nên tôi không ghi đè. Đóng chương trình đang mở nó rồi thử lại.") from exc
    unusable = {name: data["servers"][name] for name in _sorted_out(data)[1] if name not in clean}
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({**data, "servers": {**clean, **unusable}}, ensure_ascii=False, indent=2), encoding="utf-8")
    if os.name != "nt":
        tmp.chmod(0o600)
    put_in_place(tmp, path)
    return path


@contextmanager
def editing():
    """``with editing() as servers:`` change the servers of the file; written at the end, unless something is raised. One at a
    time, also across programs (the bot, VS Code and the window share the file). Not to be nested."""
    from ..schedules import _FileLock
    from .mcp_client import stop_unused
    with _lock, _FileLock(mcp_config_path().with_suffix(".lock")):
        servers = {name: entry for name, entry in load_mcp_servers().items() if entry.get("source") != "env"}
        yield servers
        _write(servers)
    stop_unused()


def save_mcp_servers(servers: dict[str, dict]) -> Path:
    """Replace all servers of the file with these (validated)."""
    with editing() as kept:
        wanted = dict(servers)
        kept.clear()
        kept.update(wanted)
    return mcp_config_path()


def has_mcp_servers() -> bool:
    return any(e.get("enabled", True) for e in load_mcp_servers().values())


async def load_mcp_tools(registry: ToolRegistry):
    """Register the tools of enabled servers for `/tools` and `/tool` (CLI, Telegram). No extra package needed."""
    from .mcp_client import available_tools, call_tool
    specs = []
    for server, tools in available_tools().items():
        for tool in tools:
            spec = ToolSpec(name=f"{server}.{tool['name']}", description=tool.get("description") or "MCP tool",
                            handler=(lambda _s=server, _t=tool["name"], **kwargs: call_tool(_s, _t, kwargs)),
                            requires_confirmation=True, source="mcp")
            registry.register(spec, replace=True)
            specs.append(spec)
    return specs


def allow_tool(server: str, tool: str) -> None:
    """Remember "always allow" for one tool of a server (asked once, then called without a question)."""
    with editing() as servers:
        if server in servers:
            servers[server]["allowed_tools"] = sorted({*(servers[server].get("allowed_tools") or []), tool})
