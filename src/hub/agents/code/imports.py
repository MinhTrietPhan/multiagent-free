"""Does the patch import something that does not exist? (0 requests, no code of the project is run)

A missing module used to be read as "a library that is not installed here, not the patch's fault", so a patch with
``from utlis import plus`` ended as "hoàn tất". Only the imports a patch ADDS are looked at, and only what cannot be
explained otherwise is an error:

* a relative import (``from .x import y``, ``require("./x")``) or a module of one of the project's own packages: the
  file has to be there;
* any other Python module that is neither in the project, nor in Python, nor installed for it, nor declared in its
  requirements, nor imported by its other files, nor a well-known library.

Imports guarded by ``try`` or ``TYPE_CHECKING`` are optional by design and are left alone.
"""
from __future__ import annotations

import ast
import difflib
import json
import os
import re
import sys
from pathlib import Path, PurePosixPath

from ... import process
from ...project_files import iter_project_files
from .checks import package_json

LABEL = "kiểm tra import mới"
MAX_FILES = 5000
_JS = (".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts", ".vue", ".svelte")
_JS_IMPORT = re.compile(r"""(?:\bfrom|\brequire\(|\bimport\(|\bimport)\s*["'](\.{1,2}/[^"'?#]+)""")
# written by a build step, or by the framework
_GENERATED = re.compile(r"(?:^|/)(?:dist|build|out|generated|gen|__generated__|\+types|\$types|\$\w+)(?:/|\.|$)|_pb2(?:_grpc)?$|\.generated\b", re.IGNORECASE)
_REQUIREMENT_FILE = re.compile(r"(?:^|/)(?:requirements[^/]*\.txt|requirements/[^/]+\.txt|pyproject\.toml|setup\.(?:py|cfg)|Pipfile|environment\.ya?ml)$")
_TOP = re.compile(r"^\s*(?:from\s+([\w.]+)\s+import\b|import\s+(.+))")
# Real libraries whose absence only means "not installed here" (import names)
KNOWN = set("""pygame numpy pandas matplotlib scipy sklearn seaborn requests httpx aiohttp flask fastapi uvicorn django starlette
jinja2 sqlalchemy alembic pydantic dotenv yaml toml tomli PIL cv2 bs4 lxml selenium playwright pytest hypothesis tqdm rich click typer
colorama torch torchvision tensorflow keras transformers openai anthropic google langchain langgraph telegram discord psycopg2 pymongo
redis celery boto3 paramiko cryptography jwt bcrypt passlib serial usb pyautogui pynput keyboard mouse pyperclip win32api win32gui
win32con pythoncom PyQt5 PyQt6 PySide2 PySide6 kivy arcade pyglet ursina panda3d wx customtkinter openpyxl xlsxwriter docx pptx
reportlab fitz pypdf PyPDF2 streamlit gradio plotly dash bokeh networkx sympy statsmodels nltk spacy gtts pyttsx3 speech_recognition
sounddevice pyaudio pydub moviepy imageio librosa websockets websocket socketio flask_cors flask_sqlalchemy flask_login werkzeug
markdown pygments psutil watchdog schedule apscheduler pytz dateutil babel faker freezegun setuptools pkg_resources mysql pymysql
""".split())


def missing_imports(root: Path, changes: list[dict], commands=(), python: str = "", project: Path | None = None) -> dict | None:
    """A failed check for imports of nothing, else None. ``root`` holds the patched files (perhaps a copy of ``project``)."""
    root, places = Path(root).resolve(), [Path(root).resolve()]
    if project is not None and Path(project).resolve() != root:
        places.append(Path(project).resolve())           # a copy leaves out private files: they exist all the same
    found = [line for change in changes if change["path"].endswith(_JS) for line in _js(change, places)]
    if any(c["path"].endswith(".py") for c in changes):
        found += _python(root, places, changes, [str(c) for c in commands], python)
    if not found:
        return None
    return {"cmd": LABEL, "ok": False, "skipped": False, "output": "\n".join(found[:12])}


def _added(change: dict) -> set[str]:
    return {line[1:].strip() for line in change.get("diff", "").splitlines() if line.startswith("+") and not line.startswith("+++ ")}


