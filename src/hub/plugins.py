"""Plugins: a folder in the format of Claude Code plugins (``skills/*/SKILL.md``, ``.mcp.json``, ``.claude-plugin/plugin.json``)
kept in ``<data dir>/plugins/<name>``. Installed from Cài đặt > Plugin, always after a look at what is inside.

* Its skills join the others (``hub.skills``), its MCP servers join ``mcp.json`` switched off: the user turns them on.
* Nothing of it is run while installing, and hooks, commands and agents of a plugin are never used.
* A GitHub repository may also be a list of plugins (``.claude-plugin/marketplace.json``) or just skills.
* ``<data dir>/plugins.json`` holds what is switched off (plugins, and any skill by name) and where each plugin came from.
"""
from __future__ import annotations

import io
import json
import os
import re
import secrets
import shutil
import stat
import tempfile
import threading
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from .faults import swallowed

MAX_DOWNLOAD = 60 * 2**20
MAX_FILES, MAX_BYTES = 4000, 60 * 2**20            # of one plugin
_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,47}")
_LEFT_OUT = {".git", "node_modules", "__pycache__", ".venv"}
_GITHUB = re.compile(r"(?:https?://)?(?:www\.)?github\.com/([\w.-]+)/([\w.-]+?)(?:\.git)?(?:/tree/([^/\s]+)(?:/(\S*?))?)?/?", re.IGNORECASE)
_SHORT = re.compile(r"([\w-]+)/([\w.-]+)")
NOT_USED = {"commands": "lệnh", "hooks": "hook", "agents": "agent phụ"}
_lock = threading.RLock()


class PluginError(ValueError):
    """Its text is shown to the user."""


def plugins_dir() -> Path:
    from .memory.store import data_dir
    return data_dir() / "plugins"


# ------------------------------------------------------------------ what is on
def _state_path() -> Path:
    from .memory.store import data_dir
    return data_dir() / "plugins.json"


