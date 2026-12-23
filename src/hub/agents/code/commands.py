"""Commands the Code Agent may run after a patch, Claude-Code style: classify, ask when needed, run, report.

Three tiers, decided by Python (never by the model):

* ``auto`` — run without asking:
  - checks and tests with the project's own, already installed tools: pytest, ``tsc``/``eslint``/``vitest``/
    ``jest`` from ``node_modules`` (also written as ``npx …``), ``npm test`` / ``npm run build|lint|test|
    typecheck`` when that script exists, ``go build|vet|test``, ``cargo check|build|test|clippy``,
    ``dotnet build|test``, ``node --check``;
  - a *smoke run* of a program inside the project (``python main.py``, ``python -m pkg``, ``node app.js``,
    ``go run .``, ``cargo run``, ``dotnet run``). A smoke run is bounded: a few seconds (longer for compiled
    languages), no console window, no stdin, dummy SDL/matplotlib backends. Still running at the deadline
    without a traceback counts as "starts fine" (games and servers never exit by themselves).
* ``ask`` — needs an explicit yes from the user, command by command:
  - installs: venv, ``pip install`` (always into the project's own ``.venv``, never into the hub's Python),
    ``npm|pnpm|yarn|bun install``, ``go get|mod tidy``, ``cargo add|fetch``, ``dotnet restore|add``;
  - other package-manager scripts (``npm start``, ``npm run dev``…), ``npx`` of a package that is not
    installed (it would be downloaded), ``mvn``/``gradle``/``make``, ``git init``;
  - any other program: an unfamiliar command is shown to the user instead of being refused.
* ``deny`` — never: shell syntax (``&& | ; > <``), absolute paths or ``..``, inline code (``python -c``,
  ``node -e``, ``bash -c``), shells, deleting files, system/network tools (``rm``, ``del``, ``curl``,
  ``ssh``, ``reg``…), and git beyond ``init`` (branches, commits and PRs go through ``/git``).

Commands are split with shlex and started without a shell, always with ``cwd`` = the project root and an
environment stripped of secrets. Output is read from a temporary file (not a pipe) so a grandchild that
keeps the handle open can never hang the agent; on timeout the whole process tree is killed.
"""
from __future__ import annotations

import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from ... import cancel
from .checks import NPM_PLACEHOLDER, npm_scripts, package_json
from .effects import compiler_effects, script_changes, tool_changes
from .security import is_allowed_command

SMOKE_SECONDS = 8
NPM_SMOKE_SECONDS = 20
COMPILED_SMOKE_SECONDS = {"go": 40, "cargo": 120, "dotnet": 60}   # the first run compiles
OUTPUT_CAP = 4000
MAX_COMMANDS = 6
AUTO, ASK, DENY = "auto", "ask", "deny"
_SHELL_CHARS = re.compile(r"&&|\|\||[|;<>`]|\$\(")
_PYTHON = {"python", "python3", "py", "python.exe", "python3.exe"}
_PIP = {"pip", "pip3", "pip.exe"}
_PKG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-\[\],<>=!~]*$")
_ARG = re.compile(r"^[\w.,=+/@-]+$")
_GENERIC_ARG = re.compile(r"^[\w.,=+/@:^~-]+$")          # no % (cmd.exe expands it), no quotes or spaces
_SCRIPT = re.compile(r"^[\w:.-]+$")
PACKAGE_MANAGERS = {"npm", "pnpm", "yarn", "bun"}
CHECK_SCRIPTS = {"build", "lint", "test", "typecheck", "type-check", "check", "tsc", "compile"}
NODE_TOOLS = {"tsc", "eslint", "vitest", "jest", "prettier", "mocha"}
# Always refused, even with a yes: shells/inline code, deleting, system administration, network transfer.
BLOCKED_PROGRAMS = {
    "cmd", "powershell", "pwsh", "bash", "sh", "zsh", "fish", "wsl", "rm", "rmdir", "rd", "del", "erase", "format",
    "shutdown", "reboot", "halt", "mkfs", "dd", "sudo", "su", "runas", "doas", "reg", "regedit", "diskpart",
    "bcdedit", "cipher", "takeown", "icacls", "chmod", "chown", "kill", "killall", "pkill", "taskkill", "sc", "net",
    "netsh", "schtasks", "crontab", "curl", "wget", "ssh", "scp", "sftp", "ftp", "nc", "ncat", "telnet", "mklink",
    "attrib", "setx", "certutil", "bitsadmin", "mshta", "rundll32", "regsvr32", "wmic", "cscript", "wscript",
    "eval", "exec", "xargs", "env", "start", "explorer", "open", "xdg-open", "osascript",
}
_SECRET_ENV = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL|CALENDAR_ICS", re.IGNORECASE)
# Programs that should keep running until closed: exiting by themselves within the smoke window is a failure.
_GUI = ("pygame", "tkinter", "turtle", "PyQt5", "PyQt6", "PySide2", "PySide6", "kivy", "arcade", "pyglet", "ursina",
        "panda3d", "wx")
