"""The one gate for code the model wrote and you have not approved: a draft patch, a script that reproduces a bug.

Such code runs only in a container (sandbox.py): on a throw-away copy of the project, without network, without any
other file of this computer. When no container can be started it is NOT run at all; checks that only read it
(compileall, ruff, node --check) still are, and the approval page says what was not tried.

    with draft(project):            # everything the Code Agent starts in here is unapproved code
        execute(argv, cwd, …)       # container, or NOT_RUN and the reason

Every runner of the Code Agent starts its programs through ``execute`` (or ``boxed_process`` for commands.py), which
just runs them when no draft is being tried. ``HUB_SANDBOX=host`` takes the gate away.

The container needs the project's libraries. They are what the project imports or declares AND this computer already
has for it, in the same versions, installed once into a Docker volume of that project (``_prepare_python``); for Node
``npm ci`` of the project's own package-lock.json. The draft's own requirement files are never used for that.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import re
import subprocess
import threading
import time
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path

from ... import process
from ...memory.store import data_dir
from ...progress import report as progress
from . import sandbox

NOT_RUN = -7001                       # returncode of a program the gate did not start
PREPARE_SECONDS, PREPARE_AGAIN = 420, 600.0
OUT = "/hub/out"
KEPT_OUTPUT = 1_000_000               # characters of a check that never stops printing
_PYTHON = re.compile(r"^(?:python(?:\d(?:\.\d+)?)?w?|py)$")
_NODE = {"node", "npm", "npx"}
# The container lacks something this computer may have: says nothing about the code
_LACKS = re.compile(r"No module named '?([\w.]+)|(lib[\w.+-]+\.so[\w.]*): cannot open shared object|(No usable sandbox|no display name)")
_REQUIREMENT = re.compile(r"^\s*([A-Za-z0-9][\w.-]*)")


@dataclass
class Draft:
    project: Path                                   # the user's own folder: whose libraries the container gets
    why: str = ""                                   # why some of the code was not run ("" = all of it ran)
    skipped: list[str] = field(default_factory=list)
    libraries: dict[str, list[str]] = field(default_factory=dict)      # language → mounts, looked up once per draft

    def refuse(self, why: str, what: str = "") -> None:
        self.why = self.why or why
        if what:
            self.skipped.append(what)


@dataclass
class Done:
    returncode: int | None                          # None = stopped at the time limit, NOT_RUN = not started
    output: str = ""
    seconds: float = 0.0

    @property
    def not_run(self) -> bool:
        return self.returncode == NOT_RUN


_NOW: ContextVar[Draft | None] = ContextVar("hub_draft", default=None)


def on() -> bool:
    return sandbox.mode() != "host"


def drafting() -> Draft | None:
    return _NOW.get()


@contextlib.contextmanager
def draft(project: Path | str):
    """Code started inside this block was not approved by the user. A block in a block is the outer one."""
    outer = _NOW.get()
    if outer is not None or not on():
        yield outer or Draft(Path(project))
        return
    here = Draft(Path(project).resolve())
    token = _NOW.set(here)
    try:
        yield here
    finally:
        _NOW.reset(token)


def ready() -> tuple[bool, str]:
    """(unapproved code can be run, why not)."""
    return (True, "") if not on() else sandbox.ready()


def warm_up() -> None:
    """Open Docker in the background while the model is still writing the patch, so the trial run does not wait for it."""
    if sandbox.mode() != "docker" or sandbox._START.locked():
        return
    def work():
        with contextlib.suppress(BaseException):             # stopped by the user, no Docker: the trial run says so
            sandbox.ready()
    threading.Thread(target=work, name="hub-docker", daemon=True).start()


# --------------------------------------------------------------------------- what a program does
def _name(program: str) -> str:
    name = re.split(r"[\\/]", str(program))[-1].casefold()
    return re.sub(r"\.(?:exe|cmd|bat)$", "", name)


def reads_only(argv: list[str], cwd: Path | None = None) -> list[str] | None:
    """The argv to use when this check only READS the code (so it may run on this computer), else None.
    `-I`: without it `python -m compileall` would import a compileall.py lying in the project."""
    name, rest = _name(argv[0]), [str(a) for a in argv[1:]]
    if _PYTHON.match(name):
        options = 0
        while rest[options:options + 1] in (["-I"], ["-X"]):               # -X pycache_prefix=…
            options += 1 if rest[options] == "-I" else 2
        if rest[options:options + 1] == ["-m"] and rest[options + 1:options + 2] in (["compileall"], ["ruff"]):
            return [argv[0], *([] if "-I" in rest[:options] else ["-I"]), *rest]
        return None
    if name == "ruff" and rest[:1] == ["check"] and not any(a.startswith(("--fix", "--unsafe")) for a in rest):
        program = Path(argv[0])                             # ruff parses, it never imports; not one lying in the project
        return list(argv) if program.is_absolute() and not (cwd and _under(argv[0], Path(cwd).resolve())) else None
    if name == "node" and rest[:1] == ["--check"] and len(rest) == 2:
        return list(argv)
    if name == "node" and rest[:1] == ["node_modules/typescript/bin/tsc"] and "--noEmit" in rest \
            and cwd is not None and (Path(cwd) / rest[0]).is_file():       # the project's own compiler (linked copy)
        return list(argv)
    return None


def _in_box(argv: list[str], cwd: Path, out: Path | None) -> tuple[list[str], str, list[str]] | None:
    """(argv inside the container, "python" | "node", extra mounts); None = no container for this program."""
    mounts: list[str] = []

    def path(arg: str) -> str:
        p = Path(arg)
        if not p.is_absolute():
            return arg
        if out is not None and p == out:
            mounts.append(f"type=bind,source={out},target={OUT}")
            return OUT
        try:
            return f"{sandbox.WORKDIR}/{p.resolve().relative_to(cwd).as_posix()}"
        except ValueError:
            pass
        with contextlib.suppress(ValueError, OSError):       # a harness or a script the hub itself wrote
            p.resolve().relative_to(data_dir().resolve())
            if p.is_file():
                mounts.append(f"type=bind,source={p.resolve()},target=/hub/{p.name},readonly")
                return f"/hub/{p.name}"
        return arg

    name, rest = _name(argv[0]), [path(str(a)) for a in argv[1:]]
    if _PYTHON.match(name):
        return sandbox._python_in_box(rest), "python", mounts
    if name in _NODE:
        return [name, *rest], "node", mounts
    if name in sandbox.NODE_TOOLS or "node_modules" in re.split(r"[\\/]", str(argv[0])):
        return ["npx", "--no-install", name, *rest], "node", mounts
    return None


# --------------------------------------------------------------------------- running
def execute(argv: list[str], cwd: Path, timeout: float, env: dict[str, str], out: Path | None = None) -> Done:
    """Run a program and wait for it. OSError when it cannot be started (only outside a draft)."""
    now = drafting()
    safe = reads_only(argv, cwd) if now else None
    if now is None or safe:
        return run_here(safe or argv, cwd, timeout, env)
    return boxed_process(argv, Path(cwd), timeout, env, out)


def run_here(argv: list[str], cwd: Path, timeout: float, env: dict[str, str]) -> Done:
    # stderr after stdout: the callers read the end, and a program writing to a file prints its error before its text
    done = process.run(argv, cwd, timeout, env, merge=False)
    return Done(done.code, "" if done.code is None else (done.out + done.err).strip()[-KEPT_OUTPUT:], done.seconds)


def boxed_process(argv: list[str], cwd: Path, timeout: float, env: dict[str, str], out: Path | None = None) -> Done:
    """Run unapproved code in the container, or do not run it."""
    from .commands import run_process
    from .shadow import Shadow, ShadowError, inside

    now = drafting()
    what = " ".join([_name(argv[0]), *map(str, argv[1:3])])[:80]
    usable, why = ready()
    if not usable:
        now.refuse(why, what)
        return Done(NOT_RUN, why)
    cwd = Path(cwd).resolve()
    if not inside(cwd):                                   # never the user's folder: code in there could plant a git hook
        try:
            with Shadow(cwd, link=False) as copy:
                moved = [str(copy.root / Path(a).resolve().relative_to(cwd)) if _under(a, cwd) else a for a in argv[1:]]
                done = boxed_process([argv[0], *moved], copy.root, timeout, env, out)
                return Done(done.returncode, copy.clean_output(done.output), done.seconds)
        except ShadowError as exc:
            now.refuse(str(exc), what)
            return Done(NOT_RUN, str(exc))
    found = _in_box(argv, cwd, out)
    if found is None:
        why = f"sandbox chưa chạy được {_name(argv[0])}"
        now.refuse(why, what)
        return Done(NOT_RUN, why)
    command, language, mounts = found
    if language not in now.libraries:
        now.libraries[language] = _libraries(now.project, language)
    path = [sandbox.WORKDIR, *([f"{sandbox.WORKDIR}/src"] if (cwd / "src").is_dir() else [])]
    box = sandbox.container(cwd, _image(language), command, env, mounts=tuple([*mounts, *now.libraries[language]]),
                            variables={"PYTHONPATH": ":".join(path)} if language == "python" else None)
    code: int | None = None
    try:
        code, output, seconds = run_process(box.argv, cwd, timeout, env)
    except OSError as exc:
        now.refuse(f"không chạy được Docker ({type(exc).__name__})", what)
        return Done(NOT_RUN, now.why)
    finally:
        box.cleanup(timed_out=code is None)
    output = output.replace(f"{sandbox.WORKDIR}/", "").replace(sandbox.WORKDIR, ".")
    if code == 125:                                       # docker itself failed: no image, no disk, a mount refused
        why = "Docker không chạy được container: " + (output.splitlines() or [""])[-1][:160]
    elif code and (lack := _LACKS.search(output)) and not _of_project(lack.group(1), cwd):
        why = f"sandbox thiếu {'thư viện ' + (lack.group(1) or lack.group(2)) if lack.group(1) or lack.group(2) else 'màn hình'}"
    else:
        return Done(code, output, seconds)
    now.refuse(why, what)
    return Done(NOT_RUN, why, seconds)


def new_library(root: Path, why: str, request: str) -> str:
    """The library a draft could not run without, when neither the project nor the user ever spoke of it."""
    from ...project_files import iter_project_files
    from .commands import _imports
    from .tools import _pyproject_text

    found = re.search(r"thiếu thư viện ([\w.-]+)", why or "")
    name = found.group(1).split(".")[0].casefold() if found else ""
    if not name or name in request.casefold():
        return ""
    declared = _pyproject_text(root)
    for file in [*root.glob("requirements*.txt"), *root.glob("requirements/*.txt")]:
        with contextlib.suppress(OSError):
            declared += file.read_text(encoding="utf-8", errors="replace")
    used = any(name == i.split(".")[0].casefold() for path in iter_project_files(root, max_files=1000) if path.suffix == ".py" for i in _imports(path))
    return "" if used or name in declared.casefold() else name


def _under(arg: str, folder: Path) -> bool:
    try:
        return Path(arg).is_absolute() and Path(arg).resolve().is_relative_to(folder)
    except OSError:
        return False


def _of_project(module: str | None, root: Path) -> bool:
    top = (module or "").split(".")[0]
    return bool(top) and any((root / p).exists() for p in (top, f"{top}.py", f"src/{top}", f"src/{top}.py"))


def _image(language: str) -> str:
    return sandbox.python_image() if language == "python" else sandbox.node_image()


# --------------------------------------------------------------------------- the project's libraries in a volume
_PREPARED: dict[str, float] = {}                         # volume + key → when it failed (0 = it is there)

_HAVE = """import importlib.metadata as m, json, re, sys
want = json.loads(sys.argv[1])
bare = lambda n: re.sub(r"[-_.]+", "-", n).lower()
names = {bare(d.metadata["Name"]): d.version for d in m.distributions() if d.metadata["Name"]}
found = {bare(n) for n in want["declared"]} | {n for n in names if n.startswith("pytest")}
for module, dists in getattr(m, "packages_distributions", dict)().items():
    if module in want["imported"]:
        found |= {bare(d) for d in dists}
