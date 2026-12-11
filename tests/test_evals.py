"""Code Agent eval harness: task set validity, scoring, cost accounting (fake LLM, no network)."""
import json

import pytest

from hub.evals import code_eval as ev

ADD_ONLY = "def add(a, b):\n    return a + b\n"
SOLVE = {"analysis": "thêm sub", "plan": ["thêm"], "risks": [], "edits": [
    {"path": "calc.py", "action": "modify", "old_str": ADD_ONLY,
     "new_str": ADD_ONLY + "\n\ndef sub(a, b):\n    return a - b\n"}]}


class FakeLLM:
    def __init__(self, *answers):
        self.answers, self.calls = list(answers), 0

    def __call__(self, key):
        return self

    def with_structured_output(self, schema):
        outer = self

        class _R:
            def invoke(self, prompt):
                outer.calls += 1
                return schema(**outer.answers[min(outer.calls - 1, len(outer.answers) - 1)])
        return _R()


def task(task_id="add-function"):
    return ev.load_tasks(only=[task_id])[0]


@pytest.mark.parametrize("path, minimum", [(ev.DEFAULT_TASKS, 6), (ev.HARD_TASKS, 5)])
def test_task_sets_are_valid(tmp_path, path, minimum):
    tasks = ev.load_tasks(path)
    assert len({t["id"] for t in tasks}) == len(tasks) >= minimum
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=6) as pool:            # each check runs pytest twice in a subprocess
        problems = [p for found in pool.map(lambda t: ev.check_task(t, tmp_path), tasks) for p in found]
    assert problems == []


def test_hard_tasks_json_matches_its_generator():
    import runpy
    generated = runpy.run_path(str(ev.HARD_TASKS.with_name("build_hard_tasks.py")))["tasks"]
    stored = json.loads(ev.HARD_TASKS.read_text(encoding="utf-8"))["tasks"]
    assert generated == stored, "chạy lại: python benchmarks/build_hard_tasks.py"


def test_hard_projects_do_not_fit_the_hard_set_context():
    """`hub-eval --hard` runs with HARD_CONTEXT_CHARS so the agent has to explore."""
    for t in ev.load_tasks(ev.HARD_TASKS):
        assert sum(len(v) for v in t["files"].values()) > ev.HARD_CONTEXT_CHARS, t["id"]


def test_solved_task_passes_and_cost_is_recorded(tmp_path):
    llm = FakeLLM(SOLVE)
    result = ev.run_task(task(), tmp_path, {"auto_run_tests": False}, llm_factory=llm)
    assert result["passed"] and result["llm_calls"] == 1 and result["files_changed"] == ["calc.py"]
    assert "hoàn tất" in result["report"] and result["agent_error"] == ""


def test_unsolved_task_fails_with_reason(tmp_path):
    llm = FakeLLM({"analysis": "không biết làm", "edits": []})
    result = ev.run_task(task(), tmp_path, {"auto_run_tests": False}, llm_factory=llm)
    assert not result["passed"] and "Không có chỉnh sửa" in result["agent_error"]
    assert "pytest_tail" in result
    text = ev.summarize([result])
    assert "FAIL" in text and "Đạt 0/1" in text and "add-function" in text


def test_tool_loop_calls_are_counted(tmp_path):
    llm = FakeLLM({"analysis": "xem", "edits": [], "tool_calls": [{"tool": "read", "path": "calc.py"}]}, SOLVE)
    result = ev.run_task(task(), tmp_path, {"auto_run_tests": False}, llm_factory=llm)
    assert result["passed"] and result["llm_calls"] == 2 and result["loop_calls"] == 1


def test_settings_overrides_are_checked():
    assert ev._parse_set(["explore_rounds=0", "max_llm_calls=4"]) == {"explore_rounds": 0, "max_llm_calls": 4}
    with pytest.raises(SystemExit):
        ev._parse_set(["approval_mode=approve"])
    with pytest.raises(SystemExit):
        ev._parse_set(["explore_rounds=99"])


def test_cli_writes_jsonl(tmp_path, monkeypatch):
    monkeypatch.setattr(ev, "run_task", lambda t, w, s, llm_factory=None: {"task": t["id"], "passed": True,
                                                                          "llm_calls": 1, "settings": s})
    assert ev.main(["--only", "add-function", "--out", str(tmp_path), "--set", "explore_rounds=0"]) == 0
    assert ev.main(["--hard", "--only", "hard-decoy-same-function-name", "--out", str(tmp_path)]) == 0
    lines = next(tmp_path.glob("code-*.jsonl")).read_text(encoding="utf-8").splitlines()
    assert json.loads(lines[0])["settings"] == {"explore_rounds": 0}