_SERVER = ("flask", "fastapi", "uvicorn", "django", "aiohttp", "tornado", "gradio", "streamlit", "socketserver",
           "http.server", "websockets")
# Safe to start without a screen (SDL dummy, Qt offscreen) or without a window at all: run automatically.
_HEADLESS = ("pygame", "PyQt5", "PyQt6", "PySide2", "PySide6", *_SERVER)
_IMPORT = re.compile(r"^\s*(?:import|from)\s+([\w.]+)", re.MULTILINE)
ENTRY_NAMES = {"main.py", "app.py", "game.py", "run.py", "server.py", "__main__.py"}
_TRACEBACK = re.compile(r"Traceback \(most recent call last\)|^\w*Error: |^\s+at .+\(.+:\d+:\d+\)", re.MULTILINE)


@dataclass
class Command:
    text: str                  # as the model wrote it (shown to the user)
    tier: str                  # auto | ask | deny
    kind: str = ""             # check | smoke | venv | install | npm | git
    reason: str = ""           # why it is denied / what it does
    timeout: int = 0           # 0 = settings.command_timeout
    parts: list[str] = field(default_factory=list)   # normalised argv WITHOUT the interpreter (resolved at run time)
    program: str = ""          # other programs: name looked up on PATH (or local tool) at run time


def _safe_rel(arg: str) -> bool:
    if not arg or arg.startswith(("-", "/", "\\", "~")) or ":" in arg:
        return False
    return ".." not in re.split(r"[\\/]", arg)


def _deny(text: str, reason: str) -> Command:
    return Command(text, DENY, reason=reason)


def _python_command(text: str, args: list[str], root: Path) -> Command:
    if not args:
        return _deny(text, "thiếu tham số cho python")
    if args[0] == "-c":
        return _deny(text, "không chạy code inline (python -c); hãy ghi vào file rồi chạy file đó")
    if args[:2] == ["-m", "venv"]:
        if len(args) == 3 and args[2] in {".venv", "venv"}:
            return Command(text, ASK, "venv", "tạo môi trường ảo riêng cho dự án", parts=["-m", "venv", args[2]])
        return _deny(text, "chỉ cho tạo venv tên .venv hoặc venv trong dự án")
    if args[:2] == ["-m", "pip"]:
        return _pip_command(text, args[2:])
    if args[:1] == ["-m"] and len(args) >= 2 and args[1] in {"pytest", "compileall", "ruff"}:
        if args[1] == "pytest":
            files = [a for a in args[2:] if not a.startswith("-")]
            if all(f.endswith(".py") and _safe_rel(f) for f in files):
                return Command(text, AUTO, "check", "chạy test", parts=["-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", *files])
        return _deny(text, "chỉ chạy pytest với file test trong dự án (compileall/ruff do Python tự chạy)")
    if args[0] == "-m" and len(args) >= 2:
        module = args[1]
        top = module.split(".")[0]
        local = any((root / p).exists() for p in (top, f"{top}.py", f"src/{top}", f"src/{top}.py"))
        if not re.fullmatch(r"[\w.]+", module) or not all(_ARG.match(a) and _safe_rel(a) or a.startswith("--") and _ARG.match(a)
                                                         for a in args[2:]):
            return _deny(text, "tham số không hợp lệ")
        if local:
            return Command(text, AUTO, "smoke", "chạy thử module của dự án", SMOKE_SECONDS, parts=args)
        return _deny(text, f"`python -m {module}` không phải module của dự án")
    script = args[0].replace("\\", "/")
    if not script.endswith(".py") or not _safe_rel(script):
        return _deny(text, "chỉ chạy file .py nằm trong dự án (đường dẫn tương đối)")
    for arg in args[1:]:
        if not _ARG.match(arg) or ".." in arg or (not arg.startswith("-") and arg.startswith(("/", "\\"))):
            return _deny(text, f"tham số không hợp lệ: {arg}")
    return Command(text, AUTO, "smoke", "chạy thử chương trình", SMOKE_SECONDS, parts=[script, *args[1:]])


