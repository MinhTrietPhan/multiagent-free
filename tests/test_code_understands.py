"""The Code Agent understands the user's own words: complaints, follow-ups, its last change, pages that do not work."""
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from langchain_core.messages import HumanMessage
from test_code_agent import ADD_SUB, FakeLLM, make_app, modify, project, proposal, run, write_settings  # noqa: F401

from hub.agents.code import followup, page_check
from hub.agents.code import tools as ct
from hub.supervisor import keyword_route

NAMES = ["chat", "code", "qa", "research", "search", "run", "git", "web", "browse", "data", "context"]


def _chromium_ready() -> bool:
    try:
        import playwright  # noqa: F401
    except ImportError:
        return False
    from hub.doctor import _chromium_installed
    return _chromium_installed()


browser = pytest.mark.skipif(not _chromium_ready(), reason="Playwright/Chromium chưa cài")


# --------------------------------------------------------------------------- complaints and follow-ups
@pytest.mark.parametrize("text", [
    "hiện các nút nhưng không bấm được", "rắn không ăn được thức ăn và chạm vào chướng ngại vật cũng không bị gì",
    "vẫn không ăn được táo bạn ơi", "có khác gì mấy đâu còn bị lỗi không ăn được táo", "mở lên là tắt liền",
    "sửa xong mở lên không chạy luôn mà", "sao giảm giá 10% mà tổng tiền ra sai vậy", "nhập sai mk vẫn vào được kìa",
    "bam nut khong co gi xay ra", "chua duoc", "vẫn vậy à", "điểm không tăng", "chữ đè lên nhau", "nó đứng im luôn"])
def test_a_complaint_in_the_users_words(text):
    assert followup.complains(text)
    assert keyword_route(text, NAMES, "code") == "code" and keyword_route(text, NAMES, "chat", in_project=True) == "code"


@pytest.mark.parametrize("text", [
    "thêm nút dark mode", "code này chạy sao", "chạy thử xem", "tôi không biết làm được không", "lỗi 404 là gì",
    "thêm kiểm tra để không bị lỗi khi rỗng", "vừa nãy bạn sửa gì vậy nói ngắn thôi", "alo",
    "tôi không muốn mất dữ liệu được không", "bạn có thể dùng lệnh để tắt máy không"])
def test_not_a_complaint(text):
    assert not followup.complains(text)


@pytest.mark.parametrize("text", ["thêm nút bật tắt pháo hoa với đổi màu nền", "ừ sửa đi", "ok làm đi", "cho nó chạy nhanh hơn chút",
                                  "à thôi bỏ cái sửa tên đi", "vậy thêm cho nó in ra từng món nữa"])
def test_the_next_step_goes_back_to_the_code_agent(text):
    assert keyword_route(text, NAMES, "code") == "code"
    assert keyword_route(text, NAMES, "qa", in_project=True) == "code"
    assert keyword_route(text, NAMES, "chat") != "code"


@pytest.mark.parametrize("text", ["youtube không chạy", "thêm lịch nhắc 7h sáng mai", "tăng âm lượng lên", "bỏ qua đi", "đổi 100 usd sang vnd",
                                  "sửa bài văn này giúp tôi", "xoá video vừa tải", "giờ chạy game sao", "cảm ơn nha",
                                  "vừa nãy bạn sửa gì vậy nói ngắn thôi"])
def test_other_things_after_a_code_answer_stay_out(text):
    assert keyword_route(text, NAMES, "code") != "code"


