"""Optional Docker sandbox for the commands of the Code Agent and the Run Agent (``HUB_SANDBOX``).

Code the model wrote that you have not approved goes through ``gate.py``, which runs it in these containers or not at all.

* ``off`` (default): commands run on this machine; unapproved code is not run.
* ``docker``: Python, Node and a few toolchains run in a throw-away container. Docker Desktop that is installed but
  closed is opened first (``HUB_SANDBOX_START=0``: not). Without Docker, or when it does not come up, commands run on
  this machine as before and the result says so.
* ``auto``: Docker when it is installed and running, otherwise this machine (no note).
* ``host``: like ``off``, and unapproved code runs on this machine too (you accept that risk).

In the container the project is mounted at ``/work`` (read-write: tests and builds can write their files). The
project's ``.venv`` and ``node_modules`` are NOT the host ones (a Windows venv cannot run on Linux): a named Docker
volume per project is mounted over each, so ``python -m venv .venv`` / ``pip install`` / ``npm install`` fill the
volume and leave the host folders untouched. Network is off except for installs. Memory, CPU and process count are
capped, every capability is dropped, and the container is removed when the command ends (or is killed on timeout).
git always runs on this machine. Images: ``HUB_SANDBOX_PYTHON_IMAGE`` (python:3.12-slim), ``HUB_SANDBOX_NODE_IMAGE``
(node:20-slim); the first run of an image downloads it (``docker pull`` it beforehand to keep that out of a timeout).
"""
from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from ... import cancel, progress

WORKDIR = "/work"
# Programs with an image of their own (other programs run on this machine, as before).
TOOL_IMAGES = {"go": "golang:1.22", "cargo": "rust:1", "rustc": "rust:1",
               "dotnet": "mcr.microsoft.com/dotnet/sdk:8.0", "java": "eclipse-temurin:21",
               "javac": "eclipse-temurin:21", "mvn": "maven:3-eclipse-temurin-21", "gradle": "gradle:8-jdk21"}
NODE_TOOLS = {"node", "npm", "npx", "tsc", "vite", "jest", "vitest", "eslint", "prettier", "next", "ts-node", "tsx"}
_PASS_ENV = ("PYTHONUNBUFFERED", "PYTHONIOENCODING", "PYTHONDONTWRITEBYTECODE", "PIP_DISABLE_PIP_VERSION_CHECK",
             "PIP_NO_INPUT", "npm_config_yes", "PYGAME_HIDE_SUPPORT_PROMPT", "CI", "SDL_VIDEODRIVER",
             "SDL_AUDIODRIVER", "MPLBACKEND", "QT_QPA_PLATFORM")
_STATUS: dict[str, tuple[float, bool, str]] = {}
STATUS_TTL = 60.0
NOT_RUNNING = "Docker chưa chạy (mở Docker Desktop / dịch vụ docker)"
START_SECONDS, START_AGAIN = 120, 300.0          # how long to wait for it; after a failure, how long not to try again
_START = threading.Lock()
_FAILED_AT: list[float] = []


def mode() -> str:
    value = os.getenv("HUB_SANDBOX", "off").strip().lower()
    return value if value in {"off", "docker", "auto", "host"} else "off"


def desktop() -> str:
    """Docker Desktop of this computer, '' when it is not installed (Linux has a service instead: only root starts it)."""
    if sys.platform == "win32":
        places = [Path(os.getenv("LOCALAPPDATA") or "-") / "Programs" / "DockerDesktop" / "Docker Desktop.exe",
                  Path(os.getenv("PROGRAMFILES") or "-") / "Docker" / "Docker" / "Docker Desktop.exe"]
    elif sys.platform == "darwin":
        places = [Path("/Applications/Docker.app")]
    else:
        places = []
    return next((str(p) for p in places if p.exists()), "")


def find_docker(name: str = "docker") -> str | None:
    """docker on PATH, else in Docker Desktop's own folder: a program that was open during the install has the old PATH."""
    if exe := shutil.which(name):
        return exe
    inside = Path(desktop() or "-").parent / "resources" / "bin" / "docker.exe"
    return str(inside) if inside.is_file() else None


def _open_desktop(path: str, popen=subprocess.Popen) -> None:
    # Through Explorer, so Docker belongs to the desktop and not to the hub: it stays when the hub restarts or is closed.
    argv = ["explorer.exe", path] if sys.platform == "win32" else ["open", "-g", path]
    popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _may_open() -> bool:
    return os.getenv("HUB_SANDBOX_START", "1").strip().lower() not in {"0", "false", "no", "off"} and bool(desktop())