def _pip_command(text: str, args: list[str]) -> Command:
    if not args or args[0] != "install":
        return _deny(text, "chỉ cho `pip install`")
    rest, i = args[1:], 0
    clean: list[str] = []
    while i < len(rest):
        arg = rest[i]
        if arg in {"-r", "--requirement"} and i + 1 < len(rest) and _safe_rel(rest[i + 1].replace("\\", "/")):
            clean += ["-r", rest[i + 1].replace("\\", "/")]
            i += 2
            continue
        if arg in {"-U", "--upgrade", "-q", "--quiet"}:
            clean.append(arg)
        elif arg in {"-e", "--editable"} and i + 1 < len(rest) and rest[i + 1] == ".":
            clean += ["-e", "."]
            i += 1
        elif not arg.startswith("-") and _PKG.match(arg):
            clean.append(arg)
        else:
            return _deny(text, f"tham số pip không được phép: {arg}")
        i += 1
    if not clean:
        return _deny(text, "pip install thiếu gói hoặc -r requirements.txt")
    return Command(text, ASK, "install", "cài thư viện vào .venv của dự án", parts=["-m", "pip", "install", *clean])


def classify_command(text: str, root: Path) -> Command:
    raw = " ".join(str(text or "").split())
    if not raw:
        return _deny(raw, "lệnh rỗng")
    if _SHELL_CHARS.search(raw):
        return _deny(raw, "không dùng cú pháp shell (&&, |, ;, >, <); mỗi lệnh một dòng")
    try:
        argv = shlex.split(raw.replace("\\", "/"), posix=True)
    except ValueError:
        return _deny(raw, "không tách được lệnh")
    if any(re.match(r"^[A-Za-z]:", a) or a.startswith("~") for a in argv):
        return _deny(raw, "không dùng đường dẫn tuyệt đối")
    prog = argv[0].casefold()
    name = prog.rsplit("/", 1)[-1]
    root = Path(root)
    if name in _PYTHON or re.fullmatch(r"\.?venv/(scripts|bin)/python(3)?(\.exe)?", prog):
        return _python_command(raw, argv[1:], root)
    if name in _PIP or re.fullmatch(r"\.?venv/(scripts|bin)/pip(3)?(\.exe)?", prog):
        return _pip_command(raw, argv[1:])
    if name in {"pytest", "pytest.exe"}:               # the same thing as `python -m pytest`, which runs without asking
        tests = _python_command(raw, ["-m", "pytest", *argv[1:]], root)
        if tests.tier == AUTO:
            return tests
    if name in {"node", "node.exe"}:
        return _node_command(raw, argv[1:], root)
    tool = name.removesuffix(".cmd").removesuffix(".exe")
    if tool in PACKAGE_MANAGERS:
        return _package_manager_command(raw, tool, argv[1:], root)
    if tool in {"npx", "pnpx", "bunx"}:
        return _npx_command(raw, argv[1:], root)
    if tool in NODE_TOOLS:
        return _npx_command(raw, [tool, *argv[1:]], root)
    if name == "git":
        if argv[1:] == ["init"]:
            return Command(raw, ASK, "git", "khởi tạo git repo", parts=["init"])
        return _deny(raw, "git ngoài `git init` không chạy ở đây: tạo nhánh/commit/push/PR bằng lệnh /git (có bước duyệt)")
    if tool in {"go", "cargo", "dotnet"}:
        return _compiled_command(raw, tool, argv[1:])
    return _other_command(raw, argv, root)


def _args_ok(args: list[str]) -> str:
    """'' when every argument is plain (relative paths, flags, names); otherwise the offending one."""
    for arg in args:
        if (not _GENERIC_ARG.match(arg) or ".." in re.split(r"[\\/]", arg) or arg.startswith(("/", "~"))
                or re.search(r"[A-Za-z]:[\\/]|://|=[/~]", arg)):       # absolute paths and URLs, also after `=`
            return arg
    return ""


def _node_command(raw: str, args: list[str], root: Path) -> Command:
    if args[:1] in (["-e"], ["--eval"], ["-p"], ["--print"]):
        return _deny(raw, "không chạy code inline (node -e); hãy ghi vào file rồi chạy file đó")
    if args[:1] == ["--check"] and len(args) == 2 and _safe_rel(args[1]) and args[1].endswith((".js", ".mjs", ".cjs")):
        return Command(raw, AUTO, "check", "kiểm tra cú pháp", parts=args, program="node")
    if args[:1] == ["--test"] and all(_safe_rel(a) and _ARG.match(a) for a in args[1:]):
        return Command(raw, AUTO, "check", "chạy test node", parts=args, program="node")
    script = args[0].replace("\\", "/") if args else ""
    if script.endswith((".js", ".mjs", ".cjs")) and _safe_rel(script) and all(_ARG.match(a) for a in args[1:]):
        package = re.search(r"(?:^|/)node_modules/((?:@[^/]+/)?[^/]+)/", script.casefold())
        tool = {"typescript": "tsc"}.get(package.group(1), package.group(1)) if package else ""
        if package and (why := tool_changes(tool, args[1:], root)):          # npx eslint --fix, said another way
            return Command(raw, ASK, "check", why, parts=args, program="node")
        return Command(raw, AUTO, "smoke", "chạy thử chương trình", SMOKE_SECONDS, parts=args)
    return _deny(raw, "chỉ chạy file .js trong dự án (hoặc node --check / node --test)")


