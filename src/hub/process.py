"""Run a program and wait for it: a time limit and /stop that end it together with everything it started.

``subprocess.run(capture_output=True)`` does neither. It ignores /stop, and after its time limit it kills only the program
itself, then waits for the pipe that the program's children still hold (npm → node, git → a hook): a hung test could keep
the hub waiting for ever. Here the output goes to temporary files, and the whole process tree is ended.
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from . import cancel


@dataclass
class Done:
    code: int | None            # None = ended at the time limit
    out: str
    err: str                    # "" when merged into out
    seconds: float


def kill_tree(proc: subprocess.Popen) -> None:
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
        proc.wait(timeout=10)
    except (OSError, subprocess.TimeoutExpired):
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


def _text(file) -> str:
    file.seek(0)
    return file.read().decode("utf-8", errors="replace").replace("\r\n", "\n")


def run(argv: list[str], cwd: str | Path, timeout: float, env: dict[str, str] | None = None, input: str = "",
        merge: bool = True, stoppable: bool = True) -> Done:
    """OSError when the program cannot be started; ``cancel.Stopped`` on /stop (unless not ``stoppable``: a step that
    would leave files half changed runs to its end). ``merge``: stderr in the order it was written, inside ``out``."""
    flags = {}
    if sys.platform == "win32":
        flags["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        flags["start_new_session"] = True
    started = time.monotonic()
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err, tempfile.TemporaryFile() as given:
        if input:
            given.write(input.encode("utf-8"))
            given.seek(0)
        proc = subprocess.Popen([str(a) for a in argv], cwd=str(cwd), stdin=given if input else subprocess.DEVNULL, stdout=out,
                                stderr=subprocess.STDOUT if merge else err, env=env, **flags)
        try:
            code: int | None = _wait(proc, timeout) if stoppable else proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            kill_tree(proc)
            code = None
        except BaseException:                                   # /stop, Ctrl+C: nothing may keep running behind it
            kill_tree(proc)
            raise
        return Done(code, _text(out), "" if merge else _text(err), time.monotonic() - started)
