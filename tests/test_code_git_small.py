"""Smaller faults around code and git: pytest options, conflict markers, half-written files, BOM, reviews of another project."""
import json
import os
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from hub import pr_review, review_store
from hub.agents.code import commands as cmd
from hub.agents.code import tools as ct
from hub.agents.code import undo as un
from hub.agents.code.security import is_allowed_command
from hub.agents.git import ops
from test_code_plan import ADD_ONLY, FakeLLM, make_app, project, run, step_patch  # noqa: F401
from test_git_subfolder import git, mono  # noqa: F401

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")


# --------------------------------------------------------------------- pytest options
@pytest.mark.parametrize("line, kept", [
    ("pytest -k login", ["-k", "login"]), ('pytest -k "login and not slow"', ["-k", "login and not slow"]),
    ("pytest tests", ["tests"]), ("pytest tests/", ["tests/"]), ("python -m pytest tests/test_a.py::test_b", ["tests/test_a.py::test_b"]),
    ("pytest tests/test_a.py::TestA::test_b[1-x]", ["tests/test_a.py::TestA::test_b[1-x]"]),
    ("pytest --maxfail=3 --tb=short -s", ["--maxfail=3", "--tb=short", "-s"]), ("pytest --maxfail 3", ["--maxfail", "3"]),
    ("pytest -vv -m slow", ["-vv", "-m", "slow"]), ("pytest -x -q", []), ("pytest", []),
])
def test_pytest_options_reach_pytest(tmp_path, line, kept):
    command = cmd.classify_command(line, tmp_path)
    assert command.tier == cmd.AUTO and command.kind == "check", command.reason
    assert command.parts[-len(kept):] == kept if kept else command.parts[-1] == "no:cacheprovider"
    assert is_allowed_command(["py", *command.parts], "py")
    assert ("-q" in command.parts[:3]) is not ("-vv" in kept)                  # -v asked for: not made quiet again


@pytest.mark.parametrize("line", [
    "pytest --basetemp=src", "pytest -p evil", "pytest -c other.ini", "pytest --rootdir=/", "pytest ../other", "pytest -k", "pytest /etc",
    "pytest -o cache_dir=x", "pytest --lf", "pytest a.txt::x", "pytest --maxfail", 'pytest -k "--basetemp=src"', "pytest --junitxml=a.py",
])
def test_other_pytest_options_are_refused_with_the_reason(tmp_path, line):
    assert cmd.classify_command(line, tmp_path).tier != cmd.AUTO                # typed bare: shown to the user, or refused
    command = cmd.classify_command("python -m " + line, tmp_path)
    assert command.tier == cmd.DENY and command.reason
    given = line.split(" ", 1)[1].split()
    assert not is_allowed_command(["py", "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", *given], "py")