def _package_manager_command(raw: str, pm: str, args: list[str], root: Path) -> Command:
    sub = args[:1]
    scripts = npm_scripts(root)
    if bad := _args_ok(args):
        return _deny(raw, f"tham số không hợp lệ: {bad}")
    if not sub or sub[0] in {"install", "i", "ci", "add"}:
        if all(_PKG.match(a) or a.startswith("-") for a in args[1:]):
            return Command(raw, ASK, "npm", f"cài package {pm} vào node_modules của dự án", parts=args or ["install"],
                           program=pm)
        return _deny(raw, f"tham số {pm} install không hợp lệ")
    script = ""
    if sub == ["test"] or (sub[0] not in {"run", "run-script", "exec", "dlx", "x"} and sub[0] in scripts and pm != "npm"):
        script = "test" if sub == ["test"] else sub[0]          # `pnpm build` / `yarn lint` run the script
    elif sub[0] in {"run", "run-script"} and len(args) >= 2 and _SCRIPT.match(args[1]):
        script = args[1]
    elif sub == ["start"]:
        script = "start"
    if not script:
        return Command(raw, ASK, "other", f"lệnh {pm} khác", parts=args, program=pm)
    if script not in scripts:
        # classified BEFORE the patch is applied: a package.json the patch creates is not there yet
        return Command(raw, ASK, "npm", f"chạy script {script}", NPM_SMOKE_SECONDS, parts=args, program=pm)
    if script == "test" and NPM_PLACEHOLDER in scripts.get("test", ""):
        return _deny(raw, "script test của package.json chỉ là mẫu mặc định (chưa có test)")
    if script in CHECK_SCRIPTS and (why := script_changes(scripts, script, args[1:] if args[0] == script else args[2:])):
        return Command(raw, ASK, "check", why, parts=args, program=pm)
    if script in CHECK_SCRIPTS and "--watch" not in scripts.get(script, ""):
        return Command(raw, AUTO, "check", f"chạy script {script} của dự án", parts=args, program=pm)
    return Command(raw, ASK, "npm", f"chạy script {script} (chạy thử có giới hạn)", NPM_SMOKE_SECONDS, parts=args,
                   program=pm)


def _npx_command(raw: str, args: list[str], root: Path) -> Command:
    if not args or (bad := _args_ok(args)):
        return _deny(raw, f"tham số không hợp lệ: {bad if args else '(trống)'}")
    tool = args[0]
    local = _local_bin(Path(root), tool)
    changes = tool_changes(tool, args[1:], root) if tool in NODE_TOOLS else ""
    if local and tool in NODE_TOOLS and not changes and (tool != "prettier" or "--check" in args):
        if tool in {"vitest", "jest"} and "--watch" in args:
            return _deny(raw, f"{tool} --watch không bao giờ dừng; bỏ --watch")
        return Command(raw, AUTO, "check", f"chạy {tool} của dự án", parts=args[1:], program=tool)
    why = "tải và chạy package từ npm" if not local else changes or f"chạy {tool} của dự án"
    return Command(raw, ASK, "other", why, parts=args, program="npx")


def _compiled_command(raw: str, tool: str, args: list[str]) -> Command:
    if bad := _args_ok(args):
        return _deny(raw, f"tham số không hợp lệ: {bad}")
    sub = args[0] if args else ""
    checks = {"go": {"build", "vet", "test"}, "cargo": {"check", "build", "test", "clippy"},
              "dotnet": {"build", "test"}}[tool]
    installs = {"go": {"get", "install", "mod"}, "cargo": {"add", "fetch", "update", "install"},
                "dotnet": {"restore", "add", "tool"}}[tool]
    if (sub in checks or sub == "run") and (why := compiler_effects(tool, args)):
        return Command(raw, ASK, "check" if sub in checks else "smoke", why, 0 if sub in checks else COMPILED_SMOKE_SECONDS[tool],
                       parts=args, program=tool)
    if sub in checks:
        return Command(raw, AUTO, "check", f"{tool} {sub}", parts=args, program=tool)
    if sub == "run":
        return Command(raw, AUTO, "smoke", "chạy thử chương trình", COMPILED_SMOKE_SECONDS[tool], parts=args,
                       program=tool)
    if sub in installs:
        return Command(raw, ASK, "install", f"tải/cài thư viện ({tool} {sub})", parts=args, program=tool)
    return Command(raw, ASK, "other", f"lệnh {tool} khác", parts=args, program=tool)