def start_docker(status=None, launch=_open_desktop) -> tuple[bool, str]:
    """Open Docker Desktop and wait until it answers: (usable, why not). Several commands at once open it once."""
    status = status or docker_status
    with _START:
        _STATUS.clear()
        usable, why = status()
        if usable or why != NOT_RUNNING:                     # another command just opened it
            return usable, why
        if not _may_open():
            return False, why
        if _FAILED_AT and time.monotonic() - _FAILED_AT[-1] < START_AGAIN:
            return False, "Docker vừa không mở lên được"
        progress.report("🐳 Đang mở Docker để chạy lệnh trong sandbox…")
        try:
            launch(desktop())
        except OSError as exc:
            _FAILED_AT.append(time.monotonic())
            return False, f"không mở được Docker ({type(exc).__name__})"
        end = time.monotonic() + START_SECONDS
        while time.monotonic() < end:
            cancel.check()
            time.sleep(1)
            _STATUS.clear()
            if status()[0]:
                _FAILED_AT.clear()
                return True, ""
        _FAILED_AT.append(time.monotonic())
        return False, f"đã mở Docker nhưng chờ {START_SECONDS} giây chưa chạy"


def docker_status(runner=subprocess.run, which=find_docker) -> tuple[bool, str]:
    """(usable, why not): docker installed and its daemon answering. Cached for a minute."""
    cached = _STATUS.get("docker")
    if cached and time.monotonic() - cached[0] < STATUS_TTL:
        return cached[1], cached[2]
    exe = which("docker")
    if not exe:
        status = (False, "máy chưa cài Docker")
    else:
        try:
            done = runner([exe, "info", "--format", "{{.ServerVersion}}"], capture_output=True, text=True,
                          timeout=8, stdin=subprocess.DEVNULL)
            status = (True, "") if done.returncode == 0 and (done.stdout or "").strip() else \
                (False, NOT_RUNNING)
        except (OSError, subprocess.SubprocessError):
            status = (False, "Docker không trả lời")
    _STATUS["docker"] = (time.monotonic(), *status)
    return status


@dataclass
class Boxed:
    argv: list[str]
    image: str
    name: str

    def cleanup(self, timed_out: bool, runner=None) -> None:
        """Stop a container whose `docker run` client was killed on timeout (the container would keep running)."""
        if not timed_out:
            return
        try:
            (runner or subprocess.run)([self.argv[0], "rm", "-f", self.name], capture_output=True, timeout=30, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError):
            pass


def _volume(root: Path, what: str) -> str:
    digest = hashlib.sha1(str(Path(root).resolve()).casefold().encode("utf-8")).hexdigest()[:12]
    return f"agent-hub-{what}-{digest}"


def _python_in_box(parts: list[str]) -> list[str]:
    """The container's project venv when it has one, else the image's python."""
    return ["sh", "-c", 'if [ -x .venv/bin/python ]; then exec .venv/bin/python "$@"; else exec python "$@"; fi',
            "python", *parts]


def python_image() -> str:
    return os.getenv("HUB_SANDBOX_PYTHON_IMAGE", "python:3.12-slim")


def node_image() -> str:
    return os.getenv("HUB_SANDBOX_NODE_IMAGE", "node:20-slim")


def container_command(command, root: Path) -> tuple[list[str], str, bool] | None:
    """(argv inside the container, image, needs network) for a classified command; None = run it on this
    machine (git, programs without an image, scripts outside the known toolchains)."""
    kind, parts, program = command.kind, list(command.parts), command.program
    py_image, js_image = python_image(), node_image()
    if kind == "git":
        return None
    if program:
        name = Path(program).name.lower()
        if "/" in program:                                   # a script of the project (./gradlew, bin/x)
            return None
        local_node = (Path(root) / "node_modules" / ".bin" / program).exists() or \
            (Path(root) / "node_modules" / ".bin" / f"{program}.cmd").exists()
        if name in NODE_TOOLS or local_node:
            argv = [program, *parts] if name in {"node", "npm", "npx"} else ["npx", "--no-install", program, *parts]
            network = name == "npm" and parts[:1] in (["install"], ["i"], ["ci"], ["add"])
            return argv, js_image, network
        if name in TOOL_IMAGES:
            return [program, *parts], TOOL_IMAGES[name], False
        return None
    if kind == "venv":
        return ["python", *parts], py_image, False
    if kind == "install":
        return _python_in_box(parts), py_image, True
    if kind in {"smoke", "check"} and parts and parts[0].endswith((".js", ".mjs", ".cjs")):
        return ["node", *parts], js_image, False
    if kind in {"smoke", "check"}:
        return _python_in_box(parts), py_image, False
    if kind == "npm":
        network = parts[:1] in (["install"], ["i"], ["ci"], ["add"])
        return ["npm", *parts], js_image, network
    return None