# --------------------------------------------------------------------------- the last change
def test_a_follow_up_sees_the_conversation_and_the_last_diff(project, tmp_path):  # noqa: F811
    write_settings(tmp_path, auto_run_tests=False)
    llm = FakeLLM([proposal(ADD_SUB), proposal(modify("return a - b", "return a - b - 0"))])
    app = make_app(llm, tmp_path)
    run(app, "thêm hàm sub vào src/calc.py", ["y"])
    assert "TRƯỚC ĐÓ" not in llm.proposal_prompts[0]                    # nothing came before the first request
    run(app, "vẫn chưa được, trừ ra sai", ["y"])
    prompt = llm.proposal_prompts[1]
    assert "TRƯỚC ĐÓ" in prompt and "thêm hàm sub vào src/calc.py" in prompt
    assert "<last_change>" in prompt and "+def sub(a, b):" in prompt
    assert prompt.index("<last_change>") < prompt.index("YÊU CẦU CỦA NGƯỜI DÙNG")




def test_done_is_an_answer_not_a_reason_to_sell_more(project, tmp_path):  # noqa: F811
    write_settings(tmp_path, auto_run_tests=False)
    more = {"analysis": "Hàm sub đã có và chạy đúng.", "edits": [], "question": "Bạn có muốn tôi thêm tính năng nào khác không?"}
    done = {"analysis": "Hàm sub đã có và chạy đúng.", "edits": [], "already_done": True}
    llm = FakeLLM([proposal(ADD_SUB), more, done, done, proposal(modify("return a - b", "return b - a"))])
    app = make_app(llm, tmp_path)
    run(app, "thêm hàm sub vào src/calc.py", ["y"])
    for _ in range(2):
        reply, said = run(app, "ừ sửa đi", [])
        assert reply.startswith("Phần này đã xong") and "chạy đúng" in reply and not said
    assert llm.calls == 3
    run(app, "vẫn chưa được, trừ ra sai", ["n"])                        # the user says it is not: asked again, not believed
    assert llm.calls == 5


def test_an_old_or_undone_change_is_told_apart(project, tmp_path):  # noqa: F811
    write_settings(tmp_path, auto_run_tests=False)
    run(make_app(FakeLLM([proposal(ADD_SUB)]), tmp_path), "thêm hàm sub vào src/calc.py", ["y"])
    base = tmp_path / "bk"
    assert "+def sub(a, b):" in followup.last_change(project, base) and followup.last_files(project, base) == ["src/calc.py"]
    assert followup.last_change(project, base, now=datetime.now() + timedelta(days=2)) == ""
    from hub.agents.code.undo import list_backups, undo
    assert undo(list_backups(project, base)[0]).ok
    told = followup.last_change(project, base)
    assert "HOÀN TÁC" in told and "+def sub" not in told and followup.last_files(project, base) == []


# --------------------------------------------------------------------------- nothing gets lost on the way
TODO = """<html><body><input id="inp"><button id="add">Thêm</button><ul id="list"></ul><script>
function save() {}
function render() {}
</script></body></html>
"""


def test_an_addition_may_not_replace_the_page_by_another_one(tmp_path):
    (tmp_path / "index.html").write_text(TODO, encoding="utf-8")
    other = "<html><body>" + '<input id="newName"><button id="rename">Đổi tên</button>\n' * 20 + "</body></html>"
    edit = [{"action": "replace", "path": "index.html", "content": other}]
    changes, errors, _ = ct.build_changes(tmp_path, edit, request="them ca sua ten nua")
    assert not changes and "làm MẤT" in errors[0] and "render" in errors[0]
    assert ct.build_changes(tmp_path, edit, request="thiết kế lại trang này")[0]       # asked for
    kept = [{**edit[0], "content": TODO.replace("function save", "function rename() {}\nfunction save")}]
    assert ct.build_changes(tmp_path, kept, request="them ca sua ten nua")[0]