def _other_command(raw: str, argv: list[str], root: Path) -> Command:
    prog = argv[0].replace("\\", "/")
    base = prog.rsplit("/", 1)[-1].casefold().removesuffix(".exe").removesuffix(".cmd").removesuffix(".bat")
    if base in BLOCKED_PROGRAMS or base.removesuffix(".ps1") != base or base.endswith(".sh") and "/" not in prog:
        return _deny(raw, f"`{argv[0]}` không được phép (shell, xoá file, hệ thống hoặc mạng)")
    if "/" in prog and not _safe_rel(prog):
        return _deny(raw, "chương trình phải nằm trong dự án (đường dẫn tương đối)")
    if bad := _args_ok(argv[1:]):
        return _deny(raw, f"tham số không hợp lệ: {bad}")
    known = {"mvn": "Maven (có thể tải thư viện)", "gradle": "Gradle (có thể tải thư viện)",
             "gradlew": "Gradle wrapper (có thể tải thư viện)", "mvnw": "Maven wrapper (có thể tải thư viện)",
             "make": "chạy Makefile của dự án", "docker": "chạy Docker"}
    reason = known.get(base, "lệnh lạ, chạy trong thư mục dự án")
    return Command(raw, ASK, "other", reason, parts=argv[1:], program=prog)


def _local_bin(root: Path, tool: str) -> Path | None:
    for name in (tool, f"{tool}.cmd"):
        path = Path(root) / "node_modules" / ".bin" / name
        if path.is_file():
            return path
    return None


def classify_all(commands: list[str], root: Path) -> list[Command]:
    """Classify the model's commands; a pip install without a project venv gets `python -m venv .venv` first."""
    items = [classify_command(c, root) for c in list(commands or [])[:MAX_COMMANDS] if str(c).strip()]
    first_pip = next((i for i, c in enumerate(items) if c.kind == "install"), None)
    if first_pip is not None and venv_python(Path(root)) is None and not any(c.kind == "venv" for c in items[:first_pip]):
        items.insert(first_pip, classify_command("python -m venv .venv", root))
    return items


def to_dicts(commands: list[Command]) -> list[dict]:
    return [asdict(c) for c in commands]


def from_dicts(items: list[dict]) -> list[Command]:
    return [Command(**item) for item in items or []]


def venv_python(root: Path) -> Path | None:
    for candidate in (".venv/Scripts/python.exe", ".venv/bin/python", "venv/Scripts/python.exe", "venv/bin/python"):
        path = Path(root) / candidate
        if path.is_file():
            return path
    return None


def _base_python() -> str:
    """Interpreter used to CREATE a venv (the hub's own Python is fine for that, never for installing)."""
    return sys.executable


def _env(kind: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not _SECRET_ENV.search(k)}
    env.update({"PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1",
                "PIP_DISABLE_PIP_VERSION_CHECK": "1", "PIP_NO_INPUT": "1", "npm_config_yes": "true",
                "PYGAME_HIDE_SUPPORT_PROMPT": "1"})
    if kind != "venv":
        env["CI"] = "1"              # test runners never start in watch mode, tools never prompt
    if kind == "smoke" or kind == "npm":
        env.update({"SDL_VIDEODRIVER": "dummy", "SDL_AUDIODRIVER": "dummy", "MPLBACKEND": "Agg",
                    "QT_QPA_PLATFORM": "offscreen"})
    return env


def argv_for(command: Command, root: Path, python: str = "") -> tuple[list[str] | None, str]:
    """The real argv, decided at run time (a venv created by an earlier command is picked up)."""
    root = Path(root)
    if command.program:                  # go/cargo/dotnet/npm/tsc/... and approved unfamiliar programs
        exe, why = resolve_program(command.program, root)
        return ([exe, *command.parts], "") if exe else (None, why)
    venv = venv_python(root)
    if command.kind == "venv":
        return [_base_python(), *command.parts], ""
    if command.kind == "install":
        if venv is None:
            return None, "dự án chưa có .venv — không cài vào môi trường Python của hub (thêm lệnh `python -m venv .venv` trước)"
        return [str(venv), *command.parts], ""
    if command.kind in {"smoke", "check"} and command.parts and not command.parts[0].endswith((".js", ".mjs", ".cjs")):
        py = python if python and Path(python).is_file() else str(venv or sys.executable)
        argv = [py, *command.parts]
        if command.kind == "check" and not is_allowed_command(argv, py):
            return None, "lệnh không nằm trong allowlist"
        return argv, ""
    if command.kind == "smoke":
        node = shutil.which("node")
        return ([node, *command.parts], "") if node else (None, "máy chưa cài Node.js")
    if command.kind == "npm":
        npm = shutil.which("npm")
        return ([npm, *command.parts], "") if npm else (None, "máy chưa cài npm")
    if command.kind == "git":
        git = shutil.which("git")
        return ([git, *command.parts], "") if git else (None, "máy chưa cài git")
    return None, command.reason or "không chạy được"


