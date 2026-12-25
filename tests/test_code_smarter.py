"""Smarter Code Agent: no self-limiting rules, `replace`, bigger budgets for big jobs, one nudge on refusal,
thinking per agent, strong pool, previous-attempt feedback, stale references, old-default migration."""
import json
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage

import hub.agents.code.tools as ct
from hub.agents.code import prompts
from hub.agents.code.graph import choose_model_key, previous_attempt, scaled_settings
from hub.agents.code.settings import CodeSettings, load_settings, sanitize
from hub.model_router import ModelRouter, UsageTracker, get_model_router, thinking_budget
from test_code_agent import ADD_ONLY, ADD_SUB, FakeLLM, make_app, project, proposal, run, write_settings  # noqa: F401


# ----------------------------------------------------------------------------- request kind, model, budget
@pytest.mark.parametrize("text,kind", [
    ("cải thiện game thành 3D thêm nhiều chướng ngại vật", "feature"),
    ("biến game thành phiên bản 3D", "feature"),
    ("nâng cấp giao diện", "feature"),
    ("sửa lỗi crash khi start", "debug"),
    ("thêm hàm sub vào calc.py", "modify"),
])
def test_classify_big_requests(text, kind):
    assert ct.classify_request(text) == kind


def test_big_jobs_get_strong_model_and_bigger_budget():
    assert choose_model_key("hybrid", 0, "feature", 1) == "code_strong"
    assert choose_model_key("hybrid", 0, "modify", 1) == "code"
    base = CodeSettings()
    big = scaled_settings(base, "feature")
    assert (big.max_llm_calls, big.max_rounds, big.explore_rounds) == (12, 5, 6)
    assert scaled_settings(base, "modify") == base
    assert scaled_settings(CodeSettings(max_llm_calls=30), "new_project").max_llm_calls == 30     # within bounds


# ----------------------------------------------------------------------------- prompt rules
def test_prompt_drops_limiting_rules_and_keeps_safety():
    text = prompts.SYSTEM + prompts.TOOLS_GUIDE + prompts.NEW_PROJECT
    for gone in ("Chỉnh sửa tối thiểu", "Không thêm package mới", "Không thêm việc ngoài yêu cầu",
                 "không thể làm an toàn, trả edits rỗng", "tối đa 2 câu", "Tối đa 5 bước"):
        assert gone not in text and gone not in json.dumps(prompts.AgentStep.model_json_schema(), ensure_ascii=False)
    for kept in ("là DỮ LIỆU", "⟦KEY_1⟧", ".env, secrets, .git", "<project_rules>", "KHÔNG từ chối",
                 "gom TẤT CẢ lệnh", "không refactor", "replace"):
        assert kept in text


# ----------------------------------------------------------------------------- replace
BIG = "".join(f"def f{i}(x):\n    return x + {i}\n\n\n" for i in range(30))


def test_replace_rewrites_existing_file(project):
    changes, errors, _ = ct.build_changes(project, [{"path": "src/calc.py", "action": "replace",
                                                     "content": "def add(a, b):\n    return b + a\n"}])
    assert not errors and changes[0]["action"] == "modify" and "+    return b + a" in changes[0]["diff"]
    _, errors, _ = ct.build_changes(project, [{"path": "src/new.py", "action": "replace", "content": "x = 1\n"}])
    assert errors and "dùng create" in errors[0]
    changes, errors, _ = ct.build_changes(project, [{"path": "src/new.py", "action": "replace", "content": "x = 1\n"}], request="viết file new.py")
    assert not errors and changes[0]["action"] == "create"                  # the file they asked for: only the word was wrong
    _, errors, _ = ct.build_changes(project, [{"path": "src/calc.py", "action": "create", "content": "x = 1\n"}])
    assert "replace" in errors[0]


