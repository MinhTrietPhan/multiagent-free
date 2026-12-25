"""Code Agent finds the real errors before proposing a fix (diagnose.py), and never invents a patch."""

import pytest

from hub.agents.code import diagnose
from test_code_agent import FakeLLM, make_app, modify, proposal, run

# a "game": imports pygame (a local stub here), crashes at start-up with a NameError on line 5
GAME = ("import time\nimport pygame\n\n\ndef main():\n    score = 0\n    print('start', {name})\n"
        "    while True:\n        time.sleep(0.05)\n\n\nif __name__ == '__main__':\n    main()\n")
BROKEN, FIXED = GAME.format(name="scor"), GAME.format(name="score")


@pytest.fixture
def game(tmp_path, monkeypatch):
    root = tmp_path / "game"
    root.mkdir()
    (root / "main.py").write_text(BROKEN, encoding="utf-8")
    (root / "requirements.txt").write_text("", encoding="utf-8")
    (root / "pygame.py").write_text("def init():\n    pass\n", encoding="utf-8")
    monkeypatch.chdir(root)
    monkeypatch.setenv("HUB_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("HUB_WORKSPACE_ROOTS", raising=False)
    return root


@pytest.mark.parametrize("text, wanted", [
    ("kiểm tra xem game bị lỗi gì", True), ("kiểm tra lỗi trong code hiện tại", True),
    ("tại sao game bị crash khi ăn mồi", True), ("code có lỗi không", True), ("tìm bug trong main.py", True),
    ("thêm nút tạm dừng", False), ("đổi màu rắn thành xanh", False),
])
def test_wants_diagnosis(text, wanted):
    assert diagnose.wants_diagnosis(text) is wanted


def test_symptom_and_report_only():
    assert diagnose.symptom("kiểm tra xem game bị lỗi gì") == ""
    assert diagnose.symptom("tìm bug trong main.py") == ""
    assert "xuyên tường" in diagnose.symptom("tại sao rắn đi xuyên tường không bị lỗi thua")
    assert diagnose.report_only("kiểm tra lỗi, chỉ báo thôi đừng sửa")


def test_collect_finds_the_crash_with_its_line(game):
    diag = diagnose.collect(game, timeout=30)
    assert diag.found and diag.smoke_failed
    assert any("NameError" in r["output"] for r in diag.failed)
    assert 7 in diag.locations.get("main.py", [])
    assert "✗ chạy thử python main.py" in diagnose.render_checks(diag)


def test_syntax_error_is_found_and_rerun_after_fix(game):
    (game / "util.py").write_text("def f(:\n    pass\n", encoding="utf-8")
    diag = diagnose.collect(game, timeout=30, run_program=False)
    assert any(r["cmd"].startswith("biên dịch") and not r["ok"] for r in diag.results) and diag.rerun


def test_vague_request_on_healthy_project_reads_the_code_once(game):
    (game / "main.py").write_text(FIXED, encoding="utf-8")
    llm = FakeLLM([{"bugs": []}])
    reply, _ = run(make_app(llm, game.parent), "kiểm tra xem code có lỗi gì", [])
    assert llm.calls == 1                                # nothing crashes: the source is read for logic bugs (bughunt.py)
    assert "không thấy lỗi nào" in reply and "✓ chạy thử python main.py" in reply


def test_report_only_lists_errors_without_request(game):
    llm = FakeLLM([proposal(modify("scor)", "score)", path="main.py"))])
    reply, _ = run(make_app(llm, game.parent), "kiểm tra game bị lỗi gì, chỉ báo thôi", [])
    assert llm.calls == 0 and "NameError" in reply and "/code sửa lỗi" in reply
    assert (game / "main.py").read_text(encoding="utf-8") == BROKEN


def test_real_error_reaches_the_model_and_fix_is_verified(game):
    llm = FakeLLM([proposal(modify("print('start', scor)", "print('start', score)", path="main.py"))])
    reply, _ = run(make_app(llm, game.parent), "kiểm tra xem game bị lỗi gì", ["y"])
    prompt = str(llm.proposal_prompts[0])
    assert "<diagnosis>" in prompt and "scor" in prompt and "chạy thử python main.py" in prompt
    assert (game / "main.py").read_text(encoding="utf-8") == FIXED
    assert "Kiểm tra trước khi sửa" in reply and "chạy thử lại python main.py" in reply


def test_no_invented_patch_when_checks_find_nothing(game):
    (game / "main.py").write_text(FIXED, encoding="utf-8")
    empty = {"analysis": "Không thấy nguyên nhân trong code", "plan": [], "risks": [], "edits": []}
    cannot = {"reproducible": False, "explanation": "điểm tính trong vòng lặp vẽ, không gọi riêng được"}
    llm = FakeLLM([cannot, empty, proposal(modify("score = 0", "score = 1", path="main.py"))])
    run(make_app(llm, game.parent), "tại sao điểm hiện sai sau khi ăn mồi", [])
    assert llm.calls == 2                                  # repro attempt + one honest answer, not pushed to invent
    assert (game / "main.py").read_text(encoding="utf-8") == FIXED


def test_supervisor_sends_error_questions_to_code():
    from hub.supervisor import keyword_route
    names = ["chat", "qa", "code", "run", "research", "search"]
    assert keyword_route("kiểm tra xem game bị lỗi gì", names) == "code"
    assert keyword_route("lỗi 404 là gì", names) != "code"


# ----------------------------------------------------------------------------- game probe + repro
import shutil  # noqa: E402

from hub.agents.code import game_probe, repro  # noqa: E402

FIXTURES = __import__("pathlib").Path(__file__).parent / "fixtures"


@pytest.fixture
def snake(tmp_path, monkeypatch):
    root = tmp_path / "snake"
    root.mkdir()
    shutil.copy(FIXTURES / "snake_wall_bug.py", root / "main.py")
    shutil.copytree(FIXTURES / "fakepygame" / "pygame", root / "pygame")
    (root / "requirements.txt").write_text("pygame\n", encoding="utf-8")
    monkeypatch.chdir(root)
    monkeypatch.setenv("HUB_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("HUB_WORKSPACE_ROOTS", raising=False)
    return root


def test_keys_and_schedule():
    assert game_probe.parse_keys("RIGHT@0.5 down@2 SPACE") == [[0.5, "RIGHT"], [2.0, "DOWN"], [2.8, "SPACE"]]
    assert game_probe.parse_keys("bay@1") == []
    assert [k for _, k in game_probe.keys_for("rắn đi xuyên tường khi sang phải")] == ["RIGHT"]
    assert len(game_probe.keys_for("")) == 4


def test_play_records_the_loop_variables(snake):
    assert game_probe.game_entry(snake) == "main.py"
    result = game_probe.play(snake, "main.py", [[0.3, "RIGHT"]], seconds=3)
    assert result.ran and not result.crashed and result.sent and result.sent[0][1] == "RIGHT"
    moving = [s["vars"]["snake"][0][0] for s in result.snaps if s["vars"].get("direction") == [20, 0]]
    assert any(b < a for a, b in zip(moving, moving[1:]))    # moving right, yet x went back: wrapped through the wall
    assert all(s["vars"].get("game_over") is False for s in result.snaps)
    assert result.shots and all(__import__("pathlib").Path(p).is_file() for _, p in result.shots)
    text = game_probe.render(result, with_shots=True)
    assert "RIGHT@" in text and "game_over=false" in text and "Ảnh chụp:" in text


def test_play_reports_a_crash_with_variables(snake):
    (snake / "main.py").write_text((snake / "main.py").read_text().replace(
        "        snake = [head] + snake[:-1]\n", "        snake = [head] + snake[:-1]\n        if direction[0]:\n"
        "            score = 1 / 0\n"))
    result = game_probe.play(snake, "main.py", [[0.3, "RIGHT"]], seconds=3)
    assert result.crashed and "ZeroDivisionError" in result.error and result.error_vars["vars"]["direction"] == [20, 0]


def test_diagnosis_plays_the_game_for_a_described_bug(snake):
    diag = diagnose.collect(snake, timeout=30, symptom_text="rắn đi xuyên tường")
    assert not diag.found and diag.play is not None and diag.play.ran
    assert "Biến trong vòng lặp game" in diagnose.as_feedback(diag, "rắn đi xuyên tường")


def test_play_tool_in_the_loop(snake):
    from hub.agents.code import loop
    from hub.agents.code.settings import CodeSettings
    text, _ = loop.run_tool(snake, {"tool": "play", "pattern": "RIGHT@0.3", "end": 3}, CodeSettings(), None)
    assert "Biến trong vòng lặp game" in text and "RIGHT@" in text


LOGIC_BUG = "def step(head, d, w=200, h=200):\n    return ((head[0] + d[0]) % w, (head[1] + d[1]) % h)\n"
LOGIC_FIX = "def step(head, d, w=200, h=200):\n    return (head[0] + d[0], head[1] + d[1])\n"
SCRIPT = ("from logic import step\nhead = step((180, 0), (20, 0))\nprint('đầu rắn', head)\n"
          "assert head[0] >= 200, 'đi qua tường phải ra ngoài màn hình (để thua), không quay về 0'\n")


def test_repro_first_then_fix_must_make_it_pass(game):
    (game / "main.py").write_text(FIXED, encoding="utf-8")
    (game / "logic.py").write_text(LOGIC_BUG, encoding="utf-8")
    llm = FakeLLM([{"reproducible": True, "explanation": "step dùng % nên quay vòng", "script": SCRIPT},
                   proposal(modify(LOGIC_BUG, LOGIC_FIX, path="logic.py"))])
    reply, _ = run(make_app(llm, game.parent), "tại sao rắn đi xuyên tường không thua", ["y"])
    fix_prompt = str(llm.proposal_prompts[1])
    assert "<repro>" in fix_prompt and "TÁI HIỆN được" in fix_prompt and "AssertionError" in fix_prompt
    assert (game / "logic.py").read_text(encoding="utf-8") == LOGIC_FIX
    assert "script tái hiện lỗi (phải chạy qua sau khi sửa)" in reply and "lỗi xuất hiện đúng như mô tả" in reply


def test_repro_judgement():
    assert repro.judge(1, "Traceback\nAssertionError: x") == "reproduced"
    assert repro.judge(0, "") == "passed"
    assert repro.judge(1, "ModuleNotFoundError: no module") == "broken"
    assert repro.judge(None, "timeout") == "broken"