def test_a_selected_test_really_runs_alone(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_a.py").write_text("def test_login(): pass\n\n\ndef test_bad(): assert 0\n")
    for line in ("pytest -k login", "pytest tests/test_a.py::test_login"):
        result = cmd.run_command(cmd.classify_command(line, tmp_path), tmp_path, 60)
        assert result["ok"] and "1 passed" in result["output"], result


def test_run_uses_the_python_of_the_settings(tmp_path, monkeypatch):
    from hub.agents.run import graph as rg
    from langchain_core.messages import HumanMessage
    monkeypatch.setenv("HUB_WORKSPACE_ROOTS", str(tmp_path))
    (tmp_path / "main.py").write_text("print(1)\n")
    seen = []
    monkeypatch.setattr(rg.cmd, "run_command", lambda c, root, timeout, python="": seen.append(python) or
                        {"cmd": c.text, "ok": True, "skipped": False, "output": "", "seconds": 0.0})
    app = rg.build_run_graph(settings_loader=lambda: SimpleNamespace(command_timeout=5, python_path="C:/py/python.exe"))
    app.invoke({"messages": [HumanMessage(content="python main.py")], "active_project_root": str(tmp_path)})
    assert seen == ["C:/py/python.exe"]


# --------------------------------------------------------------------- conflict markers
MARKED = "a = 1\n<<<<<<< HEAD\nb = 2\n=======\nb = 3\n>>>>>>> other\n"


@needs_git
def test_an_unresolved_merge_is_not_committed(mono):  # noqa: F811
    git(mono, "switch", "-q", "-c", "other")
    (mono / "app" / "a.py").write_text("other = 1\n")
    git(mono, "commit", "-qam", "other")
    git(mono, "switch", "-q", "main")
    (mono / "app" / "a.py").write_text("mine = 1\n")
    git(mono, "commit", "-qam", "mine")
    subprocess.run(["git", "-C", str(mono), "merge", "other"], capture_output=True)
    for root in (mono, mono / "app"):
        plan = ops.plan_commit(ops.repo_info(root), "Merge", False)
        assert not plan.steps and "app/a.py" in plan.reply and "xung đột" in plan.reply
    git(mono, "add", "-A")                                                       # staged with the markers: still not
    assert not ops.plan_commit(ops.repo_info(mono), "Merge", False).steps
    (mono / "app" / "a.py").write_text("both = 1\n")
    plan = ops.plan_commit(ops.repo_info(mono), "Merge", False)
    assert "## Git · xong" in ops.execute(plan.as_dict())
    assert git(mono, "log", "-1", "--format=%s") == "Merge" and len(git(mono, "log", "-1", "--format=%P").split()) == 2


@needs_git
def test_markers_outside_a_merge_are_only_warned_about(mono):  # noqa: F811
    (mono / "app" / "a.py").write_text(MARKED)
    (mono / "api" / "b.py").write_text("title\n=======\ntext\n")                 # a heading, not a conflict
    plan = ops.plan_commit(ops.repo_info(mono), "Docs", False)
    page = "\n".join(plan.header)
    assert plan.steps and "dấu xung đột" in page and "app/a.py" in page.split("dấu xung đột")[1].splitlines()[0]
    assert "api/b.py" not in page.split("dấu xung đột")[1].splitlines()[0]


# --------------------------------------------------------------------- files that cannot be written
def locked(monkeypatch, name):
    real = os.replace

    def replace(src, dst):
        if str(dst).endswith(name):
            raise PermissionError(13, "đang mở ở chương trình khác")
        return real(src, dst)
    monkeypatch.setattr(ct.os, "replace", replace)


@pytest.fixture
def two(tmp_path, monkeypatch):
    monkeypatch.setenv("HUB_WORKSPACE_ROOTS", str(tmp_path))
    root = tmp_path / "proj"
    root.mkdir()
    for name in ("a.txt", "b.txt"):
        (root / name).write_text("old\n")
    edits = [{"path": p, "action": "replace", "content": "new\n"} for p in ("a.txt", "b.txt")]
    changes, errors, _ = ct.build_changes(root, [*edits, {"path": "c.txt", "action": "create", "content": "made\n"}])
    assert not errors
    return root, changes, tmp_path / "bk"


def files(root):
    return {p.name: p.read_text() for p in root.iterdir()}


def test_a_locked_file_leaves_nothing_behind(two, monkeypatch):
    root, changes, backups = two
    with monkeypatch.context() as m:
        locked(m, "b.txt")
        assert not ct.apply_changes(root, changes, backups).ok
    assert files(root) == {"a.txt": "old\n", "b.txt": "old\n"}


def test_an_undo_that_cannot_finish_puts_everything_back(two, monkeypatch):
    root, changes, backups = two
    assert ct.apply_changes(root, changes, backups).ok
    after = files(root)
    backup = un.list_backups(root, backups)[0]
    with monkeypatch.context() as m:
        locked(m, "b.txt")
        result = un.undo(backup)
    assert not result.ok and files(root) == after and "không đổi" in result.message
    again = un.undo(un.list_backups(root, backups)[0])                           # no `force` needed once the file is free
    assert again.ok and files(root) == {"a.txt": "old\n", "b.txt": "old\n"}


# --------------------------------------------------------------------- BOM
BOM = b"\xef\xbb\xbf"


def test_a_bom_is_kept_and_the_guards_still_work(tmp_path):
    code = "def one():\n    return 1\n\n\ndef two():\n    return 2\n"
    (tmp_path / "m.py").write_bytes(BOM + code.encode())
    (tmp_path / "s.ps1").write_bytes(BOM + 'Write-Host "Xin chào"\r\n'.encode())
    bad = [{"path": "m.py", "action": "replace", "content": "def one(:\n    return 1\n"}]
    assert "cú pháp" in ct.build_changes(tmp_path, bad, allow_shrink=True)[1][0]
    lost = [{"path": "m.py", "action": "replace", "content": "def one():\n    return 1\n"}]
    assert "`two`" in ct.build_changes(tmp_path, lost, allow_shrink=True, plan_text="đổi one")[1][0]
    changes, errors, _ = ct.build_changes(tmp_path, [
        {"path": "m.py", "action": "modify", "old_str": "return 1", "new_str": "return 3"},
        {"path": "s.ps1", "action": "replace", "content": 'Write-Host "Tạm biệt"\n'}])
    assert not errors and "\ufeff" not in changes[0]["diff"]
    assert ct.apply_changes(tmp_path, changes, tmp_path.parent / "bk-bom").ok
    assert (tmp_path / "m.py").read_bytes() == BOM + code.replace("return 1", "return 3").encode()
    assert (tmp_path / "s.ps1").read_bytes() == BOM + 'Write-Host "Tạm biệt"\r\n'.encode()


# --------------------------------------------------------------------- reviews
def test_a_finding_about_a_dot_folder_is_kept():
    found = pr_review.check_findings(pr_review.PRReview(verdict="x", findings=[
        pr_review.Finding(file=".github/ci.yml", line=1, issue="a"), pr_review.Finding(file="./src/a.py", line=1, issue="b")]),
        {".github/ci.yml": {1}, "src/a.py": {1}})
    assert [f["file"] for f in found] == [".github/ci.yml", "src/a.py"] and all(f["on_diff"] for f in found)


def test_lines_that_look_like_headers_keep_their_numbers():
    text = "diff --git a/a.c b/a.c\n--- a/a.c\n+++ b/a.c\n@@ -1,3 +1,3 @@\n x\n--- old\n+++i;\n y\n"
    body, valid = pr_review.numbered(text)
    assert valid == {1, 2, 3} and "   2 +++i;" in body and "   3  y" in body


def test_quoted_names_in_a_pr_are_read(tmp_path):
    diff = ('diff --git "a/b\\303\\240i1.py" "b/b\\303\\240i1.py"\n--- "a/b\\303\\240i1.py"\n+++ "b/b\\303\\240i1.py"\n@@ -1 +1 @@\n-x\n+y\n'
            'diff --git "a/m\\341\\272\\255t/.env" "b/m\\341\\272\\255t/.env"\n@@ -1 +1 @@\n-K=1\n+K=2\n')
    assert [name for name, _ in pr_review.split_files(diff)] == ["bài1.py", "mật/.env"]
    meta = json.dumps({"number": 1})
    _, sent, valid, skipped = pr_review.collect(1, tmp_path, lambda p, a, r: (0, meta if a[1] == "view" else diff))
    assert set(valid) == {"bài1.py"} and "K=2" not in sent and skipped == ["mật/.env: bí mật/riêng tư"]


def test_a_review_belongs_to_its_project(tmp_path):
    one, two_ = tmp_path / "one", tmp_path / "two"
    review_store.save(one, "local", "review one", "lỗi ở one.py")
    assert "one.py" in review_store.context_for("sửa theo review", one) and review_store.context_for("sửa theo review", two_) == ""
    review_store.save(two_, "local", "review two", "lỗi ở two.py")
    assert "one.py" in review_store.context_for("sửa theo review", one) and "two.py" in review_store.context_for("sửa theo review", two_)
    review_store.save(one, "pr", "review PR #3", "pr", [{"file": "p.py", "line": 1, "issue": "x"}], number=3)
    assert "p.py" in review_store.context_for("sửa theo review PR #3", one) and review_store.context_for("sửa theo review PR #3", two_) == ""


def test_code_does_not_use_another_projects_review(project, tmp_path):  # noqa: F811
    fix = step_patch(ADD_ONLY, ADD_ONLY + "\n\ndef sub(a, b):\n    return a - b\n")
    review_store.save(tmp_path / "elsewhere", "local", "review", "lỗi bí ẩn ở elsewhere.py")
    llm = FakeLLM([], [fix])
    reply, _ = run(make_app(llm, tmp_path), "sửa theo review", ["y"])
    assert "elsewhere.py" not in llm.step_prompts[0] and "dự án khác" in reply
    review_store.save(project, "local", "review", "thiếu hàm sub trong calc")
    llm = FakeLLM([], [step_patch("return a - b", "return a - b  # ok")])
    reply, _ = run(make_app(llm, tmp_path), "sửa theo review", ["y"], thread="t2")
    assert "thiếu hàm sub trong calc" in llm.step_prompts[0] and "review đã lưu" in reply