# --------------------------------------------------------------------------- JavaScript, TypeScript
def _js(change: dict, places: list[Path]) -> list[str]:
    added, lines, found, packages = _added(change), change["new_text"].split("\n"), [], _packages(change["path"], places)
    for number, line in enumerate(lines, 1):
        text = line.strip()
        if text not in added or text.startswith(("//", "*", "/*", "<!--")) or re.search(r"\btry\b", " ".join(lines[max(0, number - 3):number])):
            continue
        for spec in _JS_IMPORT.findall(line):
            if not _GENERATED.search(spec) and not _js_file(change["path"], spec, places):
                found.append(f"{change['path']}:{number}: import `{spec}`: không có file này trong dự án. Sửa đường dẫn, hoặc tạo file đó.")
        for spec in _JS_PACKAGE.findall(line) if packages is not None else []:
            name = "/".join(spec.split("/")[:2 if spec.startswith("@") else 1])
            if name in _NODE or ":" in name or name in packages or any((place / "node_modules" / name).is_dir() for place in places):
                continue
            plain = {re.sub(r"\W|_", "", p).casefold(): p for p in packages}
            near = plain.get(re.sub(r"\W|_", "", name).casefold(), "")
            found.append(f"{change['path']}:{number}: import `{spec}`: package `{name}` không có trong package.json. "
                         + (f"Tên đúng là `{near}`." if near else "Sửa tên, hoặc thêm nó vào dependencies."))
    return found


_JS_PACKAGE = re.compile(r"""(?:^\s*(?:import|export|\})[^"'`]*?|\brequire\(\s*)["']((?:@[a-z\d][\w.-]*/)?[A-Za-z][\w.-]*(?:/[^"']*)?)["']""")
_NODE = set("""assert async_hooks buffer child_process cluster console constants crypto dgram diagnostics_channel dns domain events fs http http2 https inspector
module net os path perf_hooks process punycode querystring readline repl stream string_decoder sys timers tls tty url util v8 vm wasi worker_threads zlib vscode electron bun""".split())


def _packages(rel: str, places: list[Path]) -> set[str] | None:
    """What the package.json next to this file names; None when it cannot be told (no such file, other names set up for folders)."""
    for place in places:
        folder = (place / rel).parent
        while folder == place or place in folder.parents:
            if (folder / "package.json").is_file():
                data = package_json(folder)
                config = "".join(p.read_text(encoding="utf-8", errors="replace") for p in folder.iterdir() if p.is_file() and re.search(r"config[\w.]*\.(?:json|[cm]?[jt]s)$", p.name))
                if not data or "workspaces" in data or re.search(r"alias|\bpaths\b|baseUrl|moduleNameMapper|externals", config):
                    return None
                return {str(data.get("name", ""))} | {n for key, value in data.items() if key.endswith("ependencies") and isinstance(value, dict) for n in value}
            folder = folder.parent
    return None


_JSX = re.compile(r"</[A-Za-z>]|/>")
_REACT_IN_SCOPE = re.compile(r"^\s*import\s+(?:\*\s+as\s+)?React\b|@jsxImportSource|@jsxRuntime\s+automatic", re.MULTILINE)
_JSX_READY = re.compile(r"plugin-react|preact|jsxInject|jsx[\"']?\s*:\s*[\"'](?:automatic|react-jsx)")


def jsx_without_react(root: Path, changes: list[dict]) -> dict | None:
    """Vite before 8 turns <App/> into React.createElement when no plugin says otherwise. The build is green and the page stays
    white: "React is not defined"."""
    data = package_json(root)
    uses = {**(data.get("dependencies") or {}), **(data.get("devDependencies") or {})}
    vite = re.search(r"\d+", str(uses.get("vite", "")))
    if "react" not in uses or not vite or int(vite.group()) >= 8 or any("--config" in str(s) or " -c " in str(s) for s in (data.get("scripts") or {}).values()):
        return None
    settings = [p for p in Path(root).iterdir() if p.is_file() and re.match(r"(?:vite\.config\.\w+|[tj]sconfig[\w.]*\.json)$", p.name)]
    if any(_JSX_READY.search(p.read_text(encoding="utf-8", errors="replace")) for p in settings):
        return None
    bad = [c["path"] for c in changes if c["path"].endswith((".jsx", ".tsx")) and _JSX.search(c["new_text"]) and not _REACT_IN_SCOPE.search(c["new_text"])]
    return {"cmd": "kiểm tra JSX có React", "ok": False, "skipped": False,
            "output": "\n".join(f"{path}:1: dùng JSX nhưng không import React" for path in bad[:6]) + "\nDự án dùng JSX nhưng Vite chưa bật @vitejs/plugin-react. Build vẫn qua nhưng mở lên là trang trắng: "
                      "«React is not defined». Thêm `import React from 'react'` vào các file đó, hoặc tạo vite.config.js có `plugins: [react()]`."} if bad else None


