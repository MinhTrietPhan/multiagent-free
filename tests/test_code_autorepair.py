"""Code Agent after you approve a patch: lint --fix first (0 requests), repairs inside the approved files
applied without asking, stop when a repair makes no progress, /undo rolls back the whole chain."""
from hub.agents.code import autofix as af
from hub.agents.code.graph import auto_repair_blocker
from hub.agents.code.settings import CodeSettings
from hub.agents.code.undo import list_backups, undo_command
import pytest

from test_code_agent import (ADD_ONLY, BREAK_ADD, FIX_ADD, FakeLLM, make_app, modify, project, proposal,  # noqa: F401
                             run)
from test_code_agent import write_settings as _write_settings

# These tests are about repairs AFTER a patch is applied. The newer steps that act before (draft run in a copy of the
# project, extra budget, switching models) have their own tests in test_code_tools_v2.py.
OLD_FLOW = {"verify_draft": False, "escalate_model": False, "adaptive_budget": False}


def write_settings(tmp_path, **values):
    _write_settings(tmp_path, **{**OLD_FLOW, **values})


@pytest.fixture(autouse=True)
def after_apply_flow(tmp_path):
    write_settings(tmp_path)

FAKE_RUFF = '''import sys
args = sys.argv[1:]
bad = []
for name in [a for a in args if a.endswith(".py")]:
    with open(name, encoding="utf-8", newline="") as f:
        text = f.read()
    if "import os" in text:
        if "--fix" in args:
            with open(name, "w", encoding="utf-8", newline="") as f:
                f.write(text.replace("import os\\r\\n", "").replace("import os\\n", ""))
        else:
            bad.append(name + ":1:8: F401 [*] `os` imported but unused")
print("\\n".join(bad))
sys.exit(1 if bad else 0)
'''


# ----------------------------------------------------------------------------- A: repairs inside the approved files
def test_repair_outside_the_approved_files_is_still_shown(project, tmp_path):
    llm = FakeLLM([proposal(BREAK_ADD), proposal(FIX_ADD, modify("def test_add():", "def test_add():  # x",
                                                                    path="tests/test_calc.py"))])
    reply, said = run(make_app(llm, tmp_path), "đổi add trong src/calc.py", ["y", "y"])
    assert len(said) == 2 and "cần bạn duyệt: sửa/tạo file ngoài các file bạn đã duyệt: tests/test_calc.py" in said[1]
    assert "Tự sửa lỗi sau khi bạn duyệt" not in reply and "hoàn tất" in reply


def test_auto_repair_can_be_turned_off(project, tmp_path):
    write_settings(tmp_path, auto_repair=False)
    llm = FakeLLM([proposal(BREAK_ADD), proposal(FIX_ADD)])
    reply, said = run(make_app(llm, tmp_path), "đổi add trong src/calc.py", ["y", "n"])
    assert len(said) == 2 and "sửa lỗi lần 1" in said[1] and "cần bạn duyệt" not in said[1]
    assert "return a - b" in (project / "src" / "calc.py").read_text()        # the user said n to the repair


def blocker(**state):
    base = {"repair_attempts": 1, "approved_scope": ["src/a.py"], "applied_all": [],
            "changes": [{"path": "src/a.py", "action": "modify", "added": 2, "removed": 1}],
            "proposal": {"edits": [{"path": "src/a.py", "action": "modify"}]}, "commands_plan": []}
    return auto_repair_blocker({**base, **state}, CodeSettings())


def test_what_keeps_a_repair_from_being_applied_unasked():
    assert blocker() == ""
    assert "không phải lần sửa lỗi" in blocker(repair_attempts=0)
    assert "chưa có patch" in blocker(approved_scope=[])
    assert "src/b.py" in blocker(changes=[{"path": "src/b.py", "action": "modify", "added": 1, "removed": 0}])
    assert "viết lại cả file src/a.py" in blocker(proposal={"edits": [{"path": "src/a.py", "action": "replace"}]})
    assert blocker(proposal={"edits": [{"path": "src/a.py", "action": "replace"}]},
                   applied_all=[{"path": "src/a.py", "action": "create"}]) == ""      # its own new file
    assert "lớn" in blocker(changes=[{"path": "src/a.py", "action": "modify", "added": 150, "removed": 90}])
    assert "lệnh phải hỏi" in blocker(commands_plan=[{"text": "pip install x", "tier": "ask"}])
    assert auto_repair_blocker({"repair_attempts": 1}, CodeSettings(auto_repair=False)) == "auto_repair=false"


