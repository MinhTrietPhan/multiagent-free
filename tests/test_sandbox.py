"""Optional Docker sandbox for /code and /run commands: off by default, falls back to this machine without Docker."""
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from hub.agents.code import commands, sandbox
from hub.agents.code.commands import AUTO, Command, run_command


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    sandbox._STATUS.clear()
    monkeypatch.delenv("HUB_SANDBOX", raising=False)
    yield
    sandbox._STATUS.clear()


@pytest.fixture
def project(tmp_path):
    (tmp_path / "hello.py").write_text("print('xin chao')\n", encoding="utf-8")
    return tmp_path


def smoke():
    return Command(text="python hello.py", tier=AUTO, kind="smoke", parts=["hello.py"])


def test_off_by_default_runs_here_like_before(project, monkeypatch):
    monkeypatch.setattr(sandbox, "docker_status", lambda: pytest.fail("Docker must not even be checked"))
    result = run_command(smoke(), project, 60, python=sys.executable)
    assert result["ok"] and "xin chao" in result["output"] and "sandbox" not in result


def test_docker_wanted_but_missing_runs_here_and_says_so(project, monkeypatch):
    monkeypatch.setenv("HUB_SANDBOX", "docker")
    monkeypatch.setattr(sandbox, "docker_status", lambda: (False, "máy chưa cài Docker"))
    result = run_command(smoke(), project, 60, python=sys.executable)
    assert result["ok"] and "xin chao" in result["output"]
    assert "máy chưa cài Docker: chạy trực tiếp trên máy" in result["output"] and "sandbox" not in result


def test_auto_without_docker_is_silent(project, monkeypatch):
    monkeypatch.setenv("HUB_SANDBOX", "auto")
    monkeypatch.setattr(sandbox, "docker_status", lambda: (False, "máy chưa cài Docker"))
    result = run_command(smoke(), project, 60, python=sys.executable)
    assert result["ok"] and "Docker" not in result["output"]


def test_with_docker_the_command_runs_in_a_locked_down_container(project, monkeypatch):
    monkeypatch.setenv("HUB_SANDBOX", "docker")
    monkeypatch.setenv("GOOGLE_API_KEY", "secret-value")
    monkeypatch.setattr(sandbox, "docker_status", lambda: (True, ""))
    seen = {}

    def fake_run(argv, cwd, timeout, env):
        seen["argv"] = argv
        return 0, "xin chao", 0.4

    monkeypatch.setattr(commands, "run_process", fake_run)
    result = run_command(smoke(), project, 60)
    argv = seen["argv"]
    assert result["ok"] and result["sandbox"] == "python:3.12-slim"
    assert argv[:3] == ["docker", "run", "--rm"]
    joined = " ".join(argv)
    assert f"source={project.resolve()},target=/work" in joined
    assert "target=/work/.venv" in joined and "target=/work/node_modules" in joined     # host venv untouched
    assert argv[argv.index("--network") + 1] == "none"
    assert "--cap-drop" in argv and "no-new-privileges" in argv and "--memory" in argv
    assert "secret-value" not in joined and "GOOGLE_API_KEY" not in joined                # no secrets inside
    image = argv.index("python:3.12-slim")
    assert argv[image + 1:image + 3] == ["sh", "-c"] and argv[-1] == "hello.py"           # project venv if any


def test_a_timed_out_container_is_removed(project, monkeypatch):
    monkeypatch.setenv("HUB_SANDBOX", "docker")
    monkeypatch.setattr(sandbox, "docker_status", lambda: (True, ""))
    monkeypatch.setattr(commands, "run_process", lambda argv, cwd, timeout, env: (None, "...", 60.0))
    removed = []
    monkeypatch.setattr(sandbox.subprocess, "run", lambda argv, **kw: removed.append(argv))
    run_command(commands.classify_command("python -m pytest -q", project), project, 60)
    assert removed and removed[0][:3] == ["docker", "rm", "-f"] and removed[0][3].startswith("agent-hub-")


