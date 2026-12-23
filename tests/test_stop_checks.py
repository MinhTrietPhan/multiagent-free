"""/stop and time limits reach the checks and git too, with everything they started."""
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from hub import cancel
from hub.agents.code import gate
from hub.agents.code.tools import _clean_env
from hub.agents.git import ops

# A program that starts another one: the child keeps the output open after the parent is gone
PARENT = """import subprocess, sys, time
print("started", flush=True)
subprocess.Popen([sys.executable, "-c", "import time\\nfor _ in range(120):\\n    open('beat.txt', 'a').write('x'); time.sleep(0.1)"])
time.sleep(12)
"""


def stop_after(seconds):
    threading.Timer(seconds, cancel.stop).start()


def test_stop_ends_a_check_that_is_running(tmp_path):
    (tmp_path / "slow.py").write_text(PARENT)
    begin = time.monotonic()
    with pytest.raises(cancel.Stopped), cancel.turn("t"):
        stop_after(0.8)
        gate.execute([sys.executable, "slow.py"], tmp_path, 60, _clean_env())
    assert time.monotonic() - begin < 9


def test_the_time_limit_does_not_wait_for_what_the_check_started(tmp_path):
    (tmp_path / "slow.py").write_text(PARENT)
    begin = time.monotonic()
    done = gate.execute([sys.executable, "slow.py"], tmp_path, 2, _clean_env())
    assert done.returncode is None and time.monotonic() - begin < 9
    beat = tmp_path / "beat.txt"
    before = beat.stat().st_size
    time.sleep(0.7)
    assert before and beat.stat().st_size == before            # the child was ended as well


def test_a_check_keeps_its_whole_output(tmp_path):
    (tmp_path / "many.py").write_text("for i in range(3000): print('line', i)\nimport sys; print('bad', file=sys.stderr); sys.exit(3)\n")
    done = gate.execute([sys.executable, "many.py"], tmp_path, 60, _clean_env())
    assert done.returncode == 3 and done.output.startswith("line 0\nline 1\n") and done.output.endswith("bad")
    with pytest.raises(OSError):
        gate.execute([str(tmp_path / "no-such-program")], tmp_path, 5, _clean_env())


# --------------------------------------------------------------------- git
pytest_git = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")


@pytest.fixture
def hooked(tmp_path):
    """A repository whose pre-commit hook takes `seconds` (written by the test)."""
    root = tmp_path / "repo"
    root.mkdir()
    def git(*args):
        return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=True).stdout.strip()
    git("init", "-q", "-b", "main")
    for key, value in (("user.email", "dev@example.com"), ("user.name", "Dev"), ("commit.gpgsign", "false"), ("core.hooksPath", ".git/hooks")):
        git("config", key, value)
    (root / "a.py").write_text("x = 1\n")
    git("add", "-A")
    git("commit", "-q", "-m", "Initial")
    def hook(seconds):
        path = root / ".git" / "hooks" / "pre-commit"
        path.parent.mkdir(exist_ok=True)
        path.write_text(f"#!/bin/sh\nsleep {seconds}\n", newline="\n")
        path.chmod(0o755)
    return root, git, hook


@pytest_git
def test_stop_ends_a_commit_and_leaves_the_repository_usable(hooked):
    root, git, hook = hooked
    hook(12)
    (root / "a.py").write_text("x = 2\n")
    begin = time.monotonic()
    with pytest.raises(cancel.Stopped), cancel.turn("t"):
        stop_after(1.5)
        ops.run("git", ["commit", "-q", "-m", "Slow", "--", "a.py"], root, timeout=60)       # holds index.lock meanwhile
    assert time.monotonic() - begin < 11
    assert not (root / ".git" / "index.lock").exists()
    assert git("log", "-1", "--format=%s") == "Initial" and git("status", "--porcelain") in {"M a.py", "M  a.py"}
    git("add", "-A")


@pytest_git
def test_a_time_limit_ends_the_hook_too(hooked):
    root, _git, hook = hooked
    hook(12)
    (root / "a.py").write_text("x = 2\n")
    begin = time.monotonic()
    code, text = ops.run("git", ["commit", "-q", "-am", "Slow"], root, timeout=1)
    assert code == 124 and "quá thời gian" in text and time.monotonic() - begin < 11


@pytest_git
def test_another_programs_lock_is_left_alone(hooked):
    root, _git, hook = hooked
    lock = root / ".git" / "index.lock"
    lock.write_text("")
    import os
    os.utime(lock, (time.time() - 60, time.time() - 60))
    code, _text = ops.run("git", ["commit", "-q", "-am", "x"], root)
    assert code != 0 and lock.exists()


@pytest_git
def test_commit_has_time_for_hooks_and_input_reaches_git(hooked):
    root, git, _hook = hooked
    (root / "a.py").write_text("x = 3\n")
    plan = ops.plan_commit(ops.repo_info(root), "Sửa số x", False).as_dict()
    assert plan["steps"][-1]["timeout"] >= 300
    assert "## Git · xong" in ops.execute(plan) and Path(root / "a.py").exists()
    out = subprocess.run(["git", "-C", str(root), "log", "-1", "--format=%s"], capture_output=True, check=True).stdout
    assert out.decode("utf-8").strip() == "Sửa số x"


@pytest_git
def test_stop_waits_for_a_step_that_must_not_be_cut_in_half(hooked):
    root, _git, _hook = hooked
    with cancel.turn("t"):
        cancel.stop()
        assert ops.run("git", ["switch", "-c", "other"], root)[0] == 0