def test_an_anchor_broken_over_lines_still_matches(tmp_path):
    line = "<script>function render(){const btn=document.createElement('button');btn.textContent='Xóa';btn.onclick=()=>{go();};}</script>\n"
    (tmp_path / "index.html").write_text(line, encoding="utf-8")
    old = "const btn=document.createElement('button');\nbtn.textContent='Xóa';\n"
    edit = [{"action": "modify", "path": "index.html", "old_str": old, "new_str": old + "btn.id='b';"}]
    changes, errors, warnings = ct.build_changes(tmp_path, edit)
    assert not errors and "btn.id='b';btn.onclick" in changes[0]["new_text"] and warnings
    (tmp_path / "a.py").write_text("if a:\n    first_value = 1; second = 2\n")
    edit = [{"action": "modify", "path": "a.py", "old_str": "first_value = 1;\nsecond = 2", "new_str": "x = 1"}]
    assert ct.build_changes(tmp_path, edit)[1]                              # spaces carry meaning in Python


def test_a_rewrite_may_not_squeeze_the_file_into_one_line(tmp_path):
    page = "<html><body>\n" + "\n".join(f"<p id='p{i}'>dòng {i}</p>" for i in range(30)) + "\n</body></html>\n"
    (tmp_path / "index.html").write_text(page, encoding="utf-8")
    edit = [{"action": "replace", "path": "index.html", "content": page.replace("\n", "") + "<p>mới</p>"}]
    assert "dồn cả file" in ct.build_changes(tmp_path, edit, request="thêm một dòng")[1][0]


def test_splitting_a_file_moves_code_and_loses_nothing(tmp_path):
    old = "\n\n".join(f"def part_{i}(x):\n    y = x + {i}\n    z = y * 2\n    return z" for i in range(20)) + "\n"
    (tmp_path / "library.py").write_text(old)
    facade = {"action": "replace", "path": "library.py", "content": "from parts import *  # noqa: F401,F403\n"}
    changes, errors, _ = ct.build_changes(tmp_path, [facade, {"action": "create", "path": "parts.py", "content": old}],
                                          plan_text="tách ra", request="file library dài quá tách ra cho gọn đi")
    assert not errors and {c["path"] for c in changes} == {"library.py", "parts.py"}
    half = old.split("def part_10")[0]
    moved = [facade, {"action": "create", "path": "parts.py", "content": half}]
    assert "part_10" in ct.build_changes(tmp_path, moved, plan_text="tách ra", request="tách ra")[1][0]    # half is gone
    assert "độ dài file cũ" in ct.build_changes(tmp_path, [facade], plan_text="tách ra", request="tách ra")[1][0]


def test_chat_that_only_prints_a_command_hands_the_work_over():
    from hub.agents.chat.graph import parse_handoff_block as parse
    targets = ["code", "research"]
    assert parse("```code\n/code loại bỏ chức năng sửa tên\n```", targets) == ("code", "")
    assert parse("`/research giá vàng hôm nay`", targets) == ("research", "giá vàng hôm nay")
    assert parse("Bạn gõ `/code sửa lỗi` nhé, tôi sẽ hỏi trước khi ghi.", targets) == ("", "")
    assert parse("/undo yes 12", targets) == ("", "")
    assert parse('```\nhandoff\n{"agent": "code", "task": "thêm thuế"}\n```', targets) == ("code", "thêm thuế")
    assert parse('```handoff\n{"agent": "code"}\n```', targets) == ("code", "")
    assert parse('{"agent": "research", "task": "giá vàng"}', targets) == ("research", "giá vàng")
    assert parse('Ví dụ: {"agent": "code"} là JSON.', targets) == ("", "")


@pytest.mark.parametrize("text", ["chạy thử xem", "vậy chạy lại đi", "chay thu game coi", "ok chạy thử đi nha", "test thử xem được chưa"])
def test_run_it_means_the_program_of_the_project(tmp_path, text):
    from hub.agents.run import plan
    (tmp_path / "app.py").write_text('if __name__ == "__main__":\n    print("chay")\n')
    assert plan.expand(text, tmp_path) == (["python app.py"], "try")
    assert keyword_route(text, NAMES, "code") == "run" and keyword_route(text, NAMES, "chat", in_project=True) == "run"
    assert keyword_route(text, NAMES, "chat") != "run"