# ----------------------------------------------------------------------------- C: stop when nothing changes
def test_the_same_failure_twice_stops_the_repairs(project, tmp_path):
    same_bug = modify("def add(a, b):", "def add(a, b):  # thử lại")          # still returns a - b
    llm = FakeLLM([proposal(BREAK_ADD), proposal(same_bug), proposal(FIX_ADD)])
    reply, said = run(make_app(llm, tmp_path), "đổi add trong src/calc.py", ["y"])
    assert llm.calls == 2                                       # the third request (attempt 2) was not spent
    assert "Dừng tự sửa: lần sửa 1 vẫn gặp đúng lỗi như lần trước" in reply and "CHƯA đạt" in reply


def test_failure_signature_ignores_line_numbers_and_timings():
    one = "$ python -m pytest\nE       assert -1 == 3\nFAILED tests/test_calc.py::test_add - assert -1 == 3\n1 failed in 0.12s"
    two = "$ python -m pytest -q\nE       assert -1 == 3\nFAILED tests/test_calc.py::test_add - assert -1 == 3\n1 failed in 0.31s"
    other = "E       assert 2 == 3\nFAILED tests/test_calc.py::test_add - assert 2 == 3"
    assert af.failure_signature(one) == af.failure_signature(two) != af.failure_signature(other)
    assert af.failure_signature("src/a.ts(3,5): error TS2322: x") == af.failure_signature("src/a.ts(9,1): error TS2322: x")
    assert af.failure_signature("") == ""


# ----------------------------------------------------------------------------- B: lint --fix before Gemini
def ruff_project(project):
    (project / "pyproject.toml").write_text('[project]\nname = "x"\n\n[tool.ruff]\n')
    (project / "ruff").mkdir()
    (project / "ruff" / "__init__.py").write_text("")
    (project / "ruff" / "__main__.py").write_text(FAKE_RUFF)


def test_lint_errors_are_fixed_by_ruff_without_a_request(project, tmp_path):
    ruff_project(project)
    add_import = modify("def add(a, b):", "import os\ndef add(a, b):")
    llm = FakeLLM([proposal(add_import)])
    reply, said = run(make_app(llm, tmp_path), "đổi add trong src/calc.py", ["y"])
    assert llm.calls == 1 and len(said) == 1
    assert (project / "src" / "calc.py").read_text() == ADD_ONLY
    assert "ruff --fix: src/calc.py (+0/-1)" in reply and "[OK] python -m ruff check src/calc.py" in reply
    assert "hoàn tất" in reply


def test_undo_rolls_back_the_patch_and_its_automatic_fixes(project, tmp_path):
    ruff_project(project)
    llm = FakeLLM([proposal(modify("return a + b", "return a + b + 0\nimport os\n"))])
    reply, _ = run(make_app(llm, tmp_path), "đổi add trong src/calc.py", ["y"])
    base = tmp_path / "bk"
    backups = list_backups(project, base)
    assert len(backups) == 2 and backups[0].group == backups[1].id      # the ruff fix belongs to the approved patch
    assert f"/undo yes {backups[1].id}" in reply
    preview = undo_command("", project, base)
    assert "Cùng đợt với 1 lần tự sửa lỗi" in preview and "src/calc.py: đã sửa" in preview
    done = undo_command(f"yes {backups[0].id}", project, base)
    assert "Đã hoàn tác cả đợt 2 lần sửa" in done
    assert (project / "src" / "calc.py").read_text() == ADD_ONLY
    assert "Không có lần sửa nào" in undo_command("", project, base)


def test_fix_commands_are_exact_shapes():
    py = "C:/py/python.exe"
    assert af.fix_command([py, "-m", "ruff", "check", "a.py"], py) == [py, "-m", "ruff", "check", "--fix", "--no-cache",
                                                                       "a.py"]
    eslint = af.fix_command(["/usr/bin/node", af.ESLINT, "src/a.ts"], py)
    assert eslint == ["/usr/bin/node", af.ESLINT, "--fix", "src/a.ts"] and af.is_allowed_fix(eslint, py)
    assert af.fix_command([py, "-m", "pytest", "-q"], py) is None
    assert not af.is_allowed_fix([py, "-m", "ruff", "check", "--fix", "--no-cache", "../x.py"], py)
    assert not af.is_allowed_fix(["/usr/bin/node", af.ESLINT, "--fix", "--rule", "x"], py)
