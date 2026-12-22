"""`hub update`: bring this checkout up to date, then redo only the steps the new commits need.

1. ``git fetch`` and show what is new (``hub update --check`` stops here).
2. ``git pull --ff-only``: never merges or rebases; your own commits or edits that the update would touch stop it.
3. ``pyproject.toml`` or ``constraints.txt`` changed -> ``pip install -e .[extras]`` with the extras chosen at install time
   (``.hub-install.json``, written by install.ps1 / install.sh). On Windows, run from ``hub.exe``, the running
   launcher cannot be replaced: only the declared dependencies are installed (the editable install already serves
   the new code from ``src``); a change of ``[project.scripts]`` asks for the full command once hub has exited.
4. ``vscode-extension/`` changed and npm is there -> rebuild the extension (``npm install``, ``npm run package``)
   and reinstall it with ``code --install-extension`` when the ``code`` command exists.

No LLM call. Nothing is downloaded beyond git, pip and npm doing what the new version asks for.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

INSTALL_FILE = ".hub-install.json"
DEFAULT_EXTRAS = "research,telegram,docs,images"
MAX_LOG = 15


def repo_root() -> Path | None:
    """The git checkout this hub runs from (an editable install), or None for a plain package install."""
    root = Path(__file__).resolve().parents[2]
    return root if (root / ".git").exists() and (root / "pyproject.toml").is_file() else None


def install_info(root: Path) -> dict:
    try:
        data = json.loads((root / INSTALL_FILE).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _run(argv: list[str], cwd: Path, timeout: int = 900) -> tuple[int, str]:
    try:
        done = subprocess.run(argv, cwd=str(cwd), capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=timeout, stdin=subprocess.DEVNULL)
    except FileNotFoundError:
        return 127, f"không tìm thấy lệnh {argv[0]}"
    except subprocess.TimeoutExpired:
        return 124, f"{argv[0]} chạy quá {timeout} giây"
    return done.returncode, ((done.stdout or "") + (done.stderr or "")).strip()


def _tail(text: str, lines: int = 12) -> str:
    return "\n".join((text or "").splitlines()[-lines:])


def _launched_from_exe() -> bool:
    """`hub update` typed as ``hub`` on Windows: hub.exe is running and pip cannot rewrite it."""
    if os.name != "nt" or not sys.argv:
        return False
    launcher = sys.argv[0]                  # pip's launcher passes "...\\Scripts\\hub" (no .exe)
    return launcher.lower().endswith(".exe") or Path(launcher + ".exe").is_file()


def requirements(pyproject_text: str, extras: str) -> list[str]:
    """Dependencies + the chosen extras of a pyproject.toml, as pip requirement strings."""
    project = tomllib.loads(pyproject_text).get("project", {})
    optional = project.get("optional-dependencies", {})
    reqs = list(project.get("dependencies", []))
    for extra in (e.strip() for e in extras.split(",")):
        reqs += [r for r in optional.get(extra, []) if r not in reqs]
    return reqs


def _scripts(pyproject_text: str) -> dict:
    try:
        return tomllib.loads(pyproject_text).get("project", {}).get("scripts", {})
    except tomllib.TOMLDecodeError:
        return {}


def _vsix(root: Path) -> Path | None:
    try:
        version = json.loads((root / "vscode-extension" / "package.json").read_text(encoding="utf-8"))["version"]
    except (OSError, ValueError, KeyError):
        return None
    path = root / "vscode-extension" / f"agent-hub-vscode-{version}.vsix"
    return path if path.is_file() else None


def update(root: Path | None = None, *, check_only: bool = False, run=_run, which=shutil.which, say=print,
           python: str | None = None, exe_launch: bool | None = None, restart_bot=None) -> int:
    """Exit code: 0 up to date or updated, 1 something needs the user."""
    root = root or repo_root()
    if root is None:
        say("Không tìm thấy thư mục git của agent-hub (hub không được cài từ git clone). "
            "Cài lại bằng install.ps1 / install.sh hoặc `git clone` + `pip install -e .`.")
        return 1
    if not which("git"):
        say("Thiếu git: cài Git (https://git-scm.com) rồi chạy lại `hub update`.")
        return 1
    python = python or sys.executable
    exe_launch = _launched_from_exe() if exe_launch is None else exe_launch
    say(f"Agent Hub: {root}")

    code, branch = run(["git", "rev-parse", "--abbrev-ref", "HEAD"], root)
    code_up, upstream = run(["git", "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"], root)
    if code or code_up or not upstream.strip():
        say(f"Nhánh `{branch.strip() or '?'}` không theo dõi nhánh nào trên remote: không biết cập nhật từ đâu. "
            "Chuyển về nhánh main (`git switch main`) rồi chạy lại.")
        return 1
    say("Kiểm tra bản mới…")
    code, out = run(["git", "fetch", "--quiet"], root)
    if code:
        say("Không lấy được bản mới (git fetch lỗi):\n" + _tail(out))
        return 1
    _code, count = run(["git", "rev-list", "--count", "HEAD..@{u}"], root)
    behind = int(count.strip() or 0) if count.strip().isdigit() else 0
    _code, ahead = run(["git", "rev-list", "--count", "@{u}..HEAD"], root)
    if not behind:
        say("✅ Đã là bản mới nhất." + (f" (Bạn có {ahead.strip()} commit chưa push.)"
                                        if ahead.strip().isdigit() and int(ahead) else ""))
        return 0
    _code, log = run(["git", "log", "--oneline", f"-{MAX_LOG}", "HEAD..@{u}"], root)
    say(f"Có {behind} commit mới trên {upstream.strip()}:\n" + log.strip()
        + (f"\n… và {behind - MAX_LOG} commit khác" if behind > MAX_LOG else ""))
    if check_only:
        say("Chạy `hub update` để cập nhật.")
        return 0

    _code, old = run(["git", "rev-parse", "HEAD"], root)
    code, out = run(["git", "pull", "--ff-only", "--quiet"], root)
    if code:
        say("Không cập nhật được: git chỉ cập nhật kiểu fast-forward (không tự gộp) và đã dừng.\n" + _tail(out)
            + "\nThường do bạn có commit riêng hoặc sửa đúng file mà bản mới cũng sửa. Xem `git status`; "
              "cất thay đổi bằng `git stash` rồi chạy lại `hub update`, sau đó `git stash pop`.")
        return 1
    _code, changed = run(["git", "diff", "--name-only", old.strip(), "HEAD"], root)
    files = [line.strip() for line in changed.splitlines() if line.strip()]
    say(f"✅ Đã cập nhật mã nguồn ({len(files)} file thay đổi).")
    problems = 0

    if {"pyproject.toml", "constraints.txt"} & set(files):
        extras = install_info(root).get("extras") or DEFAULT_EXTRAS
        pins = ["-c", "constraints.txt"] if (root / "constraints.txt").is_file() else []      # the versions that were tested
        full = f'"{python}" -m pip install {"-c constraints.txt " if pins else ""}-e ".[{extras}]"'
        say(f"Danh sách thư viện đổi: cài lại thư viện ({extras})…")
        pip = [python, "-m", "pip", "install", "--disable-pip-version-check", "-q", *pins]
        new_text = (root / "pyproject.toml").read_text(encoding="utf-8")
        scripts_changed = False
        if exe_launch:
            _code, old_text = run(["git", "show", f"{old.strip()}:pyproject.toml"], root)
            scripts_changed = _scripts(old_text) != _scripts(new_text)
            try:
                argv = pip + requirements(new_text, extras)
            except (tomllib.TOMLDecodeError, AttributeError, TypeError) as exc:
                argv, out = None, f"pyproject.toml không đọc được: {exc}"
        else:
            argv = pip + ["-e", f".[{extras}]"]
        code, out = run(argv, root) if argv else (1, out)
        if code:
            problems += 1
            say("⚠️ Cài thư viện lỗi:\n" + _tail(out) + f"\nChạy tay: {full}")
        else:
            say("✅ Đã cài lại thư viện.")
        if scripts_changed:
            problems += 1
            say(f"⚠️ Bản mới đổi danh sách lệnh (hub, hub-telegram…). Thoát hub rồi chạy một lần: {full}")
    else:
        say("Thư viện Python không đổi: bỏ qua pip.")

    if any(f.startswith("vscode-extension/") and not f.endswith(".md") for f in files):
        npm = which("npm")
        if not npm:
            say("Extension VS Code có thay đổi nhưng máy không có npm (Node.js): cài Node.js rồi chạy "
                "`npm install` và `npm run package` trong vscode-extension.")
        else:
            ext = root / "vscode-extension"
            say("Extension VS Code đổi: build lại (npm install, npm run package)…")
            code, out = run([npm, "install", "--no-audit", "--no-fund"], ext)
            if not code:
                code, out = run([npm, "run", "package"], ext)
            vsix = _vsix(root)
            if code or vsix is None:
                problems += 1
                say("⚠️ Build extension lỗi:\n" + _tail(out))
            elif which("code"):
                code, out = run([which("code"), "--install-extension", str(vsix), "--force"], root)
                if code:
                    problems += 1
                    say("⚠️ Cài extension lỗi:\n" + _tail(out))
                else:
                    say("✅ Đã cài lại extension VS Code: chạy Developer: Reload Window trong VS Code.")
            else:
                say(f"✅ Đã build {vsix.name}. Cài trong VS Code: Extensions → … → Install from VSIX.")

    if restart_bot is None:
        from .interfaces.telegram.service import restart_if_running as restart_bot
    restart_bot(say=say)                       # a bot running in the background (hub telegram start) reloads
    say("Xong. Mở lại `hub`; VS Code: lệnh \"Agent Hub: Khởi động lại backend\"; bot Telegram chạy tay: tắt rồi "
        "chạy lại `hub-telegram` (bot chạy nền đã tự khởi động lại).")
    return 1 if problems else 0


def main(argv: list[str]) -> int:
    """`hub update [--check]`."""
    if any(arg in {"-h", "--help"} for arg in argv):
        print("hub update          cập nhật agent-hub (git pull, cài lại thư viện/extension khi cần)\n"
              "hub update --check  chỉ xem có bản mới không")
        return 0
    return update(check_only="--check" in argv)