@pytest.mark.parametrize("text", ["code này chạy sao", "giờ chạy game sao", "làm sao để chạy app này", "chạy cái này bằng lệnh gì"])
def test_how_to_run_is_answered_from_the_files(tmp_path, monkeypatch, text):
    """This sentence once became the command `code này chạy sao`, and VS Code opened."""
    from hub.agents.run import plan
    from hub.agents.run.graph import render_how
    assert keyword_route(text, NAMES, "chat", in_project=True) == "run"
    (tmp_path / "app.py").write_text('if __name__ == "__main__":\n    print("chay")\n')
    assert plan.expand(text, tmp_path) == (["python app.py"], "how")
    assert "python app.py" in render_how(tmp_path, ["python app.py"])
    (tmp_path / "app.py").unlink()
    (tmp_path / "index.html").write_text("<html><body>a</body></html>")
    assert "index.html" in render_how(tmp_path, []) and "không cần lệnh" in render_how(tmp_path, [])


@pytest.mark.parametrize("text,sentence", [("code nay chay sao", True), ("mở file này lên giúp tôi", True), ("pytest -k login", False),
                                           ("python bài1.py", False), ('git commit -m "sửa lỗi này"', False), ("code .", False)])
def test_a_sentence_is_not_a_command(tmp_path, text, sentence):
    from hub.agents.run.plan import is_sentence
    assert is_sentence(text) is sentence


@pytest.mark.parametrize("text", ["chạy thử nghiệm A/B là gì", "chạy thử youtube", "chạy bộ có tốt không"])
def test_not_a_wish_to_run_it(text):
    assert keyword_route(text, NAMES, "code") != "run"


# --------------------------------------------------------------------------- the draft of a project with its own .venv
def test_a_draft_runs_with_the_projects_own_venv(tmp_path, monkeypatch):
    """The copy's .venv is a link: the same Python under another path was refused, so no draft could ever pass."""
    monkeypatch.setenv("HUB_DATA_DIR", str(tmp_path / "data"))
    from hub.agents.code.shadow import Shadow
    root = tmp_path / "proj"
    rel = Path("Scripts/python.exe") if sys.platform == "win32" else Path("bin/python")
    (root / ".venv" / rel).parent.mkdir(parents=True)
    (root / "main.py").write_text("print(1)\n")
    if sys.platform == "win32":
        import shutil
        shutil.copy2(sys.executable, root / ".venv" / rel)
    else:                                                        # as `python -m venv` does it there
        (root / ".venv" / rel).symlink_to(sys.executable)
    plan = ct.plan_checks(root, ["main.py"])
    assert str(root / ".venv") in plan[0][0]
    monkeypatch.setattr(ct.subprocess, "run", lambda argv, **kw: ct.subprocess.CompletedProcess(argv, 0, "", ""))
    with Shadow(root) as sh:
        results = ct.run_checks(sh.root, plan, 30, ct.ToolBudget(10))
    assert [r["ok"] for r in results] == [True], results
    other = ct.run_checks(root, [[str(root / "main.py"), *plan[0][1:]]], 30, ct.ToolBudget(10))
    assert not other[0]["ok"] and "allowlist" in other[0]["output"]      # another program is still refused


