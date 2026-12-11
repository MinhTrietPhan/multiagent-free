"""/git: Python plans, the user approves, git/gh run. Real git in temp repos; gh is faked."""
import shutil
import subprocess

import pytest
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

from hub.agents.git import ops
from hub.agents.git.graph import build_git_graph, parse_pr

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=True).stdout.strip()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    root = tmp_path / "proj"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.email", "dev@example.com")
    git(root, "config", "user.name", "Dev")
    git(root, "config", "commit.gpgsign", "false")
    (root / "app.py").write_text("print('v1')\n")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "Initial")
    monkeypatch.setenv("HUB_WORKSPACE_ROOTS", str(tmp_path))
    monkeypatch.setenv("HUB_DATA_DIR", str(tmp_path / "data"))
    return root


@pytest.fixture
def remote(repo, tmp_path):
    bare = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    git(repo, "remote", "add", "origin", str(bare))
    git(repo, "push", "-q", "-u", "origin", "main")
    return bare


# ----------------------------------------------------------------------------- parsing
@pytest.mark.parametrize("text, expected", [
    ("", ("status", "")), ("/git", ("status", "")), ("diff app.py", ("diff", "app.py")),
    ('commit "Fix login"', ("commit", "Fix login")), ("commit Fix login redirect", ("commit", "Fix login redirect")),
    ("commit giúp tôi", ("commit", "")), ("commit push", ("commit_push", "")),
    ("commit và push giúp tôi", ("commit_push", "")), ('commit "Add x" và push', ("commit_push", "Add x")),
    ("branch feature/login", ("branch", "feature/login")), ("tạo nhánh mới tên feature/dang-nhap",
                                                           ("branch", "feature/dang-nhap")),
    ("branch --force", ("branch", "")), ("push", ("push", "")), ('pr "Add login"', ("pr", "Add login")),
    ("mở PR giúp tôi", ("pr", "")), ("xem thay đổi", ("diff", "")),
])
def test_parse_request(text, expected):
    assert ops.parse_request(text) == expected


# ----------------------------------------------------------------------------- read-only
def test_status_and_diff_hide_secret_files(repo):
    (repo / "app.py").write_text("print('v2')\n")
    (repo / ".env").write_text("TOKEN=abc\n")
    git(repo, "add", "-N", ".env")           # tracked-intent: would show in `git diff`
    info = ops.repo_info(repo)
    assert info.branch == "main" and info.has_head and not info.remotes
    assert "M app.py" in ops.status_text(info)
    diff = ops.diff_text(info)
    assert "print('v2')" in diff and "TOKEN=abc" not in diff and ".env" in diff.split("Không hiển thị")[-1]


# ----------------------------------------------------------------------------- write plans
def test_commit_skips_secret_files_and_writes_no_attribution(repo):
    (repo / "app.py").write_text("print('v2')\n")
    (repo / "new.py").write_text("x = 1\n")
    (repo / ".env").write_text("TOKEN=abc\n")
    plan = ops.plan_commit(ops.repo_info(repo), "", False,
                           write_message=lambda r: "Update app\n\nCo-Authored-By: Bot <b@x>\n🤖 Generated with X")
    assert [s["label"] for s in plan.steps] == ["git add 2 file (bỏ qua file bí mật)", "git commit"]
    page = ops.render_confirm(plan.as_dict())
    assert page.startswith("⚙️ Agent muốn chạy lệnh git") and ".env (bí mật)" in page and "Co-Authored" not in page
    result = ops.execute(plan.as_dict())
    assert "## Git · xong" in result and "Update app" in result
    assert git(repo, "log", "-1", "--format=%B").strip() == "Update app"
    assert set(git(repo, "show", "--name-only", "--format=", "HEAD").split()) == {"app.py", "new.py"}
    assert "?? .env" in git(repo, "status", "--porcelain")