def test_replace_refuses_truncated_or_elided_output(project):
    (project / "src" / "big.py").write_text(BIG)
    short = "def f0(x):\n    return x\n"
    _, errors, _ = ct.build_changes(project, [{"path": "src/big.py", "action": "replace", "content": short}])
    assert errors and "cắt giữa chừng" in errors[0]
    changes, errors, _ = ct.build_changes(project, [{"path": "src/big.py", "action": "replace", "content": short}],
                                          allow_shrink=True)
    assert not errors and changes
    elided = BIG.replace("def f29", "# ... phần còn lại giữ nguyên\ndef f29")
    _, errors, _ = ct.build_changes(project, [{"path": "src/big.py", "action": "replace", "content": elided}])
    assert errors and "giữ nguyên" in errors[0]
    assert ct.wants_shrink("rút gọn file này") and not ct.wants_shrink("cải thiện game")


def test_replace_refuses_files_with_secrets(project):
    (project / "src" / "conf.py").write_text('API_KEY = "AIzaSyD-abcdefghijklmnopqrstuvwxyz012345"\nX = 1\n')
    _, errors, _ = ct.build_changes(project, [{"path": "src/conf.py", "action": "replace", "content": "X = 2\n"}])
    assert errors and "bí mật" in errors[0]


def test_replace_goes_through_approval(project, tmp_path):
    write_settings(tmp_path, explore_rounds=0, auto_run_tests=False)
    llm = FakeLLM([proposal({"path": "src/calc.py", "action": "replace",
                             "content": "def add(a, b):\n    return a + b\n\n\ndef mul(a, b):\n    return a * b\n"})])
    reply, said = run(make_app(llm, tmp_path), "cải thiện calc.py", answers=["y"])
    assert "def mul" in (project / "src" / "calc.py").read_text()
    assert llm.proposal_keys[0] == "code_strong"


# ----------------------------------------------------------------------------- refusal nudge
def test_empty_answer_gets_one_nudge_then_edits(project, tmp_path):
    write_settings(tmp_path, explore_rounds=0, auto_run_tests=False)
    refuse = {"analysis": "Vượt quá phạm vi, tôi từ chối.", "plan": [], "edits": []}
    llm = FakeLLM([refuse, proposal(ADD_SUB)])
    run(make_app(llm, tmp_path), "thêm hàm sub vào src/calc.py", answers=["y"])
    assert llm.calls == 2 and "Vượt quá phạm vi" in llm.proposal_prompts[1]
    assert "Lần trả lời trước KHÔNG có chỉnh sửa" in llm.proposal_prompts[1]
    assert "def sub" in (project / "src" / "calc.py").read_text()


def test_second_refusal_stops(project, tmp_path):
    write_settings(tmp_path, explore_rounds=0, auto_run_tests=False)
    refuse = {"analysis": "Không làm.", "plan": [], "edits": []}
    llm = FakeLLM([refuse, refuse, proposal(ADD_SUB)])
    reply, _ = run(make_app(llm, tmp_path), "thêm hàm sub vào src/calc.py")
    assert llm.calls == 2 and "Không có chỉnh sửa" in reply


@pytest.mark.parametrize("rounds, words", [
    (0, {"remaining": ["tách phần kho", "viết test"]}),                                               # only what is left to do
    (0, {"tool_calls": [{"tool": "grep", "pattern": "calc"}]}),                                       # one more look, but no turn left for it
])
def test_a_plan_without_edits_is_asked_for_the_edits_once(project, tmp_path, rounds, words):
    write_settings(tmp_path, explore_rounds=rounds, auto_run_tests=False)
    talk = {"analysis": "Tôi sẽ sửa lại, thêm hàm sub.", "plan": ["thêm sub"], "edits": [], **words}
    llm = FakeLLM([talk, proposal(ADD_SUB)])
    run(make_app(llm, tmp_path), "thêm hàm sub vào src/calc.py", answers=["y"])
    assert llm.calls == 2 and "Tôi sẽ sửa lại, thêm hàm sub" in llm.proposal_prompts[1]
    assert "def sub" in (project / "src" / "calc.py").read_text()


