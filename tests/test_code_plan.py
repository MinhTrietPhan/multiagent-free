"""/code plan: one request makes the plan, one approval, every step a normal round, committed on a hub/ branch."""
import shutil
import subprocess

import pytest

from hub import build_hub
from hub.agents.base import AgentSpec
from hub.agents.code import plan as plans
from hub.agents.code.graph import build_code_graph
from hub.agents.git import ops
from hub.cli import run_turn
from hub.questions import PLAN, classify

ADD_ONLY = "def add(a, b):\n    return a + b\n"
SUB = "\n\ndef sub(a, b):\n    return a - b\n"
MUL = "\n\ndef mul(a, b):\n    return a * b\n"
needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")


class FakeLLM:
    """Plans for PlanDraft, patches for AgentStep, in order; records the prompts."""

    def __init__(self, plans_, steps):
        self.plans, self.steps = list(plans_), list(steps)
        self.plan_prompts, self.step_prompts = [], []

    def with_structured_output(self, schema):
        outer = self

        class _R:
            def invoke(self, prompt):
                if schema.__name__ == "PlanDraft":
                    outer.plan_prompts.append(prompt)
                    return schema(**outer.plans.pop(0))
                outer.step_prompts.append(prompt)
                return schema(**outer.steps.pop(0))
        return _R()


def step_patch(old, new, path="src/calc.py", analysis="đã làm"):
    return {"analysis": analysis, "plan": ["sửa"], "risks": [],
            "edits": [{"path": path, "action": "modify", "old_str": old, "new_str": new}]}


