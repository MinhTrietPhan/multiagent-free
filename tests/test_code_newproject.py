"""Code Agent: building a NEW project in a new folder, and running commands Claude-Code style."""
import shutil
from pathlib import Path

import pytest

from hub.agents.code import commands as cc
from hub.agents.code import newproject as npj
from hub.agents.code.commands import ASK, AUTO, DENY, classify_command
from hub.agents.code.newproject import check_new_root, detect_new_project, slugify, unique_target
from hub.agents.code.undo import list_backups, undo
from hub.agents.qa.project import workspace_roots
from hub.questions import COMMAND, TEXT, classify, looks_like_answer
from tests.test_code_agent import FakeLLM, cfg, make_app, modify, proposal

SNAKE = "code cho tôi dự án trò chơi con rắn đơn giản tạo thư mục ở desktop đi"
MAIN_OK = "def main():\n    print('ran ok')\n\n\nif __name__ == '__main__':\n    main()\n"


def create(path, content):
    return {"path": path, "action": "create", "content": content}


def new_proposal(main=MAIN_OK, commands=("python main.py",)):
    step = proposal(create("main.py", main), create("README.md", "# Rắn\n\nChạy: python main.py\n"))
    step["commands"] = list(commands)
    return step


@pytest.fixture
def desk(tmp_path, monkeypatch):
    desktop = tmp_path / "Desktop"
    desktop.mkdir()
    work = tmp_path / "work"
    (work / "agent-hub").mkdir(parents=True)
    (work / "agent-hub" / "pyproject.toml").write_text('[project]\nname = "agent-hub"\n')
    monkeypatch.setattr(npj, "desktop_dir", lambda: desktop)
    import hub.agents.code.graph as graph
    monkeypatch.setattr(graph, "desktop_dir", lambda: desktop)
    monkeypatch.chdir(work / "agent-hub")
    monkeypatch.setenv("HUB_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("HUB_WORKSPACE_ROOTS", str(work))
    monkeypatch.setattr(cc, "SMOKE_SECONDS", 3)
    return desktop


def run(app, text, answers=(), thread="t"):
    from hub.cli import run_turn
    said, it = [], iter(answers)
    reply = run_turn(app, text, cfg(thread), ask=lambda _: next(it), say=said.append, forced="code")
    return reply, [q for q in said if classify(q) != TEXT]          # the questions, in order


# ----------------------------------------------------------------------------- detection
@pytest.mark.parametrize("text, name, where", [
    (SNAKE, "tro-choi-con-ran", "desktop"),
    ("làm cho tôi game rắn ở desktop", "game-ran", "desktop"),
    ("tạo dự án mới tên snake-game", "snake-game", ""),
    ("create a new project called demo-api on desktop", "demo-api", "desktop"),
    ("xây dựng ứng dụng quản lý chi tiêu", "ung-dung-quan-ly-chi-tieu", ""),
])
def test_new_project_requests_are_detected(text, name, where, desk):
    found = detect_new_project(text, [])
    assert found and found.name == name and found.where == where
    if where == "desktop":
        assert found.parent == desk


@pytest.mark.parametrize("text", [
    "viết test cho app", "tạo file config.py", "thêm hàm x vào dự án agent-hub", "code cho tôi dự án agent hub thêm hàm",
    "tạo thư mục utils", "tạo app flask trong dự án này", "bạn có thể code ra được 1 dự án không",
    "viết giúp tôi hàm đảo ngược chuỗi",
])
def test_work_on_existing_code_is_not_a_new_project(text):
    assert detect_new_project(text, [Path("D:/x/agent-hub")]) is None


def test_explicit_parent_path_and_folder(tmp_path):
    found = detect_new_project(f"tạo dự án ở {tmp_path / 'snake2'} nhé", [])
    assert found.parent == tmp_path and found.name == "snake2"
    found = detect_new_project(f"tạo một website bán hàng tại {tmp_path}", [])
    assert found.parent == tmp_path and found.name == "website-ban-hang"


def test_existing_folder_gets_a_suffix_and_protected_places_are_refused(tmp_path):
    (tmp_path / "game").mkdir()
    (tmp_path / "game" / "x.txt").write_text("x")
    assert unique_target(tmp_path, "game").name == "game-2"
    (tmp_path / "empty").mkdir()
    assert unique_target(tmp_path, "empty").name == "empty"          # an empty folder can be used
    with pytest.raises(PermissionError):
        check_new_root(Path(__file__).resolve().parents[1] / "src" / "newthing")   # inside agent-hub
    with pytest.raises(FileExistsError):
        check_new_root(tmp_path / "game")
    assert slugify("Trò chơi Đua xe!") == "tro-choi-dua-xe"


# ----------------------------------------------------------------------------- full flow
def test_snake_project_is_created_only_after_approval(desk, tmp_path):
    llm = FakeLLM([new_proposal()])
    app = make_app(llm, tmp_path)
    target = desk / "tro-choi-con-ran"
    seen = []

    def check_before(question):
        seen.append(target.exists())
        return "y"
    from hub.cli import run_turn
    reply = run_turn(app, SNAKE, cfg(), ask=check_before, say=lambda *_: None, forced="code")
    assert seen == [False]                                       # nothing on disk while asking
    assert (target / "main.py").read_text() == MAIN_OK and (target / "README.md").is_file()
    assert "Dự án mới" in reply and "✓ `python main.py`" in reply and "Chạy: cd" in reply
    assert target.resolve() in workspace_roots()                 # later requests, /undo, VS Code accept it
    assert "DỰ ÁN MỚI" in llm.proposal_prompts[0]
    assert llm.proposal_keys[0] == "code_strong"


def test_declined_new_project_creates_nothing(desk, tmp_path):
    app = make_app(FakeLLM([new_proposal()]), tmp_path)
    reply, asked = run(app, SNAKE, ["n"])
    assert "Tạo dự án MỚI tại" in asked[0] and str(desk / "tro-choi-con-ran") in asked[0]
    assert not (desk / "tro-choi-con-ran").exists() and "đã huỷ" in reply


def test_follow_up_goes_to_the_new_project_and_undo_removes_the_folder(desk, tmp_path):
    llm = FakeLLM([new_proposal(), proposal(modify("print('ran ok')", "print('ran ok, score 0')", path="main.py"))])
    app = make_app(llm, tmp_path)
    run(app, SNAKE, ["y"])
    target = desk / "tro-choi-con-ran"
    run(app, "thêm điểm số vào game", ["y"])
    assert "score 0" in (target / "main.py").read_text()
    backups = list_backups(target, base=tmp_path / "bk")           # newest first
    assert len(backups) == 2 and backups[-1].created_dirs
    for backup in backups:
        result = undo(backup)
        assert result.ok, result.message
    assert not target.exists(), [p.name for p in target.iterdir()]


def test_location_is_asked_when_the_message_does_not_say(desk, tmp_path):
    app = make_app(FakeLLM([new_proposal()]), tmp_path)
    reply, asked = run(app, "tạo dự án mới tên demo", ["1", "y"])
    assert "Tạo dự án mới `demo` ở đâu?" in asked[0] and "1. Desktop" in asked[0]
    assert (desk / "demo" / "main.py").is_file()


# ----------------------------------------------------------------------------- commands
@pytest.mark.parametrize("text, tier, kind", [
    ("python main.py", AUTO, "smoke"), ("python src/app.py --fast", AUTO, "smoke"),
    ("python -m pytest -q tests/test_x.py", AUTO, "check"),
    ("python -m venv .venv", ASK, "venv"), ("pip install -r requirements.txt", ASK, "install"),
    ("python -m pip install pygame", ASK, "install"), ("npm install", ASK, "npm"), ("npm run dev", ASK, "npm"),
    ("git init", ASK, "git"),
    ("pip install -r requirements.txt && python main.py", DENY, ""), ("python main.py | tee log", DENY, ""),
    ("python C:/x/evil.py", DENY, ""), ("python ../evil.py", DENY, ""), ("rm -rf .", DENY, ""),
    ("python -c print(1)", DENY, ""), ("git push", DENY, ""), ("powershell -c dir", DENY, ""),
    ("pip install --index-url http://x pygame", DENY, ""), ("python -m venv C:/hub-env", DENY, ""),
])
def test_command_tiers(text, tier, kind, tmp_path):
    command = classify_command(text, tmp_path)
    assert command.tier == tier, command.reason
    if kind:
        assert command.kind == kind


def test_pip_never_installs_into_the_hub_python(tmp_path):
    command = classify_command("pip install pygame", tmp_path)
    argv, why = cc.argv_for(command, tmp_path)
    assert argv is None and ".venv" in why
    result = cc.run_command(command, tmp_path, 30)
    assert result["skipped"] and "không cài vào môi trường Python của hub" in result["output"]


def test_smoke_run_of_a_program_that_never_exits_counts_as_ok(tmp_path, monkeypatch):
    monkeypatch.setattr(cc, "SMOKE_SECONDS", 2)
    (tmp_path / "game.py").write_text("import time\nprint('start')\nwhile True:\n    time.sleep(0.05)\n")
    result = cc.run_command(classify_command("python game.py", tmp_path), tmp_path, 30)
    assert result["ok"] and "không lỗi" in result["note"] and "start" in result["output"]
    (tmp_path / "ask.py").write_text("name = input('Tên? ')\n", encoding="utf-8")
    assert cc.run_command(classify_command("python ask.py", tmp_path), tmp_path, 30)["ok"]
    (tmp_path / "lib.py").write_text("import pygame_not_installed_xyz\n")
    missing = cc.run_command(classify_command("python lib.py", tmp_path), tmp_path, 30)
    assert missing["skipped"] and "thiếu thư viện" in missing["note"]


def test_crash_on_smoke_run_goes_back_to_the_model(desk, tmp_path):
    broken = "def main():\n    print(1 / 0)\n\n\nif __name__ == '__main__':\n    main()\n"
    llm = FakeLLM([new_proposal(main=broken), proposal(modify("print(1 / 0)", "print('ran ok')", path="main.py"))])
    app = make_app(llm, tmp_path)
    reply, asked = run(app, SNAKE, ["y", "y"])
    assert "ZeroDivisionError" in llm.proposal_prompts[1]
    assert "print('ran ok')" in (desk / "tro-choi-con-ran" / "main.py").read_text()
    assert reply.count("✓ `python main.py`") == 1 and "✗ `python main.py`" in reply


def test_install_commands_ask_first_and_can_be_skipped(desk, tmp_path):
    step = new_proposal(commands=["python -m venv .venv", "pip install -r requirements.txt", "python main.py"])
    step["edits"].append(create("requirements.txt", "pygame\n"))
    app = make_app(FakeLLM([step]), tmp_path)
    reply, asked = run(app, SNAKE, ["y", "n"])
    assert classify(asked[1]) == COMMAND and "python -m venv .venv" in asked[1]
    assert "Lệnh agent đề xuất" in asked[0] and "sẽ hỏi bạn trước" in asked[0]
    target = desk / "tro-choi-con-ran"
    assert not (target / ".venv").exists()
    assert "bạn chọn bỏ qua" in reply and "✓ `python main.py`" in reply


@pytest.mark.skipif(not shutil.which("git"), reason="git not installed")
def test_allowed_command_runs(desk, tmp_path):
    app = make_app(FakeLLM([new_proposal(commands=["git init"])]), tmp_path)
    run(app, SNAKE, ["y", "y"])
    assert (desk / "tro-choi-con-ran" / ".git").is_dir()


def test_command_question_answers():
    assert looks_like_answer(COMMAND, "y") and looks_like_answer(COMMAND, "bỏ qua")
    assert not looks_like_answer(COMMAND, "/code sửa hàm khác trong dự án")


# ----------------------------------------------------------------------------- interfaces
def test_vscode_session_shows_new_project_and_command_question(desk, tmp_path):
    from tests.test_vscode_server import make_session
    step = new_proposal(commands=["git init", "python main.py"])
    session = make_session(tmp_path, FakeLLM([step]))
    events = []
    session.send("c1", "/code " + SNAKE, events.append, root=str(Path.cwd()))
    approval = events[-1]
    assert approval["kind"] == "approval" and approval["new_project"] is True
    assert Path(approval["root"]) == desk / "tro-choi-con-ran"
    assert {c["action"] for c in approval["changes"]} == {"create"}
    events.clear()
    session.answer("c1", "y", events.append)
    command = events[-1]
    assert command["type"] == "question" and command["kind"] == COMMAND and "git init" in command["text"]
    events.clear()
    session.send("c1", "bỏ qua", events.append)                  # typed answer, not a new request
    assert events[-1]["type"] == "reply" and "bạn chọn bỏ qua" in events[-1]["text"]


def test_telegram_buttons_for_command_question():
    from hub.agents.code.commands import Command, render_command_question
    from hub.interfaces.telegram.buttons import buttons_for
    text = render_command_question([Command("pip install -r requirements.txt", ASK, "install", "cài thư viện")], "D:/x")
    assert buttons_for(text) == [[("▶ Cho phép", "y"), ("Bỏ qua", "n")]]


def test_pip_without_venv_gets_a_venv_first(tmp_path):
    from hub.agents.code.commands import classify_all
    items = classify_all(["pip install -r requirements.txt", "python main.py"], tmp_path)
    assert [c.text for c in items] == ["python -m venv .venv", "pip install -r requirements.txt", "python main.py"]


def test_skipped_install_makes_a_missing_library_a_skip_not_an_error(desk, tmp_path):
    main = "import sys\ntry:\n    import pygame_xyz_missing\nexcept ImportError:\n    print('cần cài pygame')\n    sys.exit(1)\n"
    step = new_proposal(main=main, commands=["pip install -r requirements.txt", "python main.py"])
    llm = FakeLLM([step])
    app = make_app(llm, tmp_path)
    reply, _ = run(app, SNAKE, ["y", "n"])
    assert llm.calls == 1 and "hoàn tất" in reply and "thư viện chưa được cài" in reply
