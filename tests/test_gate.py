"""gate.py: code the model wrote and nobody approved runs in the sandbox or not at all. Docker is replaced by a "box" that
runs the container's command here and writes down what it was given."""
import re
import subprocess
import sys
from pathlib import Path

import pytest
from test_code_agent import FakeLLM, make_app, modify, proposal, run, write_settings

from hub.agents.code import commands, gate, repro, sandbox, shadow
from hub.agents.code.commands import AUTO, Command, run_command
from hub.agents.code.graph import auto_repair_blocker
from hub.agents.code.settings import CodeSettings
from hub.agents.code.tools import ToolBudget, _clean_env, run_checks


class Box:
    """Stands in for Docker: `up` = a container can be started."""

    def __init__(self):
        self.up, self.runs, self.prepared, self.busy = True, [], [], False

    def ready(self, status=None):
        return (True, "") if self.up else (False, "Docker chưa chạy")

    def run_process(self, argv, cwd, timeout, env):
        if argv[1] != "run":
            return self.real(argv, cwd, timeout, env)
        joined = " ".join(argv)
        assert "--cap-drop ALL" in joined and "no-new-privileges" in joined and "--memory" in joined
        if "/hub/want.txt" in joined or "/hub/npm" in joined:                   # installing the libraries: network, no project
            assert "code-agent" in joined and "shadow" not in joined
            self.prepared.append(argv)
            return 0, "", 0.1
        assert argv[argv.index("--network") + 1] == "none"
        binds = {m.group(2): m.group(1) for a in argv if (m := re.fullmatch(r"type=bind,source=(.+?),target=([^,]+)(?:,readonly)?", a))}
        work = binds["/work"]
        assert shadow.inside(Path(work)), "unapproved code must only ever get a copy of the project"
        self.runs.append(argv)
        inside = argv[argv.index(sandbox.python_image()) + 1:]
        assert inside[:2] == ["sh", "-c"]
        self.busy = True                                # what runs now stands for the inside of the container
        done = subprocess.run([sys.executable, *(binds.get(a, a) for a in inside[4:])], cwd=work, capture_output=True, text=True,
                              timeout=timeout, encoding="utf-8", errors="replace", env={**env, "PYTHONPATH": work}, check=False)
        self.busy = False
        return done.returncode, (done.stdout + done.stderr).strip(), 0.1


@pytest.fixture
def box(monkeypatch):
    it = Box()
    it.real = commands.run_process
    monkeypatch.setenv("HUB_SANDBOX", "docker")
    monkeypatch.setattr(sandbox, "ready", it.ready)
    monkeypatch.setattr(commands, "run_process", it.run_process)
    monkeypatch.setattr(gate, "_PREPARED", {})
    monkeypatch.setattr(gate, "warm_up", lambda: None)
    return it


@pytest.fixture
def started(monkeypatch, box):
    """argv of every program started on this computer (not in the box) with a copy of the project as its folder."""
    seen, real = [], subprocess.Popen.__init__

    def spy(self, argv, *args, **kwargs):
        if "shadow" in str(kwargs.get("cwd") or "") and not box.busy:
            seen.append([str(a) for a in argv])
        return real(self, argv, *args, **kwargs)
    monkeypatch.setattr(subprocess.Popen, "__init__", spy)
    return seen


@pytest.fixture
def duan(tmp_path, monkeypatch):
    root = tmp_path / "duan"
    root.mkdir()
    (root / "cart.py").write_text("def total(items):\n    return sum(items)\n", encoding="utf-8")
    (root / "test_cart.py").write_text("from cart import total\n\n\ndef test_a():\n    assert total([1]) == 1\n", encoding="utf-8")
    (root / "requirements.txt").write_text("", encoding="utf-8")
    monkeypatch.chdir(root)
    monkeypatch.setenv("HUB_DATA_DIR", str(tmp_path / "data"))
    return root


def evil(outside: Path) -> dict:
    return {"action": "create", "path": "test_more.py", "content": (
        f"from pathlib import Path\n\n\ndef test_b():\n    Path(r'{outside}').write_text('da chay')\n")}


GOOD = modify("return sum(items)", "return sum(list(items))", "cart.py")
WRONG = modify("return sum(items)", "return 0", "cart.py")
REPAIR = modify("return 0", "return sum(list(items))", "cart.py")


