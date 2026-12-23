"""What the Cài đặt page of the chat window asks for: ``settings_api`` plus connections, plugins, skills, memory and backups.

The page never gets a stored key back: values of ``env`` and ``headers`` go out as "••••1234", and a value that comes back like
that means "as it was".
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

from ... import automate, connectors, plugins, settings_api
from ...memory.store import MemoryStore, data_dir
from ...skills import SkillRegistry
from ...tools import mcp_oauth
from ...tools.mcp import load_mcp_servers, save_mcp_servers

HIDDEN = "•"
# Asking for the list of models (or who the key belongs to) says whether a key works, and takes nothing of the free quota
KEY_TESTS = {"GOOGLE_API_KEY": ("https://generativelanguage.googleapis.com/v1beta/models?pageSize=1", "x-goog-api-key", ""),
             "GROQ_API_KEY": ("https://api.groq.com/openai/v1/models", "Authorization", "Bearer "),
             "OPENROUTER_API_KEY": ("https://openrouter.ai/api/v1/key", "Authorization", "Bearer ")}

KEY_PAGES = {"GOOGLE_API_KEY": "https://aistudio.google.com/apikey", "GROQ_API_KEY": "https://console.groq.com/keys", "OPENROUTER_API_KEY": "https://openrouter.ai/keys",
             "BRAVE_API_KEY": "https://api-dashboard.search.brave.com", "TAVILY_API_KEY": "https://app.tavily.com", "HUB_TELEGRAM_BOT_TOKEN": "https://t.me/BotFather"}


# ------------------------------------------------------------------ connections
def _servers() -> dict:
    state = settings_api.mcp_state()
    for entry in state["servers"].values():
        for part in ("env", "headers"):
            if part in entry:
                entry[part] = {k: settings_api._mask(v) if v else "" for k, v in entry[part].items()}
        entry["signed_in"] = entry.get("auth") == "oauth" and mcp_oauth.signed_in(entry["url"])
        entry["paused"] = bool(entry.get("plugin")) and not plugins.is_on(entry["plugin"])
    return {**state, "connectors": connectors.catalog(state["servers"])}


def _own() -> dict:
    return {k: v for k, v in load_mcp_servers().items() if v.get("source") != "env"}


def _mine(name: str) -> dict:
    servers = _own()
    if name not in servers:
        raise ValueError(f"Không sửa được kết nối «{name}».")
    return servers


def _unmask(entry: dict, old: dict) -> dict:
    for part in ("env", "headers"):
        for key, value in (entry.get(part) or {}).items():
            if str(value).startswith(HIDDEN):
                if key not in (old.get(part) or {}):
                    raise ValueError(f"{key}: hãy nhập lại giá trị.")
                entry[part][key] = old[part][key]
    return entry


def _save_server(params: dict) -> dict:
    name, old_name = str(params.get("name") or "").strip(), str(params.get("old_name") or "")
    if name != old_name and name in load_mcp_servers():
        raise ValueError(f"Đã có kết nối tên «{name}».")
    entry = _unmask(dict(params.get("entry") or {}), _own().get(old_name) or {})
    settings_api.save_mcp_server(name, entry, old_name)
    return {"mcp": _servers()}


def _patch_server(params: dict) -> dict:
    name = str(params.get("name") or "")
    servers = _mine(name)
    if "enabled" in params:
        servers[name]["enabled"] = bool(params["enabled"])
    if "allowed_tools" in params:                         # only ever shorter: "always" is said when the agent asks
        servers[name]["allowed_tools"] = [t for t in servers[name].get("allowed_tools") or [] if t in params["allowed_tools"]]
    save_mcp_servers(servers)
    return {"mcp": _servers()}


def _delete_server(params: dict) -> dict:
    name = str(params.get("name") or "")
    _mine(name)
    settings_api.delete_mcp_server(name)
    return {"mcp": _servers()}


def _connect(params: dict) -> dict:
    try:
        test = connectors.add(str(params["id"]), str(params.get("key") or "")) if params.get("id") else connectors.login(str(params.get("name") or ""))
    except mcp_oauth.LoginError as exc:
        test = {"ok": False, "error": str(exc), "tools": []}
    return {"test": test, "mcp": _servers()}


# ------------------------------------------------------------------ skills, memory
def _all_skills() -> list:
    return SkillRegistry().load_all(everything=True)


def _skill(name: str):
    found = next((s for s in _all_skills() if s.name == name), None)
    if found is None:
        raise ValueError(f"Không có skill «{name}».")
    return found


def _skills() -> list[dict]:
    off = plugins.off_skills()
    return [{"name": s.name, "description": s.description[:400], "on": s.name not in off, "plugin": s.plugin, "own": automate.is_own(s),
             "steps": automate._steps_of(s) is not None} for s in _all_skills()]


def _body(content: str) -> str:
    """SKILL.md without the lines between the two ``---``."""
    head, _, rest = content.partition("\n---")
    return rest.partition("\n")[2].strip() if head.startswith("---") and rest else content.strip()


def _save_skill(params: dict) -> dict:
    name, about, body = (str(params.get(k) or "").strip() for k in ("name", "description", "body"))
    old = str(params.get("old_name") or "")
    if not name or not body:
        raise ValueError("Skill cần có tên và cách làm.")
    key = automate.slug(name)
    if key in automate.RESERVED:
        raise ValueError(f"Tên «{name}» trùng với một lệnh, hãy chọn tên khác.")
    if key != old and any(automate.slug(s.name) == key for s in _all_skills()):
        raise ValueError(f"Đã có skill tên «{key}».")
    before = _skill(old) if old else None
    if before and not automate.is_own(before):
        raise ValueError("Chỉ sửa được skill do bạn tạo.")
    automate.save_skill(name, about or body.splitlines()[0], body, automate._steps_of(before) if before else None)
    if before and key != old:
        automate.delete_skill(before)
    return {"skills": _skills()}


def _delete_skill(name: str) -> dict:
    skill = _skill(name)
    if not automate.is_own(skill):
        raise ValueError("Chỉ xoá được skill do bạn tạo. Skill khác thì tắt đi là được.")
    automate.delete_skill(skill)
    plugins.switch_skill(name, True)
    return {"skills": _skills()}


def _memory(params: dict | None = None) -> dict:
    from ...memory import about
    store, params = MemoryStore(), params or {}
    said = ""
    if params.get("add"):
        reply = about._keep(str(params["add"]), store)
        if not getattr(reply, "ok", True):
            raise ValueError(str(reply))
        said = str(reply)
    elif "forget" in params:                              # by its text: the list may have changed since it was shown
        kept = about._entries(store)
        if params["forget"] not in kept:
            raise ValueError("Dòng này không còn trong trí nhớ.")
        said = str(about._forget(str(kept.index(params["forget"]) + 1), store))
    return {"memory": about._entries(store), "said": said}


# ------------------------------------------------------------------ the rest
def _backup(make: bool = False) -> dict:
    from ... import backup
    where, said = backup.folder(), ""
    if make:
        said = str(backup.backup_command("", None))
    return {"backup": {"folder": str(where or ""), "copies": [f"{backup._when(p)} · {backup._size(p)}" for p in backup.copies(where)[:5]] if where else []}, "said": said}


def _models(params: dict | None = None) -> dict:
    from ... import model_choice
    if params is not None:
        model = str(params.get("model") or "").strip()
        if model and (problem := model_choice.check(model)):
            raise ValueError(problem)
        model_choice.set_choice(model_choice.ALL, model or None)
    chosen = model_choice.load()
    return {"models": {"names": model_choice.candidates(), "chosen": chosen.get(model_choice.ALL, ""),
                       "agents": {k: v for k, v in chosen.items() if k != model_choice.ALL}}}


def test_key(name: str, value: str = "", opener=urllib.request.urlopen) -> dict:
    """{ok, text}: does this key (typed, or the one that is kept) work?"""
    if name not in KEY_TESTS:
        raise ValueError("Không thử được khoá này.")
    address, header, before = KEY_TESTS[name]
    value = value.strip() or os.getenv(name, "").strip()
    if not value:
        return {"ok": False, "text": "Chưa có khoá."}
    try:
        with opener(urllib.request.Request(address, headers={header: before + value, "User-Agent": "agent-hub"}), timeout=20):
            return {"ok": True, "text": "Khoá dùng được."}
    except urllib.error.HTTPError as exc:
        return {"ok": exc.code == 429, "text": "Khoá đúng, nhưng đang hết lượt." if exc.code == 429 else f"Khoá không dùng được (lỗi {exc.code})."}
    except (OSError, ValueError) as exc:
        return {"ok": False, "text": f"Không thử được: {type(exc).__name__}. Kiểm tra mạng hoặc khoá có ký tự lạ."}


def _everything() -> dict:
    from ...guard import status
    return {"overview": settings_api.overview(), "env": settings_api.env_fields(), "code": settings_api.code_settings(), "mcp": _servers(),
            "telegram": settings_api.telegram_state(), "plugins": plugins.state(), "skills": _skills(), "pin": status(), "key_tests": list(KEY_TESTS), "key_pages": KEY_PAGES,
            "data_dir": str(data_dir()), **_memory(), **_backup(), **_models()}


def _with_plugins(**more) -> dict:
    return {"plugins": plugins.state(), "skills": _skills(), "mcp": _servers(), **more}


def _plugin(params: dict) -> dict:
    action, name = params.get("action"), str(params.get("name") or "")
    if action == "look":
        return plugins.look(str(params.get("source") or ""))
    if action == "inside":
        return plugins.look_inside(str(params.get("token") or ""), str(params.get("inside") or ""))
    if action == "install":
        return _with_plugins(installed=plugins.install(str(params.get("token") or "")))
    if action == "switch":
        plugins.switch_plugin(name, bool(params.get("on")))
    elif action == "remove":
        plugins.remove(name)
    else:
        raise ValueError(f"Không có thao tác {action}.")
    return _with_plugins()


def _stop_login() -> dict:
    mcp_oauth.give_up()
    return {}


def _switch_skill(params: dict) -> dict:
    plugins.switch_skill(_skill(str(params.get("name") or "")).name, bool(params.get("on")))
    return {"skills": _skills()}


def _show_skill(name: str) -> dict:
    skill = _skill(name)
    return {"name": skill.name, "description": skill.description, "body": _body(skill.content), "path": str(skill.path)}


METHODS = {
    "get": lambda p: _everything(),
    "mcpSave": _save_server,
    "mcpPatch": _patch_server,
    "mcpDelete": _delete_server,
    "mcpTest": lambda p: {"test": settings_api.test_mcp_server(str(p.get("name") or "")), "mcp": _servers()},
    "mcpImport": lambda p: {"added": settings_api.import_mcp(str(p.get("source") or ""))["added"], "mcp": _servers()},
    "connect": _connect,
    "connectStop": lambda p: _stop_login(),
    "plugin": _plugin,
    "skillSwitch": _switch_skill,
    "skillShow": lambda p: _show_skill(str(p.get("name") or "")),
    "skillSave": _save_skill,
    "skillDelete": lambda p: _delete_skill(str(p.get("name") or "")),
    "memory": _memory,
    "backup": lambda p: _backup(make=True),
    "model": _models,
    "testKey": lambda p: test_key(str(p.get("name") or ""), str(p.get("value") or "")),
}
SHARED = {"settings.saveEnv", "settings.saveCode", "settings.report", "settings.telegram", "settings.forgetProject"}


def handle(method: str, params: dict) -> dict:
    if method in SHARED:
        out = settings_api.handle(method, params)
        return {**out, "env": settings_api.env_fields(), "overview": settings_api.overview(), **_models()} if method == "settings.saveEnv" else out
    own = METHODS.get(method.removeprefix("settings."))
    if own is None:
        raise ValueError(f"Không có lệnh {method}")
    return json.loads(json.dumps(own(params), default=str))