def _js_file(rel: str, spec: str, places: list[Path]) -> bool:
    target = os.path.normpath(os.path.join(os.path.dirname(rel), spec)).replace("\\", "/")
    if target.startswith("../"):
        return True                                       # outside the project: not ours to judge
    bare = re.sub(r"\.(?:js|jsx|mjs|cjs)$", "", target)    # TypeScript writes "./x.js" for x.ts
    names = [target, *(b + e for b in {target, bare} for e in (*_JS, ".d.ts", ".json", ".css", ".node"))]
    names += [f"{target}/index{e}" for e in (*_JS, ".d.ts", ".json")] + [f"{target}/package.json"]
    return any((place / name).is_file() for place in places for name in names)


# --------------------------------------------------------------------------- Python
def _imports(text: str) -> list[tuple[int, int, str]]:
    """(line, level, module) of the imports that must work when the file is loaded or the function is called."""
    found = []

    def optional(node) -> bool:
        if isinstance(node, ast.Try):
            return any(h.type is None or re.search(r"ImportError|ModuleNotFoundError|Exception", ast.unparse(h.type)) for h in node.handlers)
        return isinstance(node, ast.If) and "TYPE_CHECKING" in ast.unparse(node.test)

    def walk(node) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.Import):
                found.extend((child.lineno, 0, alias.name) for alias in child.names)
            elif isinstance(child, ast.ImportFrom):
                if child.module:                          # "from . import x": x may be a name inside __init__.py
                    found.append((child.lineno, child.level, child.module))
            elif not optional(child):
                walk(child)
    try:
        walk(ast.parse(text))
    except (SyntaxError, ValueError):
        return []
    return found


def _is_module(base: Path, module: str) -> bool:
    target = base.joinpath(*module.split("."))
    if target.is_dir():
        return True
    try:
        return target.parent.is_dir() and any(p.name.split(".")[0] == target.name and p.suffix in {".py", ".pyi", ".pyd", ".so", ".pyx"}
                                              for p in target.parent.iterdir())
    except OSError:
        return True


def _python(root: Path, places: list[Path], changes: list[dict], commands: list[str], python: str) -> list[str]:
    before = set()                                        # lines the patch moved or edited: imported there already
    wanted: list[tuple[str, int, int, str]] = []
    for change in changes:
        if not change["path"].endswith(".py"):
            continue
        for line in change.get("diff", "").splitlines():
            if line.startswith("-") and not line.startswith("--- ") and (m := _TOP.match(line[1:])):
                before |= {name.split()[0] for name in (m.group(1) or m.group(2)).split(",") if name.split()}
        added, lines = _added(change), change["new_text"].split("\n")
        wanted += [(change["path"], line, level, module) for line, level, module in _imports(change["new_text"])
                   if lines[line - 1].strip() in added]
    found, unknown = [], []
    owned: dict[str, list[Path]] | None = None
    for rel, line, level, module in wanted:
        top = module.split(".")[0]
        if level:
            folder = PurePosixPath(rel).parent
            for _ in range(level - 1):
                folder = folder.parent
            if not any(_is_module(place / folder, module) for place in places) and not _GENERATED.search(module):
                found.append(f"{rel}:{line}: import `{'.' * level}{module}`: không có file này trong dự án.")
            continue
        if top in sys.stdlib_module_names or top.startswith("_") or module in before or _GENERATED.search(module):
            continue
        if owned is None:
            owned = _owned(places, changes)
            if owned is None:                             # too large to know every file: say nothing
                return found
        if any(_is_module(base, module) for base in owned.get(top, [])):
            continue
        # "telegram" may be a folder deep in the project and a library: only one that is imported by that name counts
        at = {p for place in places for p in (place, place / "src", place / PurePosixPath(rel).parent)}
        if top not in KNOWN and at & set(owned.get(top, [])):
            if not _installed({top}, places[-1], python):
                found.append(f"{rel}:{line}: import `{module}`: dự án có `{top}` nhưng không có module này.")
        elif top not in KNOWN:
            unknown.append((rel, line, top))
    if unknown:
        found += _unknown(root, places, changes, commands, python, unknown, owned or {})
    return found