def resolve_program(program: str, root: Path) -> tuple[str | None, str]:
    """Executable for a command's program: a project-local tool first, then PATH. Never outside the project
    for a relative path."""
    root = Path(root)
    if "/" in program:
        try:
            target = (root / program).resolve()
            target.relative_to(root.resolve())
        except (ValueError, OSError):
            return None, "chương trình nằm ngoài dự án"
        for candidate in (target, target.with_suffix(".bat"), target.with_suffix(".cmd"), target.with_suffix(".exe")):
            if candidate.is_file():
                return str(candidate), ""
        return None, f"không thấy {program} trong dự án"
    if local := _local_bin(root, program):
        return str(local), ""
    exe = shutil.which(program)
    return (exe, "") if exe else (None, f"máy chưa cài `{program}`")


def _kill_tree(proc: subprocess.Popen) -> None:
    try:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        proc.kill()
    except OSError:
        pass


def _wait(proc: subprocess.Popen, timeout: float) -> int:
    """proc.wait(timeout) that also ends on /stop."""
    if not cancel.active():
        return proc.wait(timeout=timeout)
    end = time.monotonic() + timeout
    while True:
        try:
            return proc.wait(timeout=max(0.01, min(cancel.POLL, end - time.monotonic())))
        except subprocess.TimeoutExpired:
            if time.monotonic() >= end:
                raise
            cancel.check()


