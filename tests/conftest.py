"""Keep the test-suite independent of the developer's real .env and shell.

`hub.config` loads `.env` on import, so settings such as HUB_WORKSPACE_ROOTS (several projects) would
otherwise leak into tests that expect "the current directory is the only project".
"""
import ntpath
import re
import sys

import pytest

# Tests must never act on the developer's computer: open a page or a program, press a key, lock it, shut it down.
# An audit hook sees every route to these, also a function kept as a default argument, which monkeypatch misses.
_PROGRAMS = {"explorer", "shutdown", "rundll32", "gtk-launch", "xdg-open", "playerctl", "loginctl", "pmset", "osascript", "chrome", "msedge"}
_SCRIPTS = re.compile(r"AppsFolder|MediaTransport|SetSuspendState|LockWorkStation", re.IGNORECASE)


def _leave_the_computer_alone(event: str, args: tuple) -> None:
    if event in {"webbrowser.open", "os.startfile"}:
        raise RuntimeError(f"a test tried to open {args[0]} for real")
    if event == "ctypes.dlsym" and args[1] in {"keybd_event", "SendInput", "LockWorkStation", "SetSuspendState", "SetForegroundWindow", "mouse_event"}:
        raise RuntimeError(f"a test tried to call {args[1]} for real")
    if event == "subprocess.Popen":
        argv = [args[1]] if isinstance(args[1], str) else [str(a) for a in args[1] or [args[0]]]
        program = ntpath.splitext(ntpath.basename(argv[0].split('" ')[0].strip('"')))[0].lower()
        if program in _PROGRAMS or program == "systemctl" and "suspend" in argv or program in {"powershell", "pwsh"} and _SCRIPTS.search(" ".join(argv)):
            raise RuntimeError(f"a test tried to run {argv} for real")


sys.addaudithook(_leave_the_computer_alone)


@pytest.fixture(autouse=True)
def _isolate_hub_env(monkeypatch, tmp_path_factory):
    monkeypatch.delenv("HUB_WORKSPACE_ROOTS", raising=False)
    monkeypatch.delenv("HUB_PROJECT_SCAN_DEPTH", raising=False)
    monkeypatch.setenv("HUB_SANDBOX", "host")                 # the developer's Docker must not run the tests' commands; test_gate.py has the other modes
    monkeypatch.setenv("HUB_DATA_DIR", str(tmp_path_factory.mktemp("hub-data")))
    monkeypatch.setenv("HUB_BACKUP_DIR", str(tmp_path_factory.mktemp("hub-backup")))
    monkeypatch.setattr("hub.background.SLOW", [])            # a thread that outlives its test would see the real data folder


@pytest.fixture(autouse=True)
def _no_installed_apps(monkeypatch):
    """"mở zalo" must not depend on what the developer has installed, nor look at or raise their windows."""
    monkeypatch.setattr("hub.desktop.installed_apps", lambda **_k: [])
    monkeypatch.setattr("hub.player.available", lambda: False)
    monkeypatch.setattr("hub.windows.supported", lambda: False)
