"""Keep the test-suite independent of the developer's real .env and shell.

`hub.config` loads `.env` on import, so settings such as HUB_WORKSPACE_ROOTS (several projects) would
otherwise leak into tests that expect "the current directory is the only project".
"""
import os

import pytest

from hub.evals.fake_pc import forbid

# Tests must never act on the developer's computer: open a page or a program, press a key, lock it, shut it down.
forbid()


@pytest.fixture(autouse=True)
def _isolate_hub_env(monkeypatch, tmp_path_factory):
    monkeypatch.delenv("HUB_WORKSPACE_ROOTS", raising=False)
    monkeypatch.delenv("HUB_PROJECT_SCAN_DEPTH", raising=False)
    for name in ("GROQ_API_KEY", "OPENROUTER_API_KEY", "HUB_FALLBACK"):      # the developer's keys would add models to every pool
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HUB_SANDBOX", "host")                 # the developer's Docker must not run the tests' commands; test_gate.py has the other modes
    monkeypatch.setenv("HUB_RESEARCH_PACKAGES", "false")      # no question of a test goes to PyPI
    monkeypatch.setenv("HUB_DATA_DIR", str(tmp_path_factory.mktemp("hub-data")))
    monkeypatch.setenv("HUB_BACKUP_DIR", str(tmp_path_factory.mktemp("hub-backup")))
    monkeypatch.setattr("hub.background.SLOW", [])            # a thread that outlives its test would see the real data folder


@pytest.fixture(autouse=True)
def _no_installed_apps(monkeypatch):
    """"mở zalo" must not depend on what the developer has installed, nor look at or raise their windows."""
    monkeypatch.setattr("hub.desktop.installed_apps", lambda **_k: [])
    monkeypatch.setattr("hub.player.available", lambda: False)
    monkeypatch.setattr("hub.windows.supported", lambda: False)
    monkeypatch.setattr("hub.machine.supported", lambda: False)


def pytest_terminal_summary(terminalreporter):
    """On GitHub: name the failed tests in the annotations of the run, which can be read without signing in."""
    if os.getenv("GITHUB_ACTIONS") != "true":
        return
    for report in (terminalreporter.stats.get("failed", []) + terminalreporter.stats.get("error", []))[:9]:
        text = str(report.longrepr)[-1500:].replace("%", "%25").replace("\r", "").replace("\n", "%0A")
        terminalreporter.write_line(f"::error title={report.nodeid.replace('::', ' > ')}::{text}")