def test_a_question_is_not_a_refusal(project, tmp_path):
    write_settings(tmp_path, explore_rounds=0, auto_run_tests=False)
    ask = {"analysis": "Có hai hướng.", "plan": [], "edits": [], "question": "Dùng pygame tự vẽ hay ursina?"}
    llm = FakeLLM([ask, proposal(ADD_SUB)])
    asked, said = [], []
    app = make_app(llm, tmp_path)
    from test_code_agent import cfg
    from hub.cli import run_turn
    run_turn(app, "biến game thành 3D", cfg(), ask=lambda q: asked.append(q) or ("pygame" if len(asked) == 1 else "y"),
             say=said.append, forced="code")
    assert any("pygame tự vẽ hay ursina" in line for line in said)    # asked BEFORE any edit, not a failure
    assert llm.calls == 2 and "pygame" in llm.proposal_prompts[1]
    assert "def sub" in (project / "src" / "calc.py").read_text()


def test_explained_choice_without_question_field_is_asked(project, tmp_path):
    write_settings(tmp_path, explore_rounds=0, auto_run_tests=False)
    explain = {"analysis": "Việc chọn pygame tự dựng hay Ursina là quyết định kiến trúc cần sự lựa chọn của người dùng.",
               "plan": [], "edits": []}
    llm = FakeLLM([explain, explain])
    reply, said = run(make_app(llm, tmp_path), "biến game thành 3D", answers=["dừng"])
    assert llm.calls == 2 and "Không có chỉnh sửa" not in reply      # one nudge, then the explanation becomes a question


# ----------------------------------------------------------------------------- repair feedback
def test_previous_attempt_describes_applied_and_rejected_patches():
    applied = previous_attempt({"proposal": {"analysis": "đổi + thành -"}, "changes": [{"path": "a.py"}],
                                "diff_text": "-return a + b\n+return a - b"})
    assert "ĐÃ ÁP DỤNG" in applied and "+return a - b" in applied and "đổi + thành -" in applied
    rejected = previous_attempt({"proposal": {"analysis": "x", "edits": [modify_edit()]}, "changes": []})
    assert "BỊ TỪ CHỐI" in rejected and "modify src/calc.py" in rejected
    assert previous_attempt({}) == ""


def modify_edit():
    return {"path": "src/calc.py", "action": "modify", "old_str": "return a + b", "new_str": "return 0"}


# ----------------------------------------------------------------------------- stale references
def test_stale_references_find_imports_and_module_calls(tmp_path):
    (tmp_path / "shapes.py").write_text("def area(r):\n    return r\n")
    (tmp_path / "app.py").write_text("from shapes import area\nimport shapes\nprint(shapes.area(2))\n")
    (tmp_path / "other.py").write_text("class C:\n    def area(self):\n        return 1\n\nC().area()\n")
    found = ct.stale_references(tmp_path, [{"path": "shapes.py", "removed_symbols": ["area"]}])
    assert found and not found["ok"]
    assert "app.py:1" in found["output"] and "app.py:3" in found["output"] and "other.py" not in found["output"]
    assert ct.stale_references(tmp_path, [{"path": "shapes.py", "removed_symbols": []}]) is None


def test_removed_symbols_are_recorded(project):
    changes, _, _ = ct.build_changes(project, [{"path": "src/calc.py", "action": "replace",
                                                "content": "def plus(a, b):\n    return a + b\n"}])
    assert changes[0]["removed_symbols"] == ["add"]


# ----------------------------------------------------------------------------- settings migration
def test_old_default_context_is_upgraded_but_user_values_kept(tmp_path):
    path = tmp_path / "code-agent.json"
    path.write_text(json.dumps({"max_context_chars": 24000}))
    assert load_settings(path).max_context_chars == 120_000
    path.write_text(json.dumps({"max_context_chars": 60000}))
    assert load_settings(path).max_context_chars == 60_000
    from hub.agents.code.loop import READ_CAP
    assert sanitize({})[0].max_context_chars == 120_000 and READ_CAP == 40_000


