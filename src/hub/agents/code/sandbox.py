"""Optional Docker sandbox for the commands of the Code Agent and the Run Agent (``HUB_SANDBOX``).

* ``off`` (default): commands run on this machine, exactly as before.
* ``docker``: Python, Node and a few toolchains run in a throw-away container; when Docker is not installed or not
  running, commands run on this machine as before and the result says so.
* ``auto``: Docker when it is installed and running, otherwise this machine (no note).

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
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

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


def mode() -> str:
    value = os.getenv("HUB_SANDBOX", "off").strip().lower()
    return value if value in {"off", "docker", "auto"} else "off"


def docker_status(runner=subprocess.run, which=shutil.which) -> tuple[bool, str]:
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
                (False, "Docker chưa chạy (mở Docker Desktop / dịch vụ docker)")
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
            (runner or subprocess.run)(["docker", "rm", "-f", self.name], capture_output=True, timeout=30, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError):
            pass


def _volume(root: Path, what: str) -> str:
    digest = hashlib.sha1(str(Path(root).resolve()).casefold().encode("utf-8")).hexdigest()[:12]
    return f"agent-hub-{what}-{digest}"


def _python_in_box(parts: list[str]) -> list[str]:
    """The container's project venv when it has one, else the image's python."""
    return ["sh", "-c", 'if [ -x .venv/bin/python ]; then exec .venv/bin/python "$@"; else exec python "$@"; fi',
            "python", *parts]


def container_command(command, root: Path) -> tuple[list[str], str, bool] | None:
    """(argv inside the container, image, needs network) for a classified command; None = run it on this
    machine (git, programs without an image, scripts outside the known toolchains)."""
    kind, parts, program = command.kind, list(command.parts), command.program
    py_image = os.getenv("HUB_SANDBOX_PYTHON_IMAGE", "python:3.12-slim")
    node_image = os.getenv("HUB_SANDBOX_NODE_IMAGE", "node:20-slim")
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
            return argv, node_image, network
        if name in TOOL_IMAGES:
            return [program, *parts], TOOL_IMAGES[name], False
        return None
    if kind == "venv":
        return ["python", *parts], py_image, False
    if kind == "install":
        return _python_in_box(parts), py_image, True
    if kind in {"smoke", "check"} and parts and parts[0].endswith((".js", ".mjs", ".cjs")):
        return ["node", *parts], node_image, False
    if kind in {"smoke", "check"}:
        return _python_in_box(parts), py_image, False
    if kind == "npm":
        network = parts[:1] in (["install"], ["i"], ["ci"], ["add"])
        return ["npm", *parts], node_image, network
    return None


def plan(command, root: Path, env: dict[str, str], status=None) -> tuple[Boxed | None, str]:
    """(container to run in, note). (None, note) runs on this machine; the note says why when the user asked for
    Docker and could not get it."""
    wanted = mode()
    if wanted == "off":
        return None, ""
    inside = container_command(command, root)
    if inside is None:
        return None, ""
    usable, why = (status or docker_status)()
    if not usable:
        return None, (f"{why}: chạy trực tiếp trên máy" if wanted == "docker" else "")
    argv, image, network = inside
    name = f"agent-hub-{uuid.uuid4().hex[:10]}"
    docker = [
        "docker", "run", "--rm", "--init", "--name", name, "--pull", "missing",
        "--mount", f"type=bind,source={Path(root).resolve()},target={WORKDIR}",
        "--mount", f"type=volume,source={_volume(root, 'venv')},target={WORKDIR}/.venv",
        "--mount", f"type=volume,source={_volume(root, 'node')},target={WORKDIR}/node_modules",
        "-w", WORKDIR, "--network", "bridge" if network else "none",
        "--memory", os.getenv("HUB_SANDBOX_MEMORY", "2g"), "--cpus", os.getenv("HUB_SANDBOX_CPUS", "2"),
        "--pids-limit", "512", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
    ]
    if hasattr(os, "getuid"):                    # Linux/macOS: files written in /work stay owned by the user
        docker += ["--user", f"{os.getuid()}:{os.getgid()}", "-e", "HOME=/tmp"]
    for key in _PASS_ENV:
        if key in env:
            docker += ["-e", f"{key}={env[key]}"]
    return Boxed(argv=[*docker, image, *argv], image=image, name=name), ""


def describe_status() -> tuple[str, str]:
    """Doctor row: (ok | warn | skip, text)."""
    wanted = mode()
    if wanted == "off":
        return "skip", "Docker sandbox: tắt (HUB_SANDBOX=docker để chạy lệnh của /code, /run trong container)"
    usable, why = docker_status()
    if usable:
        return "ok", f"Docker sandbox: bật ({wanted}), lệnh Python/Node của /code, /run chạy trong container"
    return ("warn" if wanted == "docker" else "skip"), \
        f"Docker sandbox: HUB_SANDBOX={wanted} nhưng {why} → lệnh chạy trực tiếp trên máy"
