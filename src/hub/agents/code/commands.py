"""Commands the Code Agent may run after a patch, Claude-Code style: classify, ask when needed, run, report.

Three tiers, decided by Python (never by the model):

* ``auto`` — run without asking: the existing checks (compileall / ruff / pytest) and a *smoke run* of a
  program inside the project (``python main.py``, ``python -m pkg``, ``node app.js``). A smoke run is
  bounded: a few seconds, no console window, no stdin, dummy SDL/matplotlib backends. Still running at
  the deadline without a traceback counts as "starts fine" (games and servers never exit by themselves).
* ``ask`` — needs an explicit yes from the user: create a venv, ``pip install`` (always into the project's
  own ``.venv``, never into the hub's Python), ``npm install|ci|test|start|run``, ``git init``.
* ``deny`` — everything else: shell syntax (``&& | ; > <``), absolute paths or ``..``, other programs.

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

from .security import is_allowed_command

SMOKE_SECONDS = 8
NPM_SMOKE_SECONDS = 20
OUTPUT_CAP = 4000
MAX_COMMANDS = 6
AUTO, ASK, DENY = "auto", "ask", "deny"
_SHELL_CHARS = re.compile(r"&&|\|\||[|;<>`]|\$\(")
_PYTHON = {"python", "python3", "py", "python.exe", "python3.exe"}
_PIP = {"pip", "pip3", "pip.exe"}
_PKG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-\[\],<>=!~]*$")
_ARG = re.compile(r"^[\w.,=+/@-]+$")
_SECRET_ENV = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL", re.IGNORECASE)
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
    if name in {"node", "node.exe"}:
        script = argv[1].replace("\\", "/") if len(argv) > 1 else ""
        if script.endswith((".js", ".mjs", ".cjs")) and _safe_rel(script) and all(_ARG.match(a) for a in argv[2:]):
            return Command(raw, AUTO, "smoke", "chạy thử chương trình", SMOKE_SECONDS, parts=argv[1:])
        return _deny(raw, "chỉ chạy file .js trong dự án")
    if name in {"npm", "npm.cmd"}:
        sub = argv[1:2]
        if sub and sub[0] in {"install", "i", "ci"} and all(_PKG.match(a) or a in {"-D", "--save-dev"} for a in argv[2:]):
            return Command(raw, ASK, "npm", "cài package npm vào node_modules của dự án", parts=argv[1:])
        if sub == ["test"] and len(argv) == 2:
            return Command(raw, ASK, "npm", "chạy test npm", parts=["test"])
        if (sub == ["start"] and len(argv) == 2) or (sub == ["run"] and len(argv) == 3 and re.fullmatch(r"[\w:-]+", argv[2])):
            return Command(raw, ASK, "npm", "chạy script npm (chạy thử có giới hạn)", NPM_SMOKE_SECONDS, parts=argv[1:])
        return _deny(raw, "chỉ cho npm install/ci/test/start/run <script>")
    if name == "git":
        if argv[1:] == ["init"]:
            return Command(raw, ASK, "git", "khởi tạo git repo", parts=["init"])
        return _deny(raw, "chỉ cho `git init`")
    return _deny(raw, f"chương trình `{argv[0]}` không được phép")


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
    if kind == "smoke" or kind == "npm":
        env.update({"SDL_VIDEODRIVER": "dummy", "SDL_AUDIODRIVER": "dummy", "MPLBACKEND": "Agg", "CI": "1",
                    "QT_QPA_PLATFORM": "offscreen"})
    return env


def argv_for(command: Command, root: Path, python: str = "") -> tuple[list[str] | None, str]:
    """The real argv, decided at run time (a venv created by an earlier command is picked up)."""
    root = Path(root)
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
            code: int | None = proc.wait(timeout=timeout)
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
    return None


def run_command(command: Command, root: Path, default_timeout: int, python: str = "") -> dict:
    """Run one classified command and judge the result. Never raises."""
    result = {"cmd": command.text, "ok": False, "skipped": False, "output": "", "seconds": 0.0, "kind": command.kind}
    if command.tier == DENY:
        return {**result, "skipped": True, "ok": True, "output": f"Bị chặn: {command.reason}"}
    argv, why = argv_for(command, root, python)
    if argv is None:
        return {**result, "skipped": True, "ok": True, "output": f"Bỏ qua: {why}"}
    timeout = command.timeout or default_timeout
    try:
        code, output, seconds = run_process(argv, Path(root), timeout, _env(command.kind))
    except OSError as exc:
        return {**result, "output": f"Không chạy được: {exc}"}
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
    if smoke and re.search(r"\bEOFError\b", output):
        result.update(ok=True, note="chương trình chờ nhập từ bàn phím (đã chạy tới bước nhập)")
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
    for c in asks:
        lines += [f"- {c.reason}:", "```", c.text, "```"]
    autos = [c for c in commands if c.tier == AUTO]
    if autos:
        lines += ["", "Sau đó tự chạy thử: " + "; ".join(f"`{c.text}`" for c in autos)]
    lines += ["", "Trả lời: y = cho phép chạy · n = bỏ qua các lệnh này (vẫn chạy thử nếu được)."]
    return "\n".join(lines)