def _state() -> dict:
    try:
        found = json.loads(_state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        found = {}
    found = found if isinstance(found, dict) else {}
    return {"off_plugins": list(found.get("off_plugins") or []), "off_skills": list(found.get("off_skills") or []), "from": dict(found.get("from") or {})}


def _save(state: dict) -> None:
    path = _state_path()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def _switch(which: str, name: str, on: bool) -> None:
    with _lock:
        state = _state()
        state[which] = sorted((set(state[which]) - {name}) | (set() if on else {name}))
        _save(state)


def switch_plugin(name: str, on: bool) -> None:
    from .tools.mcp_client import stop_unused
    _folder(name)
    _switch("off_plugins", name, on)
    stop_unused()


def switch_skill(name: str, on: bool) -> None:
    _switch("off_skills", name, on)


def off_skills() -> set[str]:
    return set(_state()["off_skills"])


def is_on(name: str) -> bool:
    return name not in _state()["off_plugins"] and (plugins_dir() / name).is_dir()


def installed() -> list[str]:
    try:
        return sorted(p.name for p in plugins_dir().iterdir() if p.is_dir() and _NAME.fullmatch(p.name))
    except OSError:
        return []


def active_folders() -> list[Path]:
    off = set(_state()["off_plugins"])
    return [plugins_dir() / name for name in installed() if name not in off]


def _folder(name: str) -> Path:
    if name not in installed():
        raise PluginError(f"Không có plugin «{name}».")
    return plugins_dir() / name


# ------------------------------------------------------------------ what is inside a folder
def _json(path: Path) -> dict:
    try:
        found = json.loads(path.read_text(encoding="utf-8-sig"))
        return found if isinstance(found, dict) else {}
    except (OSError, ValueError):
        return {}


def _inside(folder: Path, relative: str) -> Path | None:
    """A path a manifest names, when it stays in the plugin."""
    try:
        path = (folder / relative).resolve()
        return path if path.is_relative_to(folder.resolve()) else None
    except (OSError, ValueError):
        return None


def _manifest(folder: Path) -> dict:
    return _json(folder / ".claude-plugin" / "plugin.json") or _json(folder / "plugin.json")


def skill_files(folder: Path) -> list[Path]:
    """The SKILL.md files: where the manifest says, else skills/, .claude/skills/, the top folders, or the folder itself."""
    named = _manifest(folder).get("skills")
    named = [named] if isinstance(named, str) else [n for n in named if isinstance(n, str)] if isinstance(named, list) else []
    found: list[Path] = []
    for place in [p for n in named if (p := _inside(folder, n))]:
        found += [place / "SKILL.md"] if (place / "SKILL.md").is_file() else sorted(place.glob("*/SKILL.md"))
    for pattern in ("skills/*/SKILL.md", ".claude/skills/*/SKILL.md", "*/SKILL.md", "SKILL.md"):
        if found:
            break
        found = sorted(folder.glob(pattern))
    return list(dict.fromkeys(found))


def _servers(folder: Path) -> dict[str, dict]:
    """The MCP servers it brings, as entries of mcp.json."""
    named = _manifest(folder).get("mcpServers")
    if isinstance(named, str):
        path = _inside(folder, named)
        named = _json(path) if path else {}
    raw = {**_json(folder / ".mcp.json"), **(named if isinstance(named, dict) else {})}
    raw = {**{k: v for k, v in raw.items() if k != "mcpServers"}, **(raw.get("mcpServers") if isinstance(raw.get("mcpServers"), dict) else {})}
    return {str(name): entry for name, entry in raw.items() if isinstance(entry, dict) and (entry.get("url") or entry.get("command"))}


@dataclass
class _Look:
    """Something the user is looking at before deciding."""
    folder: Path
    source: str
    name: str                                                # when it has no manifest that says it
    keep: tempfile.TemporaryDirectory | None = None          # a download, gone with this object


_looks: dict[str, _Look] = {}


def _runs(entry: dict) -> str:
    return str(entry.get("url") or " ".join([str(entry.get("command")), *map(str, entry.get("args") or [])]))[:300]


def _describe(folder: Path, name: str) -> dict:
    from .automate import slug
    from .skills.registry import read_skill
    manifest = _manifest(folder)
    called = slug(str(manifest.get("name") or name))
    skills = [(called if f.parent == folder else s.name, s.description[:300]) for f in skill_files(folder) if (s := read_skill(f))]
    author = manifest.get("author")
    return {
        "name": called, "description": str(manifest.get("description") or "")[:400],
        "version": str(manifest.get("version") or "")[:40], "author": str(author.get("name") if isinstance(author, dict) else author or "")[:80],
        "skills": [{"name": label, "description": about} for label, about in skills],
        "servers": [{"name": n, "runs": _runs(e), "local": not e.get("url")} for n, e in _servers(folder).items()],
        "unused": [label for part, label in NOT_USED.items() if (folder / part).is_dir()],
    }


# ------------------------------------------------------------------ looking at a source
def _download(owner: str, repo: str, branch: str = "") -> bytes:
    address = f"https://codeload.github.com/{owner}/{repo}/zip/{branch or 'HEAD'}"
    try:
        with urllib.request.urlopen(urllib.request.Request(address, headers={"User-Agent": "agent-hub"}), timeout=60) as reply:
            data = reply.read(MAX_DOWNLOAD + 1)
    except urllib.error.HTTPError as exc:
        raise PluginError(f"GitHub không có repo công khai {owner}/{repo}." if exc.code == 404 else f"GitHub trả lời lỗi {exc.code}.") from exc
    except OSError as exc:
        raise PluginError("Không tải được từ GitHub. Kiểm tra mạng rồi thử lại.") from exc
    if len(data) > MAX_DOWNLOAD:
        raise PluginError(f"Repo quá lớn (hơn {MAX_DOWNLOAD // 2**20} MB).")
    return data


def _safe(name: str) -> bool:
    parts = PurePosixPath(name).parts
    return bool(parts) and not name.startswith("/") and not any(p == ".." or re.search(r'[\\:*?"<>|\x00-\x1f]', p) or p.endswith((".", " ")) for p in parts)


def _unpack(data: bytes, into: Path) -> Path:
    """The files of a GitHub zip (all in one folder); links and odd names are left out."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            items = [i for i in archive.infolist() if not i.is_dir() and _safe(i.filename) and not stat.S_ISLNK(i.external_attr >> 16)]
            if sum(i.file_size for i in items) > 5 * MAX_DOWNLOAD or len(items) > 30_000:
                raise PluginError("Repo quá lớn.")
            for item in items:
                target = into / item.filename
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(archive.read(item))
    except (zipfile.BadZipFile, OSError) as exc:
        raise PluginError("Gói tải về bị hỏng.") from exc
    tops = [p for p in into.iterdir() if p.is_dir()]
    if len(tops) != 1:
        raise PluginError("Gói tải về không có gì để cài.")
    return tops[0]


def _keep(look: _Look) -> str:
    with _lock:
        while len(_looks) >= 6:
            old = _looks.pop(next(iter(_looks)))
            if old.keep and all(old.keep is not other.keep for other in _looks.values()):
                old.keep.cleanup()
        token = secrets.token_hex(8)
        _looks[token] = look
    return token


def _seen(token: str) -> _Look | None:
    """What was looked at; using it again keeps it longer than the others."""
    with _lock:
        if token in _looks:
            _looks[token] = _looks.pop(token)
        return _looks.get(token)


def _choices(folder: Path) -> list[dict]:
    """The plugins a repository lists; ``pick`` is what ``look`` / ``look_inside`` takes."""
    out = []
    for item in _json(folder / ".claude-plugin" / "marketplace.json").get("plugins") or []:
        if not isinstance(item, dict) or not item.get("name"):
            continue
        source, inside, link = item.get("source"), "", ""
        if isinstance(source, str):
            path = _inside(folder, source)
            inside = path.relative_to(folder.resolve()).as_posix() if path and path.is_dir() else ""
        elif isinstance(source, dict):
            link = str(source.get("repo") or source.get("url") or "")
            if (found := _GITHUB.fullmatch(link) or _SHORT.fullmatch(link)) and source.get("path"):
                link = f"https://github.com/{found[1]}/{found[2]}/tree/{source.get('ref') or 'HEAD'}/{source['path']}"
            elif not found:
                link = ""
        if inside or link:
            out.append({"name": str(item["name"])[:80], "description": str(item.get("description") or "")[:300], "inside": inside, "link": link})
    return sorted(out, key=lambda c: c["name"].casefold())


def _shown(look: _Look) -> dict:
    found = _describe(look.folder, look.name)
    if not found["skills"] and not found["servers"]:
        only = f" (chỉ có {', '.join(found['unused'])}, thứ mà Agent Hub không dùng)" if found["unused"] else ""
        raise PluginError(f"Trong đó không có skill hay kết nối nào{only}.")
    return {"plugin": {**found, "token": _keep(look), "source": look.source, "installed": found["name"] in installed()}}


def look(source: str, download=_download) -> dict:
    """What a folder or a GitHub address holds: {plugin} or, for a list of plugins, {choices, token}. Installs nothing."""
    source = source.strip().strip('"')
    if not source:
        raise PluginError("Dán link GitHub hoặc đường dẫn thư mục vào ô trước.")
    github = _GITHUB.fullmatch(source)
    if not github and (path := Path(source).expanduser()).is_absolute():
        if not path.is_dir():
            raise PluginError("Không có thư mục này trên máy.")
        found = _Look(path, str(path), path.name)
    else:
        github = github or _SHORT.fullmatch(source)
        if not github:
            raise PluginError("Cần link GitHub (github.com/chủ/repo) hoặc đường dẫn đầy đủ của một thư mục.")
        owner, repo, branch, inside = (*github.groups(), None, None)[:4]
        place = tempfile.TemporaryDirectory(prefix="agent-hub-plugin-", ignore_cleanup_errors=True)
        folder = _unpack(download(owner, repo, branch or ""), Path(place.name))
        name = repo
        if inside:
            folder = _inside(folder, inside)
            if folder is None or not folder.is_dir():
                raise PluginError(f"Repo này không có thư mục {inside}.")
            name = folder.name
        found = _Look(folder, source, name, place)
    if choices := _choices(found.folder):
        return {"choices": choices, "token": _keep(found), "source": source}
    return _shown(found)


def _address(source: str, inside: str) -> str:
    """Where a plugin of a list is, in a form ``look`` takes again (to update it)."""
    github = _GITHUB.fullmatch(source) or _SHORT.fullmatch(source)
    if not github or Path(source).is_absolute():
        return str(Path(source) / inside)
    branch, before = (*github.groups(), None, None)[2:4]
    return f"https://github.com/{github[1]}/{github[2]}/tree/{branch or 'HEAD'}/{before + '/' if before else ''}{inside}"


def look_inside(token: str, inside: str) -> dict:
    """One plugin of a list that was looked at."""
    parent = _seen(token)
    folder = _inside(parent.folder, inside) if parent else None
    if parent is None or folder is None or not folder.is_dir():
        raise PluginError("Danh sách này đã cũ, hãy xem lại link.")
    return _shown(_Look(folder, _address(parent.source, inside), folder.name, parent.keep))


# ------------------------------------------------------------------ installing, removing
def _copy(source: Path, target: Path) -> None:
    files = size = 0
    for here, folders, names in os.walk(source):
        folders[:] = [f for f in folders if f not in _LEFT_OUT and not _is_link(Path(here, f))]
        for name in names:
            path = Path(here, name)
            if _is_link(path) or name.casefold().startswith(".env"):
                continue
            files, size = files + 1, size + path.stat().st_size
            if files > MAX_FILES or size > MAX_BYTES:
                raise PluginError(f"Plugin quá lớn (tối đa {MAX_FILES} file, {MAX_BYTES // 2**20} MB).")
            place = target / path.relative_to(source)
            place.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, place)


def _is_link(path: Path) -> bool:
    return path.is_symlink() or getattr(path, "is_junction", lambda: False)()


def _clean_values(values: dict, folder: Path) -> dict:
    """``${CLAUDE_PLUGIN_ROOT}`` is this folder; any other variable is for the user to fill in."""
    return {k: "" if re.search(r"\$\{?\w+", text := _place(v, folder)) else text for k, v in values.items()}


def _place(value, folder: Path) -> str:
    return str(value).replace("${CLAUDE_PLUGIN_ROOT}", folder.as_posix())


def _add_servers(name: str, folder: Path) -> None:
    from .tools.mcp import editing
    with editing() as servers:
        _put_servers(name, folder, servers)


def _put_servers(name: str, folder: Path, servers: dict) -> None:
    from .tools.mcp import _clean
    before = {k: servers.pop(k) for k in [k for k, v in servers.items() if v.get("plugin") == name]}
    for label, raw in _servers(folder).items():
        key = re.sub(r"[^\w.-]+", "-", label).strip("-.")[:50] or name
        key = key if key not in servers else f"{name}-{key}"[:64]
        entry = {"plugin": name, "enabled": False, "description": f"Của plugin {name}"}
        if raw.get("url"):
            entry.update(url=_place(raw["url"], folder), headers=_clean_values(raw.get("headers") or {}, folder))
        else:
            entry.update(command=_place(raw["command"], folder), args=[_place(a, folder) for a in raw.get("args") or []],
                         env=_clean_values(raw.get("env") or {}, folder))
        old = before.get(key) or {}
        if (old.get("url"), old.get("command"), old.get("args")) == (entry.get("url"), entry.get("command"), entry.get("args")):
            entry = old                                   # installed again: what the user filled in and switched on stays
        try:
            servers[key] = _clean(key, entry)
        except ValueError:
            continue                                      # not something this hub can connect to


def _set_aside(folder: Path) -> Path:
    """Move an installed plugin out of the way in one step: all of it, or (a file is open) nothing."""
    from .tools.mcp_client import stop_plugin
    stop_plugin(folder.name)                              # its own server may be the one that holds the files
    aside = plugins_dir() / f".old-{secrets.token_hex(4)}-{folder.name}"
    try:
        os.replace(folder, aside)
    except OSError as exc:
        raise PluginError(f"Plugin «{folder.name}» đang được dùng nên chưa thay đổi gì. Tắt nó đi, chờ vài giây rồi thử lại ({exc.strerror or exc}).") from exc
    return aside


def _sweep(removed: str = "") -> None:
    """Clear what installing left behind. A plugin that could not go back to its place earlier goes back now."""
    for left in plugins_dir().glob(".new-*"):
        shutil.rmtree(left, ignore_errors=True)
    for left in plugins_dir().glob(".old-*"):
        name = left.name.split("-", 2)[-1]
        if name == removed or (plugins_dir() / name).is_dir():
            shutil.rmtree(left, ignore_errors=True)
        else:
            try:
                os.replace(left, plugins_dir() / name)
            except OSError:
                swallowed()


def install(token: str) -> str:
    """Copy what was looked at into the hub; returns its name. The same name again replaces it."""
    found = _seen(token)
    if found is None:
        raise PluginError("Bản xem trước này đã cũ, hãy xem lại link.")
    name = _describe(found.folder, found.name)["name"]
    if plugins_dir().resolve().is_relative_to(found.folder.resolve()):
        raise PluginError("Thư mục này chứa chính dữ liệu của Agent Hub, hãy chọn đúng thư mục của plugin.")
    target, fresh = plugins_dir() / name, plugins_dir() / f".new-{token}"
    with _lock:
        before, existed, aside, done = _state(), target.is_dir(), None, False
        try:
            _copy(found.folder, fresh)
            aside = _set_aside(target) if existed else None
            os.replace(fresh, target)
            _save({**before, "from": {**before["from"], name: found.source}, "off_plugins": [p for p in before["off_plugins"] if p != name]})
            _add_servers(name, target)
            done = True
        except PluginError:
            raise
        except (OSError, ValueError) as exc:
            raise PluginError(f"Không cài được plugin: {getattr(exc, 'strerror', None) or exc}") from exc
        finally:
            if not done:
                _put_back(target, aside, before, existed)
            _sweep()
    return name


def _put_back(target: Path, aside: Path | None, state: dict, existed: bool) -> None:
    """An installation went wrong: the plugin that was there is there again."""
    try:
        if aside is not None:
            shutil.rmtree(target, ignore_errors=True)
            os.replace(aside, target)
        elif not existed:
            shutil.rmtree(target, ignore_errors=True)
        _save(state)
    except OSError:
        swallowed()


def remove(name: str) -> None:
    """The copy in the hub, its connections and their logins. The place it came from is not touched."""
    from .tools import mcp_oauth
    from .tools.mcp import editing
    folder = _folder(name)
    with _lock:
        aside = _set_aside(folder)
        try:
            with editing() as servers:
                gone = [servers.pop(k).get("url") for k in [k for k, v in servers.items() if v.get("plugin") == name]]
                left = {v.get("url") for v in servers.values()}
        except (OSError, ValueError) as exc:
            os.replace(aside, folder)
            raise PluginError(f"Không gỡ được plugin: {exc}") from exc
        for url in {*gone} - left - {None}:
            mcp_oauth.forget(url)
        _sweep(removed=name)
        state = _state()
        state["from"].pop(name, None)
        state["off_plugins"] = [p for p in state["off_plugins"] if p != name]
        _save(state)


def state() -> list[dict]:
    """The installed plugins, for the settings page."""
    kept = _state()
    return [{**_describe(plugins_dir() / name, name), "name": name, "on": name not in kept["off_plugins"], "source": kept["from"].get(name, "")}
            for name in installed()]