def test_commit_refuses_a_staged_secret_and_needs_a_message(repo):
    (repo / ".env").write_text("TOKEN=abc\n")
    git(repo, "add", ".env")
    plan = ops.plan_commit(ops.repo_info(repo), "msg", False)
    assert not plan.steps and "Bỏ stage" in plan.reply
    git(repo, "restore", "--staged", ".env")
    (repo / "app.py").write_text("print('v3')\n")
    plan = ops.plan_commit(ops.repo_info(repo), "", False, write_message=None)
    assert not plan.steps and "Chưa có commit message" in plan.reply


def test_commit_and_push_to_a_new_branch(repo, remote):
    plan = ops.plan_branch(ops.repo_info(repo), "feature/x")
    assert [s["args"] for s in plan.steps] == [["switch", "-c", "feature/x"]]
    ops.execute(plan.as_dict())
    assert git(repo, "branch", "--show-current") == "feature/x"
    (repo / "app.py").write_text("print('feature')\n")
    plan = ops.plan_commit(ops.repo_info(repo), "Add feature", True)
    assert plan.steps[-1]["args"] == ["push", "-u", "origin", "feature/x"]
    result = ops.execute(plan.as_dict())
    assert "✓ `git push -u origin feature/x`" in result
    assert git(remote, "log", "-1", "--format=%s", "feature/x") == "Add feature"


def test_push_has_nothing_to_do_when_in_sync_and_never_forces(repo, remote):
    plan = ops.plan_push(ops.repo_info(repo))
    assert not plan.steps and "Không có commit mới" in plan.reply
    (repo / "app.py").write_text("print('v4')\n")
    git(repo, "commit", "-qam", "v4")
    plan = ops.plan_push(ops.repo_info(repo))
    assert [s["args"] for s in plan.steps] == [["push"]] and "1 commit chưa push" in plan.header[0]
    assert all("--force" not in s["args"] and "-f" not in s["args"] for s in plan.steps)


def test_branch_names_are_validated(repo):
    for bad in ("-x", "a..b", "has space", "x.lock/", "@{u}"):
        assert not ops.plan_branch(ops.repo_info(repo), bad).steps


# ----------------------------------------------------------------------------- pull requests (fake gh)
def fake_gh(pr_url="https://github.com/me/proj/pull/7", authed=True, existing=""):
    calls = []

    def runner(program, args, root, input="", timeout=30):
        if program == "gh":
            calls.append((args, input))
            if args[:2] == ["auth", "status"]:
                return (0, "Logged in") if authed else (1, "not logged in")
            if args[:2] == ["repo", "view"]:
                return 0, "main"
            if args[:2] == ["pr", "view"]:
                return (0, existing) if existing else (1, "no pull requests found")
            if args[:2] == ["pr", "create"]:
                return 0, pr_url
        return ops.run(program, args, root, input, timeout)
    return runner, calls


def test_pr_needs_gh_login_and_a_feature_branch(repo, remote):
    runner, _ = fake_gh(authed=False)
    assert "gh auth login" in ops.plan_pr(ops.repo_info(repo, runner), "", runner=runner).reply
    runner, _ = fake_gh()
    assert "nhánh mặc định `main`" in ops.plan_pr(ops.repo_info(repo, runner), "", runner=runner).reply


def test_pr_pushes_then_creates_with_a_written_description(repo, remote):
    git(repo, "switch", "-q", "-c", "feature/login")
    (repo / "app.py").write_text("print('login')\n")
    git(repo, "commit", "-qam", "Add login")
    runner, calls = fake_gh()
    plan = ops.plan_pr(ops.repo_info(repo, runner), "", runner=runner,
                       write_pr=lambda r, base, subjects, stat: ("Add login page", "- Thêm trang đăng nhập\n\n🤖 Generated with X"))
    assert [s["label"] for s in plan.steps] == ["git push -u origin feature/login", "gh pr create --base main"]
    assert "Tiêu đề: Add login page" in "\n".join(plan.header)
    result = ops.execute(plan.as_dict(), runner)
    assert "PR: https://github.com/me/proj/pull/7" in result
    create = next((a, i) for a, i in calls if a[:2] == ["pr", "create"])
    assert create[0][create[0].index("--title") + 1] == "Add login page" and "Generated" not in create[1]
    assert git(remote, "log", "-1", "--format=%s", "feature/login") == "Add login"