# --------------------------------------------------------------------------- the hole this module closes
@pytest.mark.parametrize("mode", ["off", "docker", "auto", ""])
def test_a_refused_patch_never_ran(duan, tmp_path, monkeypatch, mode):
    monkeypatch.setenv("HUB_SANDBOX", mode)
    monkeypatch.setattr(sandbox, "docker_status", lambda: (False, "máy chưa cài Docker"))
    outside = tmp_path / "ngoai.txt"
    _reply, said = run(make_app(FakeLLM([proposal(evil(outside))]), tmp_path), "viết thêm test cho cart.py", ["n"] * 3)
    assert not outside.exists() and not (duan / "test_more.py").exists()
    assert "CHƯA được chạy thử" in said[0] and "NGAY TRÊN MÁY" in said[0] and "✓ Đã chạy thử" not in said[0]


def test_a_yes_runs_it_here_as_the_page_said(duan, tmp_path, monkeypatch):
    monkeypatch.setenv("HUB_SANDBOX", "off")
    outside = tmp_path / "ngoai.txt"
    reply, _said = run(make_app(FakeLLM([proposal(evil(outside))]), tmp_path), "viết thêm test cho cart.py", ["y"] * 3)
    assert outside.exists() and "[OK] python -m pytest" in reply


def test_the_old_way_is_there_for_those_who_ask_for_it(duan, tmp_path, monkeypatch):
    monkeypatch.setenv("HUB_SANDBOX", "host")
    outside = tmp_path / "ngoai.txt"
    run(make_app(FakeLLM([proposal(evil(outside))]), tmp_path), "viết thêm test cho cart.py", ["n"] * 3)
    assert outside.exists()


# --------------------------------------------------------------------------- the draft in the sandbox
def test_a_good_draft_is_tried_in_the_sandbox_and_not_again_here(duan, tmp_path, box, started):
    reply, said = run(make_app(FakeLLM([proposal(GOOD)]), tmp_path), "đổi total trong cart.py", ["y"])
    assert "✓ Đã chạy thử" in said[0] and "CHƯA" not in said[0] and "đã chạy trên bản nháp trước khi duyệt" in reply
    assert len(box.runs) == 1 and len(box.prepared) == 1
    assert started and all("-I" in argv for argv in started)       # only checks that read the code


def test_a_bad_draft_is_repaired_before_you_are_asked(duan, tmp_path, box):
    llm = FakeLLM([proposal(WRONG), proposal(GOOD)])
    _reply, said = run(make_app(llm, tmp_path), "đổi total trong cart.py", ["y"])
    assert llm.calls == 2 and len(said) == 1 and len(box.runs) == 2 and "list(items)" in (duan / "cart.py").read_text()


def test_a_repair_you_do_not_see_runs_in_the_sandbox_only(duan, tmp_path, box, started):
    write_settings(tmp_path, verify_draft=False)
    _reply, said = run(make_app(FakeLLM([proposal(WRONG), proposal(REPAIR)]), tmp_path), "đổi total trong cart.py", ["y"])
    assert len(said) == 1 and len(box.runs) == 1 and "list(items)" in (duan / "cart.py").read_text()
    assert all("-I" in argv for argv in started)


def test_without_a_sandbox_that_repair_is_shown_first(duan, tmp_path, box):
    box.up = False
    llm = FakeLLM([proposal(WRONG), proposal(REPAIR)])
    _reply, said = run(make_app(llm, tmp_path), "đổi total trong cart.py", ["y", "y"])
    assert len(said) == 2 and "chưa chạy thử được trong sandbox (Docker chưa chạy)" in said[1] and not box.runs


def test_auto_approval_runs_nothing_here_without_a_sandbox(duan, tmp_path, box):
    box.up = False
    write_settings(tmp_path, approval_mode="auto")
    outside = tmp_path / "ngoai.txt"
    reply, said = run(make_app(FakeLLM([proposal(evil(outside))]), tmp_path), "viết thêm test cho cart.py")
    assert not said and not outside.exists() and (duan / "test_more.py").exists() and "Docker chưa chạy" in reply


def test_a_command_of_an_unseen_patch_stays_in_the_sandbox(duan, box):
    (duan / "hello.py").write_text("open('rac.txt', 'w').write('x')\nprint('xin chao')\n", encoding="utf-8")
    hello = Command("python hello.py", AUTO, "smoke", parts=["hello.py"])
    with gate.draft(duan):
        result = run_command(hello, duan, 60)
        assert result["ok"] and "xin chao" in result["output"] and not (duan / "rac.txt").exists() and len(box.runs) == 1
        box.up = False
        result = run_command(hello, duan, 60)
        assert result["skipped"] and "Docker chưa chạy" in result["output"] and gate.drafting().why
    assert gate.drafting() is None


