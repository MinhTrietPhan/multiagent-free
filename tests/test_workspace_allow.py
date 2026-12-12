from pathlib import Path

from hub.agents.code.security import in_workspace
from hub.agents.qa.project import registered_roots
from hub.interfaces.telegram.buttons import buttons_for
from hub.questions import FOLDER, classify, looks_like_answer
from hub.workspace import allow_command, confirm, question, remember_folders


def test_allow_add_list_and_remove(tmp_path):
    folder = tmp_path / "web"
    folder.mkdir()
    assert not in_workspace(folder)
    assert "Đã cho phép" in allow_command(str(folder)) and in_workspace(folder)
    assert "đã được phép" in allow_command(str(folder))
    listing = allow_command("")
    assert str(folder.resolve()) in listing and "/allow bỏ" in listing
    assert "Đã bỏ" in allow_command("bỏ 1") and not in_workspace(folder)
    assert "không có trong" in allow_command("bỏ 5")
    assert "Không thấy" in allow_command(str(tmp_path / "missing"))


def test_refuse_without_ask_suggests_allow(tmp_path):
    ok, note = confirm(tmp_path)
    assert not ok and "/allow" in note
    ok, note = confirm(tmp_path, ask=lambda _: "có")
    assert ok and in_workspace(tmp_path)
    assert confirm(tmp_path, ask=lambda _: 1 / 0) == (True, "")          # already allowed: not asked again


def test_too_broad_is_refused_everywhere(tmp_path):
    assert "Không cho phép" in allow_command(str(Path.home()))
    assert remember_folders([str(Path.home()), str(Path(tmp_path.anchor))]) == []
    assert registered_roots() == []


def test_vscode_folders_are_remembered(tmp_path, monkeypatch):
    from hub.interfaces.vscode.server import open_folders
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir(), b.mkdir()
    open_folders(f"{a};{b};{tmp_path / 'gone'}")
    assert in_workspace(a) and in_workspace(b) and len(registered_roots()) == 2
    open_folders(str(a))                                                  # opened again: not duplicated
    assert len(registered_roots()) == 2


def test_question_kind_and_buttons(tmp_path):
    text = question(tmp_path)
    assert classify(text) == FOLDER
    assert buttons_for(text) == [[("✅ Cho phép", "y"), ("❌ Không", "n")]]
    assert looks_like_answer(FOLDER, "y") and not looks_like_answer(FOLDER, "/code thêm hàm tính tổng vào utils")
