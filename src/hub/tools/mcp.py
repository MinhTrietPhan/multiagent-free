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
from pathlib import Path

from .registry import ToolRegistry, ToolSpec

_NAME = re.compile(r"^[A-Za-z0-9][\w.-]{0,63}$")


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


def load_mcp_servers() -> dict[str, dict]:
    """All configured servers (file first; env entries the file does not define are added)."""
    servers: dict[str, dict] = {}
    try:
        data = json.loads(mcp_config_path().read_text(encoding="utf-8"))
        for name, raw in (data.get("servers") or {}).items():
            try:
                servers[name] = _clean(name, raw)
            except ValueError:
                continue
    except (OSError, ValueError, AttributeError):
        pass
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


def save_mcp_servers(servers: dict[str, dict]) -> Path:
    """Validate and write the file (entries that came from HUB_MCP_SERVERS are not copied into it)."""
    clean = {name: _clean(name, raw) for name, raw in servers.items() if (raw or {}).get("source") != "env"}
    path = mcp_config_path()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"servers": clean}, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    return path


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
    servers = {k: v for k, v in load_mcp_servers().items() if v.get("source") != "env"}
    if server not in servers:
        return
    allowed = set(servers[server].get("allowed_tools") or [])
    allowed.add(tool)
    servers[server]["allowed_tools"] = sorted(allowed)
    save_mcp_servers(servers)