def run_process(argv: list[str], cwd: Path, timeout: int, env: dict[str, str]) -> tuple[int | None, str, float]:
    """(returncode or None on timeout, output tail, seconds). Output goes through a temp file, not a pipe."""
    flags = {}
    if sys.platform == "win32":
        flags["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        flags["start_new_session"] = True
    started = time.monotonic()
    with tempfile.TemporaryFile() as out:
        proc = subprocess.Popen(argv, cwd=str(cwd), stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                env=env, **flags)
        try:
            code: int | None = _wait(proc, timeout)
        except cancel.Stopped:
            _kill_tree(proc)
            raise
        except subprocess.TimeoutExpired:
            _kill_tree(proc)
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass
            code = None
        out.seek(0)
        text = out.read().decode("utf-8", errors="replace")
    return code, text.strip()[-OUTPUT_CAP:], time.monotonic() - started


def _missing_module(output: str, root: Path) -> str | None:
    match = re.search(r"No module named '([\w.]+)'", output)
    if not match:
        return None
    top = match.group(1).split(".")[0]
    if any((Path(root) / p).exists() for p in (top, f"{top}.py", f"src/{top}", f"src/{top}.py")):
        return None
    return match.group(1)


def _imports(path: Path) -> list[str]:
    try:
        return _IMPORT.findall(path.read_text(encoding="utf-8", errors="replace")[:200_000])
    except OSError:
        return []


def program_kind(root: Path, script: str) -> tuple[str, str]:
    """("gui"|"server"|"", library) for a script, looking one level into the project modules it imports."""
    root = Path(root)
    path = root / script
    names = _imports(path)
    for module in list(names):
        local = root / (module.replace(".", "/") + ".py")
        if local.is_file() and local != path:
            names += _imports(local)
    for name in names:
        if name.split(".")[0] in _GUI or name in _GUI:
            return "gui", name
    for name in names:
        if name in _SERVER or name.split(".")[0] in _SERVER:
            return "server", name
    return "", ""


def is_entry(root: Path, rel: str, text: str | None = None) -> bool:
    name = rel.rsplit("/", 1)[-1]
    if not rel.endswith(".py") or name.startswith("test_") or "/tests/" in f"/{rel}":
        return False
    if name in ENTRY_NAMES:
        return True
    if text is None:
        try:
            text = (Path(root) / rel).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return False
    return bool(re.search(r"^if\s+__name__\s*==\s*['\"]__main__['\"]", text, re.MULTILINE))


_JS_SERVER = re.compile(r"\b(?:express|fastify|koa|hono|createServer)\b")
_GO_SERVER = re.compile(r"ListenAndServe|gin\.|echo\.New|fiber\.New|\.Listen\(")
_RS_SERVER = re.compile(r"\b(?:axum|actix_web|rocket|warp|TcpListener::bind)\b")
_SOURCE_EXTS = (".js", ".mjs", ".cjs", ".ts", ".go", ".rs")


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")[:200_000]
    except OSError:
        return ""


def server_entry(root: Path) -> tuple[str, Command] | None:
    """(file, command) of a JS/Go/Rust SERVER the project can start headless, or None.

    Servers are safe to smoke-run (they wait for requests). CLIs, GUIs and scripts are not started automatically:
    they may write files, need a screen or wait for input."""
    root = Path(root)
    pkg = package_json(root)
    if pkg or (root / "server.js").is_file() or (root / "index.js").is_file():
        candidates = []
        start = str((pkg.get("scripts") or {}).get("start", "")) if pkg else ""
        if m := re.fullmatch(r"node\s+([\w./-]+\.(?:js|mjs|cjs))", start.strip()):
            candidates.append(m.group(1))
        if isinstance(pkg.get("main"), str):
            candidates.append(pkg["main"])
        candidates += ["server.js", "index.js", "app.js", "src/server.js", "src/index.js", "src/app.js"]
        for rel in dict.fromkeys(c.removeprefix("./") for c in candidates):
            text = _read(root / rel) if rel.endswith((".js", ".mjs", ".cjs")) and _safe_rel(rel) else ""
            if text and _JS_SERVER.search(text) and ".listen(" in text:
                return rel, Command(f"node {rel}", AUTO, "smoke", "tự chạy thử server", SMOKE_SECONDS, parts=[rel])
    if (root / "go.mod").is_file() and _GO_SERVER.search(_read(root / "main.go")):
        command = classify_command("go run .", root)
        if command.tier == AUTO:
            return "main.go", command
    if (root / "Cargo.toml").is_file() and _RS_SERVER.search(_read(root / "src" / "main.rs")):
        command = classify_command("cargo run", root)
        if command.tier == AUTO:
            return "src/main.rs", command
    return None


def auto_smoke(root: Path, changed: list[str], planned: list[Command]) -> list[Command]:
    """After a patch: start the changed entry program once (0 requests) when it is a GUI/server that can run headless.

    Plain scripts are not started automatically (they may write files or wait for input); the model asks for those."""
    already = {c.parts[0] for c in planned if c.kind == "smoke" and c.parts}
    for rel in changed:
        if rel in already or not is_entry(root, rel):
            continue
        kind, library = program_kind(root, rel)
        if kind and (library.split(".")[0] in _HEADLESS or library in _HEADLESS):
            return [Command(f"python {rel}", AUTO, "smoke", f"tự chạy thử {kind} sau khi sửa", SMOKE_SECONDS,
                            parts=[rel])]
    if any(rel.endswith(_SOURCE_EXTS) for rel in changed):
        found = server_entry(root)
        if found and all(c.text != found[1].text and c.kind not in {"smoke", "npm"} for c in planned):
            return [found[1]]
    return []


# "mở lên không chạy", "game tự tắt", "won't start": the user says the program does not run
RUN_FAILURE = re.compile(r"không chạy|chạy không (?:được|lên)|không mở được|mở (?:lên )?không (?:lên|được|chạy)|"
                         r"không (?:lên|hiện) (?:cửa sổ|hình|gì)|thoát ngay|tự (?:tắt|thoát)|crash|bị đứng|"
                         r"won'?t (?:run|start|open)|doesn'?t (?:run|start|open)|not (?:running|starting)",
                         re.IGNORECASE)


def entry_candidates(root: Path, limit: int = 40) -> list[str]:
    """Top-level program files: the usual entry names first, then other top-level scripts with a main guard."""
    root = Path(root)
    named = [n for n in sorted(ENTRY_NAMES) if (root / n).is_file()]
    others = [p.name for p in sorted(root.glob("*.py"))[:limit] if p.name not in ENTRY_NAMES and is_entry(root, p.name)]
    return named + others


def probe_entry(root: Path, default_timeout: int, python: str = "") -> tuple[str, dict] | None:
    """Run the project's GUI/server entry once, BEFORE proposing a fix for "it does not run" (0 requests)."""
    for rel in entry_candidates(root):
        smoke = auto_smoke(root, [rel], [])
        if smoke:
            return rel, run_command(smoke[0], root, default_timeout, python)
    found = server_entry(root)
    if found:
        rel, command = found
        return rel, run_command(command, root, max(default_timeout, command.timeout or 0), python)
    return None


def run_command(command: Command, root: Path, default_timeout: int, python: str = "") -> dict:
    """Run one classified command and judge the result. Never raises."""
    result = {"cmd": command.text, "ok": False, "skipped": False, "output": "", "seconds": 0.0, "kind": command.kind}
    if command.tier == DENY:
        return {**result, "skipped": True, "ok": True, "output": f"Bị chặn: {command.reason}"}
    from . import gate, sandbox
    unapproved = gate.drafting() if command.kind != "git" else None      # code nobody approved: in the container or not
    argv, why = argv_for(command, unapproved.project if unapproved else root, python)
    env = _env(command.kind)
    boxed, sandbox_note = (None, "") if unapproved else sandbox.plan(command, Path(root), env)
    # HUB_SANDBOX: the same command in a throw-away container. What this machine lacks (a .venv, npm) does not
    # matter there; the allowlist still does.
    if boxed is not None and (argv is not None or "allowlist" not in why):
        argv = boxed.argv
        result["sandbox"] = boxed.image
    else:
        boxed = None
    if argv is None:
        return {**result, "skipped": True, "ok": True, "output": f"Bỏ qua: {why}"}
    timeout = command.timeout or default_timeout
    code: int | None = None
    try:
        if unapproved:
            done = gate.execute(argv, Path(root), timeout, env)
            if done.not_run:
                return {**result, "skipped": True, "ok": True, "output": f"Chưa chạy: {done.output}"}
            code, output, seconds = done.returncode, done.output, done.seconds
        else:
            code, output, seconds = run_process(argv, Path(root), timeout, env)
    except OSError as exc:
        return {**result, "output": f"Không chạy được: {exc}"}
    finally:
        if boxed is not None:
            boxed.cleanup(timed_out=code is None)     # a killed `docker run` leaves its container running
    if sandbox_note:                            # Docker wanted but not there: ran here, as before
        output = f"({sandbox_note})\n{output}".strip()
    result.update(output=output, seconds=round(seconds, 1))
    smoke = command.kind == "smoke" or (command.kind == "npm" and command.parts[:1] in (["start"], ["run"]))
    if code is None:
        if smoke and not _TRACEBACK.search(output):
            result.update(ok=True, note=f"chạy {int(seconds)}s không lỗi (đã tự dừng)")
        else:
            result["output"] = (output + f"\n\nQuá thời gian {timeout}s.").strip()
        return result
    if code == 0:
        script = command.parts[0] if command.kind == "smoke" and command.parts else ""
        kind, library = program_kind(Path(root), script) if script.endswith(".py") else ("", "")
        if kind:
            # a game/GUI/server that returns on its own never showed its window or served anything
            result["output"] = (output + f"\n\nChương trình {kind} ({library}) THOÁT NGAY sau {seconds:.1f}s (mã 0) "
                                "thay vì chạy liên tục: thiếu vòng lặp chính, thiếu lời gọi hàm chính ở cuối file "
                                "(`if __name__ == \"__main__\": main()`), hoặc vòng lặp thoát sớm.").strip()
            result["note"] = f"thoát ngay sau {seconds:.1f}s"
            return result
        result["ok"] = True
        return result
    if smoke and re.search(r"EADDRINUSE|address already in use|Only one usage of each socket address", output,
                           re.IGNORECASE):
        result.update(ok=True, skipped=True, note="cổng mạng đang bận (chương trình đang chạy sẵn ở chỗ khác?)")
        return result
    if smoke and re.search(r"\bEOFError\b", output):
        result.update(ok=True, note="chương trình chờ nhập từ bàn phím (đã chạy tới bước nhập)")
        return result
    if re.search(r"Cannot find module|ERR_MODULE_NOT_FOUND", output) and not (Path(root) / "node_modules").is_dir():
        result.update(ok=True, skipped=True, note="chưa cài package npm (thiếu node_modules) — không phải lỗi code")
        return result
    if missing := _missing_module(output, Path(root)):
        result.update(ok=True, skipped=True,
                      note=f"thiếu thư viện '{missing}' — chưa cài vào .venv của dự án, không phải lỗi code")
        return result
    if command.kind == "check" and code == 5:
        result.update(ok=True, skipped=True, note="pytest không tìm thấy test nào")
        return result
    return result


def render_command_question(commands: list[Command], root: str) -> str:
    asks = [c for c in commands if c.tier == ASK]
    lines = ["⚙️ Agent muốn chạy lệnh trong dự án:", f"Thư mục: {root}", ""]
    for number, c in enumerate(asks, 1):
        lines += [f"{number}. {c.reason}:" if len(asks) > 1 else f"- {c.reason}:", "```", c.text, "```"]
    autos = [c for c in commands if c.tier == AUTO]
    if autos:
        lines += ["", "Sau đó tự chạy: " + "; ".join(f"`{c.text}`" for c in autos)]
    choice = " · số (vd `1 3`) = chỉ cho phép các lệnh đó" if len(asks) > 1 else ""
    lines += ["", f"Trả lời: y = cho phép tất cả · n = bỏ qua các lệnh này{choice} (lệnh tự chạy vẫn chạy)."]
    return "\n".join(lines)


def parse_command_answer(answer, count: int) -> set[int]:
    """Which ASK commands (1-based) the user allowed: y = all, numbers = those, anything else = none."""
    text = str(answer or "").strip().casefold().strip(".! ")
    if text in {"y", "yes", "có", "co", "ok", "cho phép", "cho phep", "đồng ý", "dong y", "chạy", "chay"}:
        return set(range(1, count + 1))
    numbers = re.findall(r"\d+", text)
    if numbers and re.fullmatch(r"[\d\s,;]+", text):
        return {int(n) for n in numbers if 1 <= int(n) <= count}
    return set()