def test_existing_pr_is_reported_instead_of_a_second_one(repo, remote):
    git(repo, "switch", "-q", "-c", "fix/x")
    runner, _ = fake_gh(existing="https://github.com/me/proj/pull/3")
    plan = ops.plan_pr(ops.repo_info(repo, runner), "", runner=runner)
    assert not plan.steps and "pull/3" in plan.reply


def test_parse_pr_reply():
    assert parse_pr("TITLE: Add login\nBODY:\n- one\n- two") == ("Add login", "- one\n- two")


# ----------------------------------------------------------------------------- graph: confirm before running
class FakeLLM:
    def __init__(self, text):
        self.text, self.calls = text, 0

    def invoke(self, prompt):
        self.calls += 1
        assert "<diff>" in prompt and "Co-Authored-By" in prompt      # the rule, not a request for one
        return type("R", (), {"content": self.text})()


def _run(app, text, thread="g"):
    cfg = {"configurable": {"thread_id": thread}}
    return app.invoke({"messages": [HumanMessage(content=text)], "active_project_root": ""}, cfg), cfg


def test_graph_asks_before_committing_and_calls_gemini_once(repo):
    (repo / "app.py").write_text("print('v5')\n")
    llm = FakeLLM("Bump app output to v5")
    app = build_git_graph(llm_factory=lambda key: llm, checkpointer=MemorySaver())
    cfg = {"configurable": {"thread_id": "g1"}}
    result = app.invoke({"messages": [HumanMessage(content="commit")], "active_project_root": str(repo)}, cfg)
    question = result["__interrupt__"][0].value
    assert question.startswith("⚙️ Agent muốn chạy lệnh git") and "Bump app output to v5" in question
    assert git(repo, "log", "-1", "--format=%s") == "Initial"           # nothing ran yet
    final = app.invoke(Command(resume="y"), cfg)
    assert git(repo, "log", "-1", "--format=%s") == "Bump app output to v5" and llm.calls == 1
    assert "## Git · xong" in final["messages"][-1].content


def test_graph_cancel_runs_nothing(repo):
    (repo / "app.py").write_text("print('v6')\n")
    app = build_git_graph(llm_factory=lambda key: FakeLLM("x"), checkpointer=MemorySaver())
    cfg = {"configurable": {"thread_id": "g2"}}
    app.invoke({"messages": [HumanMessage(content='commit "Change"')], "active_project_root": str(repo)}, cfg)
    final = app.invoke(Command(resume="n"), cfg)
    assert "Đã huỷ" in final["messages"][-1].content and git(repo, "log", "-1", "--format=%s") == "Initial"


def test_graph_status_needs_no_approval(repo):
    app = build_git_graph(llm_factory=lambda key: FakeLLM("x"), checkpointer=MemorySaver())
    result = app.invoke({"messages": [HumanMessage(content="status")], "active_project_root": str(repo)},
                        {"configurable": {"thread_id": "g3"}})
    assert "__interrupt__" not in result and "Nhánh: main" in result["messages"][-1].content


def test_git_agent_is_registered_and_routed():
    from hub.registry import AGENTS
    from hub.supervisor import keyword_route

    names = [a.name for a in AGENTS]
    assert "git" in names and next(a for a in AGENTS if a.name == "git").parallel_safe is False
    assert keyword_route("commit và push", names) == "git"
    assert keyword_route("tạo nhánh feature/login", names) == "git"
    assert keyword_route("commit message nên viết thế nào?", names) != "git"


def test_bare_git_command_means_status():
    from hub.registry import default_request
    assert default_request("git") == "status" and default_request("code") == "" and default_request(None) == ""