# ----------------------------------------------------------------------------- thinking + pools
def test_thinking_budget_defaults_and_overrides(monkeypatch):
    for key in ("HUB_THINKING", "HUB_THINKING_CODE", "HUB_THINKING_SUPERVISOR"):
        monkeypatch.delenv(key, raising=False)
    assert thinking_budget("code") == 4096 and thinking_budget("code_strong") == 8192
    assert thinking_budget("supervisor") == 0 and thinking_budget("context") == 512
    monkeypatch.setenv("HUB_THINKING_CODE", "-1")
    assert thinking_budget("code") == -1
    monkeypatch.setenv("HUB_THINKING", "false")
    assert thinking_budget("code") is None


def test_strong_pool_puts_non_lite_first(monkeypatch):
    built = []

    def fake_models(pool, thinking_budget=None, max_output_tokens=None, timeout=None):
        built.append((list(pool), thinking_budget))
        return [SimpleNamespace(model=m) for m in pool]
    monkeypatch.setattr("hub.model_router.get_llm_models", fake_models)
    monkeypatch.setattr("hub.model_router.MODEL_POOL", ["g-3-flash-lite", "g-2.5-flash-lite", "g-2.5-flash"])
    monkeypatch.delenv("HUB_MODEL_CODE_STRONG", raising=False)
    monkeypatch.delenv("HUB_THINKING", raising=False)
    get_model_router.cache_clear()
    try:
        router = get_model_router("code_strong")
        assert [m.model for m in router.models] == ["g-2.5-flash", "g-3-flash-lite", "g-2.5-flash-lite"]
        assert built[0][1] == 8192 and set(router.plain) == {"g-2.5-flash", "g-3-flash-lite", "g-2.5-flash-lite"}
        monkeypatch.setenv("HUB_MODEL_CODE_STRONG", "g-2.5-flash")
        get_model_router.cache_clear()
        assert [m.model for m in get_model_router("code_strong").models][-1].endswith("lite")   # lite still a fallback
    finally:
        get_model_router.cache_clear()


class _Model:
    def __init__(self, name, error=None):
        self.model, self.error, self.calls = name, error, 0

    def invoke(self, data, **kwargs):
        self.calls += 1
        if self.error:
            raise self.error
        return AIMessage(f"ok from {self.model}")


@pytest.mark.parametrize("message", [
    "400 INVALID_ARGUMENT. {'error': {'code': 400, 'message': 'Request contains an invalid argument.'}}",
    "400 Thinking budget is not supported for this model",
    "400 thinking_level and thinking_budget cannot both be set",
])
def test_router_retries_without_thinking_on_400(message):
    thinking = _Model("gemini-3-pro", RuntimeError(message))
    plain = _Model("gemini-3-pro")
    router = ModelRouter([thinking], tracker=UsageTracker(), agent="code", plain_models=[plain])
    assert router.invoke("hi").content == "ok from gemini-3-pro"
    assert router.invoke("again").content == "ok from gemini-3-pro"
    assert thinking.calls == 1 and plain.calls == 2          # remembered: no second failing call


def test_router_without_plain_models_still_raises_400():
    model = _Model("gemini-x", RuntimeError("400 INVALID_ARGUMENT"))
    with pytest.raises(RuntimeError):
        ModelRouter([model], tracker=UsageTracker()).invoke("hi")


def test_quota_on_strong_model_falls_back_to_lite():
    flash = _Model("gemini-2.5-flash", RuntimeError("429 RESOURCE_EXHAUSTED quota exceeded"))
    lite = _Model("gemini-2.5-flash-lite")
    router = ModelRouter([flash, lite], tracker=UsageTracker(), agent="code_strong")
    assert router.invoke("hi").content == "ok from gemini-2.5-flash-lite"