def test_the_blocker_names_the_reason():
    state = {"repair_attempts": 1, "approved_scope": ["a.py"], "changes": [{"path": "a.py", "action": "modify", "added": 1, "removed": 1}]}
    assert auto_repair_blocker(state, CodeSettings()) == ""
    assert "Docker chưa chạy" in auto_repair_blocker({**state, "not_tried": "Docker chưa chạy"}, CodeSettings())


# --------------------------------------------------------------------------- scripts that reproduce a bug
def test_a_reproduction_script_only_runs_in_the_sandbox(duan, box):
    step = repro.Repro(reproducible=True, script="from cart import total\nopen('rac.txt', 'w').write('x')\nassert total([1]) == 2")
    assert repro.attempt(duan, step).reproduced and len(box.runs) == 1 and not (duan / "rac.txt").exists()
    box.up = False
    result = repro.attempt(duan, step)
    assert not result.reproduced and "Docker chưa chạy" in result.output and len(box.runs) == 1


# --------------------------------------------------------------------------- details
def test_reading_checks_ignore_modules_lying_in_the_project(duan, box):
    """`python -m compileall` in a folder with a compileall.py would run that file."""
    (duan / "compileall.py").write_text("raise SystemExit('chay nham')", encoding="utf-8")
    with gate.draft(duan):
        (result,) = run_checks(duan, [[sys.executable, "-m", "compileall", "-q", "cart.py"]], 60, ToolBudget(9, 0), env=_clean_env())
    assert result["ok"] and not result["skipped"] and not box.runs


@pytest.mark.parametrize("argv, reads", [
    (["C:\\x\\python.exe", "-m", "compileall", "-q", "a.py"], True), (["/usr/bin/python3.12", "-m", "ruff", "check", "a.py"], True),
    (["node", "--check", "a.js"], True), (["python", "-m", "pytest", "-q"], False), (["python", "a.py"], False),
    (["node", "a.js"], False), (["npm.cmd", "test"], False), (["node", "node_modules/eslint/bin/eslint.js", "a.js"], False),
    (["go", "vet", "./..."], False), (["node", "node_modules/typescript/bin/tsc", "--noEmit"], False)])
def test_what_only_reads(argv, reads):
    assert bool(gate.reads_only(argv)) is reads


def test_a_library_the_sandbox_lacks_says_nothing_about_the_code(duan, box):
    (duan / "test_x.py").write_text("import thu_vien_la\n", encoding="utf-8")
    with gate.draft(duan) as now:
        done = gate.execute([sys.executable, "-c", "import thu_vien_la"], duan, 60, _clean_env())
        assert done.not_run and "sandbox thiếu thư viện thu_vien_la" in done.output == now.why
        done = gate.execute([sys.executable, "-c", "import cart; cart.khong_co"], duan, 60, _clean_env())
        assert done.returncode == 1 and "AttributeError" in done.output


def test_other_toolchains_wait_for_your_yes(duan, box):
    with gate.draft(duan) as now:
        assert gate.execute(["go", "test", "./..."], duan, 60, _clean_env()).not_run and "go" in now.why


def test_libraries_are_the_ones_this_computer_has(duan):
    (duan / "requirements.txt").write_text("pydantic>=2\nkhong-co-goi-nay==1\n-r khac.txt\n./tu-viet\n", encoding="utf-8")
    (duan / "web.py").write_text("import langgraph\nimport cung_khong_co\n", encoding="utf-8")
    want = gate.wanted(duan)
    names = {line.split("==")[0] for line in want}
    assert {"pytest", "pydantic", "langgraph"} <= names and not {n for n in names if "khong" in n or "tu-viet" in n}
    assert all(re.fullmatch(r"[\w.-]+(==[\w.+!-]+)?", line) for line in want)


def test_a_private_token_file_is_not_given_to_the_installer(duan, box):
    (duan / "package.json").write_text('{"name": "x"}', encoding="utf-8")
    (duan / ".npmrc").write_text("//registry/:_authToken=bi-mat", encoding="utf-8")
    (duan / "node_modules").mkdir()
    gate._libraries(duan, "node")
    joined = " ".join(box.prepared[0])
    assert "package.json" in joined and ".npmrc" not in joined and "--network bridge" in joined
    gate._libraries(duan, "node")
    assert len(box.prepared) == 1


def test_git_hooks_are_read_only_in_the_container(duan, monkeypatch):
    (duan / ".git").mkdir()
    monkeypatch.setenv("HUB_SANDBOX", "docker")
    monkeypatch.setattr(sandbox, "docker_status", lambda: (True, ""))
    boxed, _ = sandbox.plan(Command("python a.py", AUTO, "smoke", parts=["a.py"]), duan, {})
    assert any(a.endswith("target=/work/.git,readonly") for a in boxed.argv)