def _owned(places: list[Path], changes: list[dict]) -> dict[str, list[Path]] | None:
    """Every name the project's own files can be imported by (a script imports the files next to it) → the folders it is in."""
    owned: dict[str, list[Path]] = {}
    for place in places:
        for number, path in enumerate(iter_project_files(place, max_files=MAX_FILES), 1):
            if number >= MAX_FILES:
                return None
            if path.suffix in {".py", ".pyi", ".pyd", ".so", ".pyx"}:
                bases = owned.setdefault(path.name.split(".")[0], [])
                if path.parent not in bases:
                    bases.append(path.parent)
                for folder in path.relative_to(place).parents:
                    if folder.name:
                        bases = owned.setdefault(folder.name, [])
                        if (place / folder).parent not in bases:
                            bases.append((place / folder).parent)
        for change in changes:                            # a folder the listing leaves out (vendor/, build/)
            for folder in [place, *(place / p for p in PurePosixPath(change["path"]).parents)]:
                try:
                    for p in folder.iterdir():
                        if p.is_dir() or p.suffix == ".py":
                            owned.setdefault(p.name.split(".")[0], []).append(folder)
                except OSError:
                    continue
    return owned


def _unknown(root: Path, places: list[Path], changes: list[dict], commands: list[str], python: str,
             unknown: list[tuple[str, int, str]], owned: dict) -> list[str]:
    installs = " ".join(c for c in commands if re.search(r"\b(?:pip|uv|poetry|conda)\b.*\b(?:install|add)\b", c) and " -r " not in f"{c} ")
    declares = "\n".join(line for c in changes if _REQUIREMENT_FILE.search(c["path"]) for line in _added(c))
    if installs or re.search(r"[A-Za-z]", declares):       # a package may be called otherwise (opencv-python → cv2): believed
        return []
    names = {top for _, _, top in unknown}
    declared = _bare(_declared(places[-1]))
    names -= {top for top in names if _bare(top) in declared}
    mine = {c["path"] for c in changes}
    for path in iter_project_files(places[-1], max_files=MAX_FILES):
        if not names:
            return []
        if path.suffix == ".py" and path.relative_to(places[-1]).as_posix() not in mine:
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            names -= {top for top in names if re.search(rf"^\s*(?:from|import)\s+{re.escape(top)}\b", text, re.MULTILINE)}
    names -= _installed(names, places[-1], python)
    found = []
    for rel, line, top in unknown:
        if top in names:
            near = difflib.get_close_matches(top, list(owned), 1, 0.7)
            found.append(f"{rel}:{line}: import `{top}`: dự án không có file này, Python của dự án chưa cài và requirements.txt/"
                         "pyproject.toml không khai báo. " + (f"Có phải là `{near[0]}`? " if near else "")
                         + "Nếu là thư viện thật thì thêm vào requirements.txt; nếu là file của dự án thì tạo file đó.")
    return found


def _bare(text: str) -> str:
    return re.sub(r"[-_.]+", "", text).casefold()


def _declared(project: Path) -> str:
    texts = []
    for pattern in ("requirements*.txt", "requirements/*.txt", "pyproject.toml", "setup.py", "setup.cfg", "Pipfile", "environment.y*ml"):
        for file in project.glob(pattern):
            try:
                texts.append(file.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                continue
    return "\n".join(texts)


def _installed(names: set[str], project: Path, python: str) -> set[str]:
    """Which of them the project's Python has. When it cannot be asked: all of them (no claim)."""
    from .tools import _clean_env, project_python
    if not names:
        return set()
    code = ("import importlib.util as u, json, sys\n"
            "print(json.dumps([n for n in json.loads(sys.argv[1]) if u.find_spec(n) is not None]))")
    try:
        done = process.run([project_python(project, python), "-I", "-c", code, json.dumps(sorted(names))], project, 20, _clean_env(), merge=False)
        return set(json.loads(done.out)) if done.code == 0 else set(names)
    except (OSError, ValueError):
        return set(names)