def test_tests_next_to_the_code_run_on_the_draft(tmp_path, monkeypatch):
    """"nhớ là đừng làm hỏng gì": the tests that are there are run before the user is asked."""
    root = tmp_path / "gio"
    root.mkdir()
    (root / "cart.py").write_text("def total(items):\n    return sum(items)\n", encoding="utf-8")
    (root / "test_cart.py").write_text("from cart import total\n\n\ndef test_total():\n    assert total([1, 2]) == 3\n", encoding="utf-8")
    (root / "requirements.txt").write_text("", encoding="utf-8")
    monkeypatch.chdir(root)
    monkeypatch.setenv("HUB_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("HUB_WORKSPACE_ROOTS", raising=False)
    wrong = modify("return sum(items)", "return sum(items) + 1", path="cart.py")
    right = modify("return sum(items)", "return sum(items, 0)", path="cart.py")
    llm = FakeLLM([proposal(wrong), proposal(right)])
    reply, said = run(make_app(llm, tmp_path), "sửa hàm total trong cart.py cho gọn, đừng làm hỏng gì", ["y"])
    assert llm.calls == 2 and len(said) == 1 and "test_total" in llm.proposal_prompts[1]
    assert "sum(items, 0)" in (root / "cart.py").read_text(encoding="utf-8")
    (root / "test_camera.py").write_text("print('mở camera')\n", encoding="utf-8")
    assert not ct.has_pytest(root)                                         # pytest would import, that is run, this script


# --------------------------------------------------------------------------- the game that is played
GRID_GAME = '''import random
import pygame

pygame.init()
screen = pygame.display.set_mode((700, 500))
clock = pygame.time.Clock()


def main():
    state = "MENU"                                   # press ENTER to start
    x, y = 350, 260
    foodx, foody, score = 160, 260, 0
    while True:
        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                return
            if event.type == pygame.KEYDOWN and event.key == pygame.K_RETURN:
                state = "PLAYING"
        if state == "PLAYING":
            x -= 20
            if x < 0:
                x += 700
            if x == foodx and y == foody:
                score += 1
        pygame.display.flip()
        clock.tick(30)


main()
'''


@pytest.fixture
def grid_game(tmp_path, monkeypatch):
    import shutil
    root = tmp_path / "game"
    root.mkdir()
    (root / "main.py").write_text(GRID_GAME, encoding="utf-8")
    shutil.copytree(Path(__file__).parent / "fixtures" / "fakepygame" / "pygame", root / "pygame")
    (root / "requirements.txt").write_text("pygame\n", encoding="utf-8")
    monkeypatch.chdir(root)
    monkeypatch.setenv("HUB_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("HUB_WORKSPACE_ROOTS", raising=False)
    return root


def test_playing_finds_the_condition_that_can_never_be_true(grid_game):
    from hub.agents.code import game_probe
    assert game_probe.start_key(grid_game, "main.py") == "RETURN"
    result = game_probe.play(grid_game, "main.py", game_probe.keys_for("không ăn được táo", 3, start="RETURN"), 3)
    (found,) = game_probe.impossible(result)
    assert found.startswith("main.py:23: `if x == foodx and y == foody`") and "chia 20 dư 10" in found
    assert not list(grid_game.glob("__pycache__"))                        # watched code is never cached in the project
    (grid_game / "main.py").write_text(GRID_GAME.replace("x, y = 350", "x, y = 360"), encoding="utf-8")
    fixed = game_probe.play(grid_game, "main.py", game_probe.keys_for("", 3, start="RETURN"), 3)
    assert fixed.ran and game_probe.impossible(fixed) == [] and not any("foodx" in c["text"] for c in fixed.conds)


def test_the_fix_is_accepted_only_when_the_game_can_do_it(grid_game):
    wrong = modify("score += 1", "score += 2", path="main.py")
    right = modify("x, y = 350, 260", "x, y = 360, 260", path="main.py")
    llm = FakeLLM([proposal(wrong), proposal(right)])
    reply, said = run(make_app(llm, grid_game.parent), "vẫn không ăn được táo bạn ơi", ["y"])
    assert "không bao giờ đúng" in llm.proposal_prompts[0]                 # the cause, before any request
    assert llm.calls == 2 and len(said) == 1 and "hoàn tất" in reply       # the wrong draft never reached the user
    assert "360" in (grid_game / "main.py").read_text(encoding="utf-8")


def test_a_game_that_did_not_start_is_played_once_it_does(grid_game):
    """"vẫn không ăn được táo" on a file whose end is cut off: closing the bracket is not the fix."""
    broken = GRID_GAME + "\nprint((1\n"
    (grid_game / "main.py").write_text(broken, encoding="utf-8")
    starts = modify("print((1", "print(1)", path="main.py")
    right = modify("x, y = 350, 260", "x, y = 360, 260", path="main.py")
    llm = FakeLLM([proposal(starts), proposal(starts, right)])
    reply, said = run(make_app(llm, grid_game.parent), "vẫn không ăn được táo bạn ơi", ["y"])
    assert llm.calls == 2 and "không bao giờ đúng" in llm.proposal_prompts[1] and len(said) == 1
    assert "360" in (grid_game / "main.py").read_text(encoding="utf-8")


def test_a_split_that_moves_almost_nothing_goes_back_once(project, tmp_path):  # noqa: F811
    from hub.agents.code.tools import wants_split
    parts = ["import json\n\nLIMIT = 3\n"] + [f"\n\ndef part{n}(x):\n    y = x + {n}\n    z = y * 2\n    return z\n" for n in range(12)]
    (project / "src" / "big.py").write_text("".join(parts), encoding="utf-8")
    weak = proposal({"path": "src/data.py", "action": "create", "content": "LIMIT = 3\n"},
                    modify("LIMIT = 3\n", "from src.data import LIMIT\n", path="src/big.py"))
    names = ", ".join(f"part{n}" for n in range(8))
    good = proposal({"path": "src/parts.py", "action": "create", "content": "".join(parts[1:9]).lstrip()},
                    {"path": "src/big.py", "action": "replace", "content": f"import json\n\nfrom src.parts import {names}\n\nLIMIT = 3\n" + "".join(parts[9:])})
    llm = FakeLLM([weak, good])
    run(make_app(llm, tmp_path), "file src/big.py dài quá tách ra cho gọn đi", ["y"])
    assert llm.calls == 2 and "vẫn còn" in llm.proposal_prompts[1]
    assert len((project / "src" / "big.py").read_text(encoding="utf-8").splitlines()) < 40
    llm = FakeLLM([weak, weak])                                              # the same answer twice: shown, not refused for ever
    (project / "src" / "big.py").write_text("".join(parts), encoding="utf-8")
    (project / "src" / "parts.py").unlink()
    _reply, said = run(make_app(llm, tmp_path), "file src/big.py dài quá tách ra cho gọn đi", ["n"], thread="u")
    assert llm.calls == 2 and said
    assert wants_split("chia code main.py thành nhiều module") and not wants_split("tách chuỗi theo dấu phẩy") and not wants_split("chia sẻ file")


# --------------------------------------------------------------------------- small projects, lone pages, lite models
def test_a_small_project_is_shown_whole(project, tmp_path):  # noqa: F811
    (project / "src" / "other.py").write_text('def helper():\n    return "other-file-body"\n')
    (project / ".env").write_text("GOOGLE_API_KEY=TOPSECRET")
    llm = FakeLLM([proposal(ADD_SUB)])
    run(make_app(llm, tmp_path), "thêm hàm sub vào src/calc.py", ["n"])
    assert "other-file-body" in llm.proposal_prompts[0] and "TOPSECRET" not in llm.proposal_prompts[0]


def test_a_folder_made_by_the_hub_is_a_project(tmp_path, monkeypatch):
    monkeypatch.setenv("HUB_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("HUB_WORKSPACE_ROOTS", raising=False)
    monkeypatch.chdir(tmp_path)
    from hub.agents.qa.project import add_workspace_root, discover_projects
    page = tmp_path / "trang-tet"
    page.mkdir()
    (page / "index.html").write_text("<html></html>")
    add_workspace_root(page)
    assert page.resolve() in [Path(p).resolve() for p in discover_projects([page])]


def test_a_summary_ends_with_a_whole_sentence():
    from hub.agents.code.graph import in_short
    text = "Rắn đi lệch lưới nên không bao giờ trùng ô có mồi. " + "Đã đưa toạ độ đầu về bội số của ô. " + "x" * 300
    assert in_short(text).endswith("bội số của ô.") and in_short("ngắn") == "ngắn"
    assert in_short("từ " * 200).endswith("từ…")


def test_a_lite_model_thinks_a_little(monkeypatch):
    from hub.llm import thinking_for
    monkeypatch.delenv("HUB_THINKING_LITE", raising=False)
    assert thinking_for("gemini-3.1-flash-lite", 8192) == 2048 and thinking_for("gemini-2.5-flash", 8192) == 8192
    assert thinking_for("gemini-3.1-flash-lite", 0) == 0 and thinking_for("gemini-3.1-flash-lite", -1) == -1
    assert thinking_for("gemini-3.1-flash-lite", None) is None and thinking_for("gemini-3.1-flash-lite", 512) == 512
    monkeypatch.setenv("HUB_THINKING_LITE", "4096")
    assert thinking_for("gemini-3.1-flash-lite", 8192) == 4096


# --------------------------------------------------------------------------- pages
DEAD_PAGE = """<!doctype html><html><meta charset="utf-8"><body>
<button onclick="go()">Bật</button><button id="b">Không ai nghe</button>
<script>
const facts = ["một, "hai"];
function go() { document.body.style.background = 'red'; }
</script></body></html>
"""
LIVE_PAGE = DEAD_PAGE.replace('"một, ', '"một", ').replace(
    "function go", "document.getElementById('b').onclick = () => { document.title = 'x'; document.body.append('y'); };\nfunction go")


def _site(tmp_path, text) -> Path:
    root = tmp_path / "site"
    root.mkdir(exist_ok=True)
    (root / "index.html").write_text(text, encoding="utf-8")
    return root


def test_which_pages_a_patch_touches(tmp_path):
    root = _site(tmp_path, "<html><script src='app.js'></script></html>")
    (root / "app.js").write_text("let a = 1;\n")
    (root / "part.html").write_text("<p>part</p>")
    (root / "tpl.html").write_text("<html>{% block x %}{% endblock %}</html>")
    assert page_check.pages_for(root, ["app.js"]) == ["index.html"]
    assert page_check.pages_for(root, ["part.html", "tpl.html", "README.md"]) == []
    assert page_check.main_page(root) == "index.html" and page_check.may_change_page("a/b.css")
    (root / "package.json").write_text('{"devDependencies": {"vite": "1"}}')
    assert page_check.pages_for(root, ["index.html"]) == []             # a bundled app: its page needs the dev server


@browser
def test_a_dead_page_is_found_by_opening_it(tmp_path, monkeypatch):
    monkeypatch.setenv("HUB_DATA_DIR", str(tmp_path / "data"))
    (dead,) = page_check.run(_site(tmp_path, DEAD_PAGE), ["index.html"])
    assert not dead["ok"] and "index.html:4: SyntaxError" in dead["output"]
    assert "go is not defined" in dead["output"] and "«Không ai nghe»" in dead["output"]
    (live,) = page_check.run(_site(tmp_path, LIVE_PAGE), ["index.html"])
    assert live["ok"] and "bấm thử 2 nút" in live["cmd"] and Path(live["shot"]).is_file() and "note" not in live


@browser
def test_a_box_is_filled_before_its_button_is_pressed(tmp_path, monkeypatch):
    """"Thêm" with an empty box does nothing, so a broken one looked the same as a good one."""
    monkeypatch.setenv("HUB_DATA_DIR", str(tmp_path / "data"))
    page = ("<!doctype html><html><body><input id=t><button onclick='add()'>Thêm</button><button onclick='sum()'>Tính</button><ul id=l></ul>\n"
            "<script>function add(){const v=t.value.trim();if(!v)return;const li=document.createElement('li');li.textContent=v;l.append(li);t.value='';}\n"
            "function sum(){l.title=eval(t.value);}</script></body></html>")
    (tmp_path / "index.html").write_text(page, encoding="utf-8")
    good = page_check.check_page(tmp_path, "index.html", screenshot=False)
    assert good.clicked == 2 and not good.errors and not good.notes
    (tmp_path / "index.html").write_text(page.replace("l.append(li)", "danhSach.append(li)"), encoding="utf-8")
    assert "danhSach is not defined" in page_check.check_page(tmp_path, "index.html", screenshot=False).errors[0]


@pytest.mark.parametrize("text,tier", [("pytest", "auto"), ("pytest test_cart.py", "auto"), ("python -m pytest test_cart.py", "auto"),
                                       ("pytest -k login", "ask"), ("pytest ../x.py", "deny")])
def test_pytest_alone_runs_like_python_m_pytest(tmp_path, text, tier):
    from hub.agents.code.commands import classify_command
    found = classify_command(text, tmp_path)
    assert found.tier == tier and (tier != "auto" or found.parts[:2] == ["-m", "pytest"])


@browser
def test_running_a_web_page_opens_it(tmp_path, monkeypatch):
    monkeypatch.setenv("HUB_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("HUB_WORKSPACE_ROOTS", str(tmp_path))
    monkeypatch.chdir(_site(tmp_path, DEAD_PAGE))
    from hub.agents.run.graph import build_run_graph
    state = {"messages": [HumanMessage("chạy thử xem")], "active_project_root": str(tmp_path / "site")}
    said = build_run_graph().invoke(state)["messages"][-1].content
    assert said.startswith("❌ Đã mở index.html") and "index.html:4: SyntaxError" in said and "Ảnh chụp: " in said


@browser
def test_a_patch_that_breaks_a_page_is_repaired_before_asking(project, tmp_path):  # noqa: F811
    page = LIVE_PAGE
    (project / "index.html").write_text(page, encoding="utf-8")
    broken = modify("const facts = [", 'const moi = "chưa đóng;\nconst facts = [', path="index.html")
    good = modify("const facts = [", 'const moi = "đã đóng";\nconst facts = [', path="index.html")
    llm = FakeLLM([proposal(broken), proposal(good)])
    reply, said = run(make_app(llm, tmp_path), "thêm hằng moi vào index.html", ["y"])
    assert llm.calls == 2 and "SyntaxError" in llm.proposal_prompts[1]  # opened in the copy, repaired, then asked once
    assert len(said) == 1 and "hoàn tất" in reply and "Ảnh chụp: " in reply
    assert "đã đóng" in (project / "index.html").read_text(encoding="utf-8")


@browser
def test_errors_from_before_the_patch_are_not_its_fault(tmp_path, monkeypatch):
    monkeypatch.setenv("HUB_DATA_DIR", str(tmp_path / "data"))
    before = _site(tmp_path, DEAD_PAGE)
    after = tmp_path / "after"
    after.mkdir()
    (after / "index.html").write_text(DEAD_PAGE.replace("<body>", "<body>\n<h1>Mới</h1>"), encoding="utf-8")
    (result,) = page_check.without_old_errors(page_check.run(after, ["index.html"], screenshot=False), before)
    assert result["ok"] and "đã có từ trước" in result["note"]


@browser
def test_a_complaint_about_a_page_starts_from_its_real_errors(project, tmp_path):  # noqa: F811
    (project / "index.html").write_text(DEAD_PAGE, encoding="utf-8")
    llm = FakeLLM([proposal(modify('"một, "hai"', '"một", "hai"', path="index.html"))])
    run(make_app(llm, tmp_path), "trang index.html hiện nút nhưng không bấm được", ["n"])
    assert "index.html:4: SyntaxError" in llm.proposal_prompts[0]