TWO_STEPS = {"summary": "calc có sub và mul", "steps": [
    {"title": "Add sub", "detail": "thêm hàm sub(a, b)", "files": ["src/calc.py"],
     "check": "python -m pytest tests/test_calc.py"},
    {"title": "Add mul", "detail": "thêm hàm mul(a, b)", "files": ["src/calc.py"]},
]}


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=True).stdout.strip()


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / "proj"
    (root / "src").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "pyproject.toml").write_text('[project]\nname = "x"\n')
    (root / "src" / "calc.py").write_text(ADD_ONLY)
    (root / "tests" / "test_calc.py").write_text("from src.calc import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n")
    monkeypatch.chdir(root)
    monkeypatch.setenv("HUB_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("HUB_WORKSPACE_ROOTS", raising=False)
    return root


@pytest.fixture
def repo(project):
    git(project, "init", "-q", "-b", "main")
    git(project, "config", "user.email", "dev@example.com")
    git(project, "config", "user.name", "Dev")
    git(project, "config", "commit.gpgsign", "false")
    git(project, "add", "-A")
    git(project, "commit", "-q", "-m", "Initial")
    return project


def make_app(llm, tmp_path):
    spec = AgentSpec("code", "test", build_code_graph(llm_factory=lambda key: llm, backup_root=tmp_path / "bk"))
    return build_hub([spec], llm_factory=lambda: (_ for _ in ()).throw(AssertionError("supervisor LLM called")))


def run(app, text, answers=(), thread="t"):
    asked, shown, it = [], [], iter(answers)

    def ask(_prompt):
        asked.append(str(shown[-1]) if shown else "")      # the question is printed (say) before the prompt
        return next(it)
    reply = run_turn(app, text, {"configurable": {"thread_id": thread}}, ask=ask, say=shown.append, forced="code")
    return reply, asked


# ----------------------------------------------------------------------------- parsing
@pytest.mark.parametrize("text, expected", [
    ("plan thêm đăng nhập", ("new", "thêm đăng nhập")), ("/code plan: thêm X", ("new", "thêm X")),
    ("lập kế hoạch làm game 3D", ("new", "làm game 3D")), ("plan", ("show", "")), ("plan huỷ", ("cancel", "")),
    ("plan bỏ qua", ("skip", "")), ("tiếp", ("resume", "tiếp")), ("làm tiếp", ("resume", "làm tiếp")),
    ("sửa hàm add", ("", "sửa hàm add")), ("planet.py bị lỗi", ("", "planet.py bị lỗi")),
])
def test_parse_command(text, expected):
    assert plans.parse_command(text) == expected


@pytest.mark.parametrize("answer, expected", [("y", "yes"), ("ok", "yes"), ("n", "no"), ("huỷ", "no"),
                                              ("bỏ bước 2", "revise")])
def test_parse_answer(answer, expected):
    assert plans.parse_answer(answer)[0] == expected


def test_branch_names_are_ascii_slugs():
    assert plans.slug("Thêm đăng nhập + phân quyền cho Admin!") == "them-dang-nhap-phan-quyen-cho-admin"


# ----------------------------------------------------------------------------- the whole flow on a hub branch
@needs_git
def test_plan_on_a_hub_branch_runs_every_step_after_one_approval(repo, tmp_path):
    llm = FakeLLM([TWO_STEPS], [step_patch(ADD_ONLY, ADD_ONLY + SUB, analysis="thêm sub"),
                                step_patch("return a - b\n", "return a - b\n" + MUL, analysis="thêm mul")])
    app = make_app(llm, tmp_path)
    reply, asked = run(app, "plan thêm sub và mul", ["y"])
    assert len(asked) == 1 and classify(asked[0]) == PLAN
    assert "hub/them-sub-va-mul" in asked[0] and "1. Add sub" in asked[0] and "2–6 request" in asked[0]
    assert "2/2 bước xong" in reply and "/git merge" in reply
    assert git(repo, "branch", "--show-current") == "hub/them-sub-va-mul"
    assert git(repo, "log", "--format=%s", "main..HEAD").splitlines() == ["Add mul", "Add sub"]
    assert git(repo, "show", "main:src/calc.py").replace("\r\n", "\n") == ADD_ONLY.strip()  # main untouched
    assert "def mul" in (repo / "src" / "calc.py").read_text()
    assert "[Việc của bước 2/2] Add mul" in llm.step_prompts[1] and "[đã xong] Add sub" in llm.step_prompts[1]
    saved = plans.load_plan(repo)
    assert [s["status"] for s in saved["steps"]] == ["done", "done"] and saved["requests"] == 3


@needs_git
def test_uncommitted_work_is_carried_along_but_never_committed(repo, tmp_path):
    (repo / "notes.txt").write_text("của tôi\n", encoding="utf-8")
    llm = FakeLLM([{"steps": [TWO_STEPS["steps"][0]]}], [step_patch(ADD_ONLY, ADD_ONLY + SUB)])
    _, asked = run(make_app(llm, tmp_path), "plan thêm sub", ["y"])
    assert "thay đổi chưa commit" in asked[0]
    assert git(repo, "show", "--name-only", "--format=", "HEAD").splitlines() == ["src/calc.py"]
    assert "notes.txt" in git(repo, "status", "--porcelain")


@needs_git
def test_typed_changes_revise_the_plan_with_one_more_request(repo, tmp_path):
    one = {"steps": [TWO_STEPS["steps"][0]]}
    llm = FakeLLM([TWO_STEPS, one], [step_patch(ADD_ONLY, ADD_ONLY + SUB)])
    reply, asked = run(make_app(llm, tmp_path), "plan thêm sub và mul", ["chỉ cần sub thôi, bỏ mul", "y"])
    assert len(llm.plan_prompts) == 2 and "chỉ cần sub thôi" in llm.plan_prompts[1]
    assert "<previous_plan>" in llm.plan_prompts[1] and "Đã sửa kế hoạch 1/3" in asked[1]
    assert "1/1 bước xong" in reply


@needs_git
def test_cancelling_the_plan_changes_nothing(repo, tmp_path):
    llm = FakeLLM([TWO_STEPS], [])
    reply, _ = run(make_app(llm, tmp_path), "plan thêm sub và mul", ["n"])
    assert "Đã huỷ kế hoạch, chưa sửa file nào" in reply
    assert git(repo, "branch", "--show-current") == "main" and plans.load_plan(repo) is None


# ----------------------------------------------------------------------------- without git: every step asks
def test_without_git_each_step_asks_and_tiep_resumes(project, tmp_path):
    mul = step_patch("return a - b\n", "return a - b\n" + MUL)
    llm = FakeLLM([TWO_STEPS], [step_patch(ADD_ONLY, ADD_ONLY + SUB), mul, mul])   # step 2 is proposed twice
    app = make_app(llm, tmp_path)
    reply, asked = run(app, "plan thêm sub và mul", ["y", "y", "n"])
    assert "mỗi bước hỏi duyệt" in asked[0] and "y = áp dụng" in asked[1] and "y = áp dụng" in asked[2]
    assert "1/2 bước xong" in reply and "/code tiếp" in reply
    assert [s["status"] for s in plans.load_plan(project)["steps"]] == ["done", "pending"]
    reply, asked = run(app, "tiếp", ["y"])
    assert len(asked) == 1 and "2/2 bước xong" in reply and "def mul" in (project / "src" / "calc.py").read_text()


def test_a_failing_step_stops_the_plan_and_can_be_shown_or_skipped(project, tmp_path):
    bad = step_patch("không có đoạn này", "x")
    llm = FakeLLM([TWO_STEPS], [bad, bad, bad, bad])
    app = make_app(llm, tmp_path)
    reply, _ = run(app, "plan thêm sub và mul", ["y"])
    assert "0/2 bước xong" in reply and "❌ 1. Add sub" in reply
    shown, _ = run(app, "plan")
    assert "❌ 1. Add sub" in shown and "Làm tiếp từ bước 1" in shown
    skipped, _ = run(app, "plan bỏ qua")
    assert "Đã bỏ qua bước 1" in skipped and "⏭ 1. Add sub" in skipped
    dropped, _ = run(app, "plan huỷ")
    assert "Đã huỷ kế hoạch" in dropped and plans.load_plan(project) is None


def test_a_step_already_done_needs_no_change(project, tmp_path):
    nothing = {"analysis": "sub đã có từ bước trước", "plan": [], "risks": [], "edits": []}
    llm = FakeLLM([{"steps": [TWO_STEPS["steps"][0]]}], [nothing])
    reply, _ = run(make_app(llm, tmp_path), "plan thêm sub", ["y"])
    assert "1/1 bước xong" in reply and "sub đã có từ bước trước" in reply


def test_tiep_without_a_plan_is_a_normal_request(project):
    assert plans.load_plan(project) is None
    assert plans.parse_command("tiếp")[0] == "resume"          # resolve() then falls back to a normal task


# ----------------------------------------------------------------------------- /git merge
@needs_git
def test_git_merge_brings_the_hub_branch_back(repo):
    git(repo, "switch", "-q", "-c", "hub/them-sub")
    (repo / "src" / "calc.py").write_text(ADD_ONLY + SUB)
    git(repo, "commit", "-qam", "Add sub")
    plan = ops.plan_merge(ops.repo_info(repo), "")
    assert [s["label"] for s in plan.steps] == ["git switch main", "git merge --no-edit hub/them-sub"]
    assert "1 commit" in "\n".join(plan.header)
    assert "## Git · xong" in ops.execute(plan.as_dict())
    assert git(repo, "branch", "--show-current") == "main" and "def sub" in (repo / "src" / "calc.py").read_text()
    assert "hub/them-sub" in git(repo, "branch")                                       # never deleted
    again = ops.plan_merge(ops.repo_info(repo), "hub/them-sub")
    assert "không có gì để gộp" in again.reply


@needs_git
def test_git_merge_refuses_a_dirty_tree_and_unknown_branches(repo):
    assert "Gõ `/git merge <nhánh>`" in ops.plan_merge(ops.repo_info(repo), "").reply
    assert "Không có nhánh" in ops.plan_merge(ops.repo_info(repo), "nope").reply
    (repo / "src" / "calc.py").write_text("x = 1\n")
    assert "chưa commit" in ops.plan_merge(ops.repo_info(repo), "hub/x").reply
    assert ops.parse_request("merge hub/x") == ("merge", "hub/x") and ops.parse_request("merge") == ("merge", "")


def test_plan_page_has_its_own_buttons():
    from hub.interfaces.telegram.buttons import buttons_for
    page = "📋 KẾ HOẠCH · proj\nYêu cầu: x"
    assert classify(page) == PLAN and buttons_for(page) == [[("▶ Làm theo kế hoạch", "y"), ("❌ Huỷ", "n")]]


THREE_FILES = {"summary": "mã giảm giá", "steps": [
    {"title": "Tạo file coupon.py", "detail": "hàm giam", "files": ["coupon.py"]},
    {"title": "Viết test cho coupon", "detail": "", "files": ["tests/test_coupon.py"]},
]}
COUPON = {"analysis": "tạo coupon.py", "plan": ["tạo"], "risks": [], "edits": [
    {"path": "coupon.py", "action": "create", "content": "def giam(ma, tong):\n    return tong * 0.9 if ma == 'SALE10' else tong\n"}]}
COUPON_TEST = {"analysis": "viết test", "plan": ["test"], "risks": [], "edits": [
    {"path": "tests/test_coupon.py", "action": "create", "content": "from coupon import giam\n\n\ndef test_giam():\n    assert giam('SALE10', 100) == 90\n"}]}


def test_the_later_steps_are_not_what_is_left_of_this_one(project, tmp_path):
    first = {**COUPON, "remaining": ["Viết unit test cho coupon", "sửa tests/test_coupon.py"]}
    llm = FakeLLM([THREE_FILES], [first, COUPON_TEST])
    reply, _ = run(make_app(llm, tmp_path), "plan thêm mã giảm giá", ["y"] * 4)
    assert "2/2 bước xong" in reply and not llm.steps


def test_an_extra_round_that_writes_nothing_does_not_undo_a_finished_step(project, tmp_path):
    first = {**COUPON, "remaining": ["làm gọn thêm"]}
    nothing = {"analysis": "Tôi sẽ làm phần còn lại sau.", "plan": [], "risks": [], "edits": []}
    llm = FakeLLM([THREE_FILES], [first, nothing, COUPON_TEST])
    reply, _ = run(make_app(llm, tmp_path), "plan thêm mã giảm giá", ["y"] * 4)
    assert "2/2 bước xong" in reply


def test_what_is_left_inside_the_step_is_still_done():
    from hub.agents.code.graph import left_in_step
    state = {"plan": THREE_FILES, "plan_index": 0, "step_files": ["coupon.py"]}
    assert left_in_step(state, ["thêm mã SALE20 vào coupon.py", "Viết test cho coupon"]) == ["thêm mã SALE20 vào coupon.py"]
    assert left_in_step({**state, "step_files": []}, ["Viết test cho coupon"]) == ["Viết test cho coupon"]