@pytest.mark.parametrize("command, image, network", [
    (Command("pip install requests", AUTO, kind="install", parts=["-m", "pip", "install", "requests"]),
     "python:3.12-slim", True),
    (Command("python -m venv .venv", AUTO, kind="venv", parts=["-m", "venv", ".venv"]), "python:3.12-slim", False),
    (Command("npm install", AUTO, kind="npm", parts=["install"]), "node:20-slim", True),
    (Command("npm test", AUTO, kind="npm", parts=["test"]), "node:20-slim", False),
    (Command("node app.js", AUTO, kind="smoke", parts=["app.js"]), "node:20-slim", False),
    (Command("go test ./...", AUTO, kind="", parts=["test", "./..."], program="go"), "golang:1.22", False),
])
def test_images_and_network_per_command(project, command, image, network):
    argv, got_image, got_network = sandbox.container_command(command, project)
    assert (got_image, got_network) == (image, network)


def test_local_node_tools_use_npx_and_some_commands_stay_here(project):
    (project / "node_modules" / ".bin").mkdir(parents=True)
    (project / "node_modules" / ".bin" / "tsc").write_text("")
    argv, image, _ = sandbox.container_command(Command("tsc", AUTO, parts=["--noEmit"], program="tsc"), project)
    assert argv == ["npx", "--no-install", "tsc", "--noEmit"] and image == "node:20-slim"
    assert sandbox.container_command(Command("git status", AUTO, kind="git", parts=["status"]), project) is None
    assert sandbox.container_command(Command("./gradlew build", AUTO, parts=["build"], program="./gradlew"),
                                     project) is None
    assert sandbox.container_command(Command("make", AUTO, parts=[], program="make"), project) is None


def test_docker_status_needs_a_running_daemon():
    def runner(argv, **kw):
        return SimpleNamespace(returncode=1, stdout="")
    assert sandbox.docker_status(runner=runner, which=lambda n: "/usr/bin/docker") == \
        (False, "Docker chưa chạy (mở Docker Desktop / dịch vụ docker)")
    sandbox._STATUS.clear()
    assert sandbox.docker_status(runner=lambda argv, **kw: SimpleNamespace(returncode=0, stdout="27.0\n"),
                                 which=lambda n: "/usr/bin/docker") == (True, "")
    assert sandbox.docker_status(runner=lambda *a, **k: pytest.fail("cached"), which=lambda n: None) == (True, "")


def test_run_agent_marks_commands_that_ran_in_docker():
    from hub.agents.run.graph import render_results
    text = render_results("/p", [{"cmd": "python -m pytest", "ok": True, "skipped": False, "seconds": 2.0,
                                  "output": "", "sandbox": "python:3.12-slim"}])
    assert "🐳 python:3.12-slim" in text


def test_doctor_reports_the_sandbox(monkeypatch):
    assert sandbox.describe_status()[0] == "skip"
    monkeypatch.setenv("HUB_SANDBOX", "docker")
    monkeypatch.setattr(sandbox, "docker_status", lambda: (False, "máy chưa cài Docker"))
    level, text = sandbox.describe_status()
    assert level == "warn" and "chạy trực tiếp" in text
    assert Path(sandbox.__file__).name == "sandbox.py"


def test_in_docker_a_missing_host_venv_does_not_matter_but_the_allowlist_does(project, monkeypatch):
    monkeypatch.setenv("HUB_SANDBOX", "docker")
    monkeypatch.setattr(sandbox, "docker_status", lambda: (True, ""))
    ran = []
    monkeypatch.setattr(commands, "run_process", lambda argv, cwd, timeout, env: ran.append(argv) or (0, "ok", 1.0))
    install = Command("pip install requests", AUTO, kind="install", parts=["-m", "pip", "install", "requests"])
    assert run_command(install, project, 60)["sandbox"] == "python:3.12-slim" and ran      # no host .venv needed
    ran.clear()
    odd = Command("python -m evil", AUTO, kind="check", parts=["-m", "evil"])
    result = run_command(odd, project, 60)
    assert result["skipped"] and "allowlist" in result["output"] and not ran
