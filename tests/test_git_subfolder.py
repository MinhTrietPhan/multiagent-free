"""A project that is a folder inside a larger repository, and file names git writes in quotes. Real git, temp repos."""
import shutil
import subprocess

import pytest

from hub import review
from hub.agents.code import plan as plans
from hub.agents.code import tools as ct
from hub.agents.git import ops

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, encoding="utf-8", check=True).stdout.strip()


@pytest.fixture
def mono(tmp_path, monkeypatch):
    """repo/{app,api}; the project the user works on is repo/app."""
    top = tmp_path / "repo"
    for name in ("app/a.py", "app/.env", "app/notes/plan.txt", "api/b.py", "api/keys.txt"):
        (top / name).parent.mkdir(parents=True, exist_ok=True)
        (top / name).write_text("old = 1\n")
    (top / "app" / ".hubignore").write_text("notes/\n")
    (top / "api" / ".hubignore").write_text("keys.txt\n")
    git(top, "init", "-q", "-b", "main")
    for key, value in (("user.email", "dev@example.com"), ("user.name", "Dev"), ("commit.gpgsign", "false")):
        git(top, "config", key, value)
    git(top, "add", "-A", "-f")
    git(top, "commit", "-q", "-m", "Initial")
    monkeypatch.setenv("HUB_WORKSPACE_ROOTS", str(tmp_path))
    monkeypatch.setenv("HUB_DATA_DIR", str(tmp_path / "data"))
    return top


def change_all(top):
    (top / "app" / "a.py").write_text("new_a = 2\n")
    (top / "app" / ".env").write_text("HIDDEN_ENV=2\n")
    (top / "app" / "notes" / "plan.txt").write_text("hidden_note = 2\n")
    (top / "api" / "b.py").write_text("new_b = 2\n")
    (top / "api" / "keys.txt").write_text("hidden_key = 2\n")


def test_diff_of_a_subfolder_never_prints_hidden_files(mono):
    change_all(mono)
    for root in (mono / "app", mono):
        text = ops.diff_text(ops.repo_info(root))
        assert "new_a = 2" in text and "new_b = 2" in text, root
        assert "HIDDEN_ENV" not in text and "hidden_note" not in text and "hidden_key" not in text, root
        hidden = text.split("Không hiển thị")[-1]
        assert all(name in hidden for name in ("app/.env", "app/notes/plan.txt", "api/keys.txt"))


@pytest.mark.parametrize("path, shown", [("a.py", "new_a"), ("app/a.py", "new_a"), ("./a.py", "new_a"), ("api/b.py", "new_b")])
def test_diff_of_one_file_by_either_name(mono, path, shown):
    change_all(mono)
    text = ops.diff_text(ops.repo_info(mono / "app"), path)
    assert shown in text and text.count("diff --git") == 1


@pytest.mark.parametrize("path", [".env", "app/.env", "notes/plan.txt", "notes"])
def test_asking_for_a_hidden_file_by_name_does_not_print_it(mono, path):
    change_all(mono)
    text = ops.diff_text(ops.repo_info(mono / "app"), path)
    assert "HIDDEN_ENV" not in text and "hidden_note" not in text and "Không hiển thị" in text


def test_commit_from_a_subfolder(mono):
    change_all(mono)
    plan = ops.plan_commit(ops.repo_info(mono / "app"), "Update", False)
    page = ops.render_confirm(plan.as_dict())
    assert "api/keys.txt (riêng tư" in page and "app/notes/plan.txt (riêng tư" in page and "app/.env (bí mật)" in page
    assert "nằm trong repo" in page                          # files outside the project are in it: said on the page
    assert "## Git · xong" in ops.execute(plan.as_dict())
    assert set(git(mono, "show", "--name-only", "--format=", "HEAD").split()) == {"app/a.py", "api/b.py"}


def test_a_plan_step_is_committed_in_a_subfolder(mono):
    change_all(mono)
    commit, why = plans.commit_step(mono / "app", ["a.py", ".env", "notes/plan.txt"], "Step 1")
    assert commit and not why
    assert git(mono, "show", "--name-only", "--format=", "HEAD") == "app/a.py"


def test_review_respects_the_hubignore_of_the_repository(mono):
    (mono / ".hubignore").write_text("app/a.py\n")
    change_all(mono)
    diff, files, skipped, _ = review.collect_diff(mono / "app")
    assert not files and "new_a" not in diff and any(s.startswith("a.py: riêng tư") for s in skipped)


# --------------------------------------------------------------------- names git puts in quotes
NAMES = ["bài1.py", "thư mục/tiếng việt.py", "a b.py"]


@pytest.fixture
def named(mono):
    for name in NAMES:
        path = mono / "app" / name
        path.parent.mkdir(exist_ok=True)
        path.write_text("x = 1\n", encoding="utf-8")
    git(mono, "add", "-A")
    git(mono, "commit", "-q", "-m", "Names")
    for name in NAMES:
        (mono / "app" / name).write_text("x = 'đã đổi'\n", encoding="utf-8")
    (mono / "app" / "mới.py").write_text("y = 'file mới'\n", encoding="utf-8")
    return mono / "app"


def test_review_sees_vietnamese_file_names(named):
    diff, files, skipped, (added, removed) = review.collect_diff(named)
    assert set(files) == {*NAMES, "mới.py"} and not skipped
    assert diff.count("đã đổi") == 3 and "file mới" in diff and "b/bài1.py" in diff
    assert (added, removed) == (4, 3)


def test_dirty_paths_and_diff_show_vietnamese_names(named):
    assert ct.git_dirty_paths(named) == set(NAMES)
    text = ops.diff_text(ops.repo_info(named))
    assert "bài1.py" in text and "\\303" not in text and "mới.py" in text
    assert "đã đổi" in ops.diff_text(ops.repo_info(named), "bài1.py")


def test_a_vietnamese_secret_name_stays_hidden(named):
    (named / ".hubignore").write_text("bài*.py\n", encoding="utf-8")
    text = ops.diff_text(ops.repo_info(named))
    assert "b/bài1.py" not in text and "bài1.py" in text.split("Không hiển thị")[-1]


def test_lines_that_look_like_headers_are_counted(mono):
    (mono / "app" / "q.sql").write_text("-- note\nselect 1\n")
    git(mono, "add", "-A")
    git(mono, "commit", "-q", "-m", "sql")
    (mono / "app" / "q.sql").write_text("++i;\nselect 1\n")
    assert review.collect_diff(mono / "app")[3] == (1, 1)


def test_the_context_agent_finds_files_with_vietnamese_names(named):
    from hub.agents.context.tools.files import discover
    assert {*NAMES, "mới.py"} <= set(discover(str(named))[0])
