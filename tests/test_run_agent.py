from pathlib import Path
"""/run: commands run in the project folder with the Code Agent's tiers, 0 Gemini requests."""

import pytest
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

from hub.agents.run import plan as rp
from hub.agents.run.graph import build_run_graph
from hub.agents.code.commands import AUTO, SMOKE_SECONDS


class Settings:
    command_timeout = 120


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / "proj"
    root.mkdir()
    (root / "requirements.txt").write_text("", encoding="utf-8")
    monkeypatch.setenv("HUB_WORKSPACE_ROOTS", str(tmp_path))
    monkeypatch.setenv("HUB_DATA_DIR", str(tmp_path / "data"))
    return root


def run(root, text, answers=()):
    graph = build_run_graph(checkpointer=MemorySaver(), settings_loader=Settings)
    config = {"configurable": {"thread_id": "t"}}
    out = graph.invoke({"messages": [HumanMessage(text)], "active_project_root": str(root)}, config)
    asked = []
    for answer in answers:
        assert "__interrupt__" in out, "expected a question"
        asked.append(out["__interrupt__"][0].value)
        out = graph.invoke(Command(resume=answer), config)
    assert "__interrupt__" not in out, "unexpected question"
    return out["messages"][-1].content, asked


@pytest.mark.parametrize("text, expected", [
    ("/run pytest -x", ("pytest -x", "")),
    ("npm test trong agent-hub", ("npm test", "agent-hub")),
    ("python main.py @ dự án shop", ("python main.py", "shop")),
    ("", ("", "")),
])
def test_split_target(text, expected):
    assert rp.split_target(text) == expected


def test_shortcuts_find_the_projects_own_commands(project):
    (project / "test_calc.py").write_text("def test_x():\n    assert True\n", encoding="utf-8")
    (project / "package.json").write_text('{"scripts": {"test": "vitest run", "build": "vite build"}}', encoding="utf-8")
    assert rp.expand("test", project) == (["npm test", "python -m pytest"][::-1], "test")
    assert rp.expand("", project)[0][0] == "python -m pytest"
    assert rp.expand("build", project) == (["npm run build"], "build")
    assert rp.expand("install", project) == (["pip install -r requirements.txt", "npm install"], "install")
    assert rp.expand("chạy test giúp tôi", project)[1] == "test"
    assert rp.expand("làm gì đó", project) == ([], "unclear")
    assert rp.expand("$ pytest -k login\nnpm run lint", project)[0] == ["python -m pytest -k login", "npm run lint"]


def test_a_program_gets_the_full_timeout_but_a_window_only_a_bounded_start(project):
    (project / "main.py").write_text("print('hi')\n", encoding="utf-8")
    (project / "game.py").write_text("import tkinter\ntkinter.Tk().mainloop()\n", encoding="utf-8")
    script, window = rp.classify(["python main.py", "python game.py"], project)
    assert script.tier == AUTO and script.timeout == 0
    assert window.timeout == SMOKE_SECONDS


def test_tests_run_at_once_and_show_the_result(project):
    (project / "test_calc.py").write_text("def test_ok():\n    assert 1 + 1 == 2\n", encoding="utf-8")
    reply, asked = run(project, "test")
    assert asked == [] and "✅ `python -m pytest`" in reply and "1 passed" in reply


def test_a_failing_command_shows_its_output_and_points_to_code(project):
    (project / "test_calc.py").write_text("def test_bad():\n    assert 1 + 1 == 3\n", encoding="utf-8")
    reply, _ = run(project, "pytest")
    assert "❌" in reply and "assert (1 + 1) == 3" in reply and "/code" in reply


def test_a_script_runs_with_its_output(project):
    (project / "main.py").write_text("print('Xin chào từ main')\n", encoding="utf-8")
    reply, _ = run(project, "python main.py")
    assert "✅ `python main.py`" in reply and "Xin chào từ main" in reply


def test_installs_wait_for_a_yes_and_no_runs_nothing(project):
    reply, asked = run(project, "pip install requests", answers=["n"])
    assert "python -m venv .venv" in asked[0] and "pip install requests" in asked[0]
    assert reply.count("bạn không cho phép") == 2 and not (project / ".venv").exists()


def test_refused_commands_never_run(project):
    (project / "keep.txt").write_text("x", encoding="utf-8")
    reply, asked = run(project, "rm -rf keep.txt")
    assert asked == [] and "Không chạy lệnh nào" in reply and (project / "keep.txt").exists()
    reply, _ = run(project, "python main.py && del keep.txt")
    assert "cú pháp shell" in reply


def test_nothing_to_run_and_unclear_requests_explain_themselves(project):
    reply, _ = run(project, "build")
    assert "Không tìm thấy lệnh build" in reply
    reply, _ = run(project, "làm gì đó đi")
    assert "Không hiểu" in reply


def test_outside_the_workspace_is_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("HUB_WORKSPACE_ROOTS", str(tmp_path / "ws"))
    monkeypatch.setenv("HUB_DATA_DIR", str(tmp_path / "data"))
    (tmp_path / "ws").mkdir()
    (tmp_path / "other").mkdir()
    reply, asked = run(tmp_path / "other", "test", ["n"])              # a new folder: asked once
    assert asked[0].startswith("🔐 Cho phép") and "chưa cho phép" in reply


def test_too_broad_folder_is_never_offered(tmp_path, monkeypatch):
    from hub.workspace import confirm, too_broad
    assert too_broad(Path(tmp_path.anchor)) and too_broad(Path.home())
    ok, note = confirm(Path.home(), ask=lambda _: "y")
    assert not ok and "người dùng" in note


@pytest.mark.parametrize("text, routed", [
    ("pytest -x", True), ("npm run build", True), ("pip install -e .", True), ("python main.py", True),
    ("$ npm test", True), ("go build ./...", True), ("make", True), ("chạy test giúp tôi", True),
    ("python là gì", False), ("pip install là gì?", False), ("make me a game", False), ("go to the store", False),
    ("chạy thử game", False), ("npm là gì", False),
])
def test_a_bare_command_line_goes_to_run(text, routed):
    from hub.registry import AGENTS
    from hub.supervisor import keyword_route
    assert (keyword_route(text, [a.name for a in AGENTS]) == "run") is routed


def test_bare_run_means_test():
    from hub.registry import default_request
    assert default_request("run") == "test"