def ready(status=None) -> tuple[bool, str]:
    """(a container can be started, why not). Opens Docker Desktop when HUB_SANDBOX=docker and it is closed."""
    wanted = mode()
    if wanted in {"off", "host"}:
        return False, "chưa bật sandbox (HUB_SANDBOX=docker)"
    usable, why = (status or docker_status)()
    if not usable and wanted == "docker" and why == NOT_RUNNING:
        usable, why = start_docker(status)
    return usable, why


def container(root: Path, image: str, argv: list[str], env: dict[str, str], *, network: bool = False,
              mounts: tuple[str, ...] = (), as_user: bool = True, variables: dict[str, str] | None = None) -> Boxed:
    """`docker run` of `argv` with `root` at /work: capped, no capabilities, removed when it ends."""
    name = f"agent-hub-{uuid.uuid4().hex[:10]}"
    exe = "docker"
    if not shutil.which(exe) and (found := find_docker()):
        exe, env["PATH"] = found, os.pathsep.join([env.get("PATH", ""), str(Path(found).parent)])     # its helpers for a download
    docker = [exe, "run", "--rm", "--init", "--name", name, "--pull", "missing",
              "--mount", f"type=bind,source={Path(root).resolve()},target={WORKDIR}"]
    for mount in mounts:
        docker += ["--mount", mount]
    docker += ["-w", WORKDIR, "--network", "bridge" if network else "none",
               "--memory", os.getenv("HUB_SANDBOX_MEMORY", "2g"), "--cpus", os.getenv("HUB_SANDBOX_CPUS", "2"),
               "--pids-limit", "512", "--cap-drop", "ALL", "--security-opt", "no-new-privileges"]
    if as_user and hasattr(os, "getuid"):        # Linux/macOS: files written in /work stay owned by the user
        docker += ["--user", f"{os.getuid()}:{os.getgid()}", "-e", "HOME=/tmp"]
    for key, value in {**{k: env[k] for k in _PASS_ENV if k in env}, **(variables or {})}.items():
        docker += ["-e", f"{key}={value}"]
    return Boxed(argv=[*docker, image, *argv], image=image, name=name)


def plan(command, root: Path, env: dict[str, str], status=None) -> tuple[Boxed | None, str]:
    """(container to run in, note). (None, note) runs on this machine; the note says why when the user asked for
    Docker and could not get it."""
    wanted = mode()
    if wanted in {"off", "host"}:
        return None, ""
    inside = container_command(command, root)
    if inside is None:
        return None, ""
    usable, why = ready(status)
    if not usable:
        return None, (f"{why}: chạy trực tiếp trên máy" if wanted == "docker" else "")
    argv, image, network = inside
    mounts = [f"type=volume,source={_volume(root, 'venv')},target={WORKDIR}/.venv",
              f"type=volume,source={_volume(root, 'node')},target={WORKDIR}/node_modules"]
    if (Path(root) / ".git").is_dir():           # a hook written in there would run on this machine at the next commit
        mounts.append(f"type=bind,source={Path(root).resolve() / '.git'},target={WORKDIR}/.git,readonly")
    return container(root, image, argv, env, network=network, mounts=tuple(mounts)), ""


def describe_status() -> tuple[str, str]:
    """Doctor row: (ok | warn | skip, text)."""
    wanted = mode()
    if wanted == "host":
        return "warn", ("Docker sandbox: HUB_SANDBOX=host, code AI viết chạy THẲNG trên máy trước cả khi bạn duyệt "
                        "(HUB_SANDBOX=docker an toàn hơn)")
    if wanted == "off":
        return "skip", ("Docker sandbox: tắt, code AI viết chỉ được chạy sau khi bạn duyệt "
                        "(HUB_SANDBOX=docker để hub chạy thử trước trong container)")
    usable, why = docker_status()
    if usable:
        return "ok", f"Docker sandbox: bật ({wanted}), lệnh Python/Node của /code, /run chạy trong container"
    if wanted == "docker" and why == NOT_RUNNING and _may_open():
        return "ok", "Docker sandbox: bật, Docker đang đóng và sẽ tự mở khi /code, /run cần"
    return ("warn" if wanted == "docker" else "skip"), \
        f"Docker sandbox: HUB_SANDBOX={wanted} nhưng {why} → code AI chưa duyệt không được chạy, lệnh khác chạy trực tiếp trên máy"