print(json.dumps(sorted(f"{n}=={names[n]}" for n in found if n in names)))"""

_INSTALL = """[ -f .venv/.hub-{key} ] && exit 0
[ -x .venv/bin/python ] || python -m venv .venv || exit 1
pip() {{ .venv/bin/python -m pip install -q --prefer-binary --disable-pip-version-check --root-user-action=ignore "$@" </dev/null; }}
pip -r /hub/want.txt || while read -r one; do pip "$one" || pip "${{one%%==*}}" || echo "no $one"; done < /hub/want.txt
.venv/bin/python -c "import pytest" || pip pytest || exit 1
rm -f .venv/.hub-*; touch .venv/.hub-{key}"""

_NPM = """[ -f node_modules/.hub-{key} ] && exit 0
cp /hub/npm/* . && (npm ci --no-audit --no-fund || npm install --no-audit --no-fund) || exit 1
rm -f node_modules/.hub-*; touch node_modules/.hub-{key}"""


def _libraries(project: Path, language: str) -> list[str]:
    """Mounts that give the container the project's libraries, read-only (installed first when they are not there)."""
    if language == "node":
        if not (project / "node_modules").is_dir() or not (project / "package.json").is_file():
            return []
        _prepare_node(project)
        return [f"type=volume,source={sandbox._volume(project, 'node')},target={sandbox.WORKDIR}/node_modules,readonly"]
    _prepare_python(project)
    return [f"type=volume,source={sandbox._volume(project, 'venv')},target={sandbox.WORKDIR}/.venv,readonly"]


def wanted(project: Path, python: str = "") -> list[str]:
    """`name==version` of what the project imports or declares and its Python on this computer has (pytest always)."""
    from ...project_files import iter_project_files
    from .commands import _imports
    from .tools import _clean_env, _pyproject_text, project_python

    imported, declared = set(), set()
    for number, path in enumerate(p for p in iter_project_files(project, max_files=3000) if p.suffix == ".py"):
        if number >= 400:
            break
        imported |= {name.split(".")[0] for name in _imports(path)}
    for file in [*project.glob("requirements*.txt"), *project.glob("requirements/*.txt")]:
        with contextlib.suppress(OSError):
            declared |= {m.group(1) for line in file.read_text(encoding="utf-8", errors="replace").splitlines()
                         if (m := _REQUIREMENT.match(line))}
    declared |= set(re.findall(r"""["']([A-Za-z0-9][\w.-]*)\s*(?:\[[\w, -]*\])?\s*(?:[<>=~!;][^"']*)?["']""", _pyproject_text(project)))
    want = json.dumps({"imported": sorted(imported), "declared": sorted(declared)[:300]})
    try:
        done = subprocess.run([project_python(project, python), "-I", "-c", _HAVE, want], capture_output=True, text=True,
                              timeout=60, env=_clean_env(), encoding="utf-8", errors="replace")
        have = [line for line in json.loads(done.stdout) if re.fullmatch(r"[\w.-]+==[\w.+!-]+", line)]
    except (OSError, ValueError, subprocess.SubprocessError):
        have = []
    return have if any(line.startswith("pytest==") for line in have) else ["pytest", *have]


def _prepare(volume: str, target: str, image: str, key: str, script: str, mounts: list[str], message: str) -> None:
    """Fill a volume once per `key`; a failure is not tried again for PREPARE_AGAIN seconds. The project is not in
    this container: it has network."""
    from .commands import _env, run_process

    known = _PREPARED.get(volume + key)
    if known == 0 or known and time.monotonic() - known < PREPARE_AGAIN:
        return
    folder = data_dir() / "code-agent" / "empty"
    folder.mkdir(parents=True, exist_ok=True)
    env = _env("install")
    progress(message)
    # as root of the container: a new volume belongs to it; the trial runs mount the volume read-only
    box = sandbox.container(folder, image, ["sh", "-c", script.format(key=key)], env, network=True, as_user=False,
                            mounts=(f"type=volume,source={volume},target={sandbox.WORKDIR}/{target}", *mounts))
    code: int | None = None
    try:
        code, _output, _seconds = run_process(box.argv, folder, PREPARE_SECONDS, env)
    except OSError:
        code = 1
    finally:
        box.cleanup(timed_out=code is None)
    _PREPARED[volume + key] = 0 if code == 0 else time.monotonic()


def _prepare_python(project: Path) -> None:
    want = "\n".join(wanted(project)) + "\n"
    image = _image("python")
    key = hashlib.sha1(f"{image}\n{want}".encode()).hexdigest()[:12]
    folder = data_dir() / "code-agent" / "want"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{key}.txt").write_text(want, encoding="utf-8", newline="\n")
    _prepare(sandbox._volume(project, "venv"), ".venv", image, key, _INSTALL,
             [f"type=bind,source={folder / f'{key}.txt'},target=/hub/want.txt,readonly"],
             "🐳 Chuẩn bị thư viện của dự án trong sandbox (chỉ lâu ở lần đầu)…")


def _prepare_node(project: Path) -> None:
    image = _image("node")
    files = [project / n for n in ("package.json", "package-lock.json", "npm-shrinkwrap.json", ".npmrc")
             if n != ".npmrc" and (project / n).is_file()]           # .npmrc may hold a token
    digest = hashlib.sha1(image.encode())
    for file in files:
        digest.update(file.read_bytes())
    _prepare(sandbox._volume(project, "node"), "node_modules", image, digest.hexdigest()[:12], _NPM,
             [f"type=bind,source={file.resolve()},target=/hub/npm/{file.name},readonly" for file in files],
             "🐳 Cài node_modules của dự án trong sandbox (chỉ lâu ở lần đầu)…")
