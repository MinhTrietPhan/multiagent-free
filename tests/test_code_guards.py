"""Guards from a real failure: a lite model's answer was cut off at 65k tokens, `replace` wrote main.py without its
last 70 lines (no game loop end, no __main__ call), compileall passed, and a 1.3s exit of the game counted as OK."""
import sys
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage

import hub.agents.code.commands as cmds
import hub.agents.code.tools as ct
from hub.model_router import ModelRouter, OutputTruncated, UsageTracker, max_output_tokens
from test_code_agent import FakeLLM, make_app, project, proposal, run, write_settings  # noqa: F401

GAME = "import pygame\n\n\n" + "".join(f"def f{i}():\n    return {i}\n\n\n" for i in range(110)) + \
       "def game_loop():\n    while True:\n        pass\n\n\nif __name__ == \"__main__\":\n    game_loop()\n"


# ----------------------------------------------------------------------------- cut-off answers
class StructModel:
    """Fake chat model: with_structured_output(include_raw=True) like langchain-google-genai."""

    def __init__(self, name, finish="STOP", parsed=None):
        self.model, self.finish, self.parsed, self.calls = name, finish, parsed, 0

    def with_structured_output(self, schema, include_raw=False):
        outer = self

        class _R:
            def invoke(self, data, **kw):
                outer.calls += 1
                raw = AIMessage("{}", response_metadata={"finish_reason": outer.finish},
                                usage_metadata={"input_tokens": 10, "output_tokens": 65521, "total_tokens": 65531})
                return {"raw": raw, "parsed": outer.parsed, "parsing_error": None}
        return _R()


def test_router_raises_on_max_tokens_and_does_not_try_other_models():
    cut, other = StructModel("gemini-3.1-flash-lite", "MAX_TOKENS", parsed=SimpleNamespace()), StructModel("b")
    router = ModelRouter([cut, other], tracker=UsageTracker(), agent="code_strong")
    with pytest.raises(OutputTruncated, match="65521"):
        router.with_structured_output(dict).invoke("x")
    assert cut.calls == 1 and other.calls == 0


def test_output_cap_defaults(monkeypatch):
    for key in ("HUB_MAX_OUTPUT_CODE", "HUB_MAX_OUTPUT_CODE_STRONG"):
        monkeypatch.delenv(key, raising=False)
    assert max_output_tokens("code") == 32768 and max_output_tokens("code_strong") == 32768
    assert max_output_tokens("chat") is None
    monkeypatch.setenv("HUB_MAX_OUTPUT_CODE", "0")
    assert max_output_tokens("code") is None and max_output_tokens("code_strong") is None


def test_cut_off_answer_is_retried_once_with_small_edits(project, tmp_path):
    write_settings(tmp_path, explore_rounds=0, auto_run_tests=False)
    good = proposal({"path": "src/calc.py", "action": "modify", "old_str": "return a + b", "new_str": "return b + a"})
    llm = FakeLLM([good])
    real = llm.with_structured_output
    state = {"n": 0}

    def flaky(schema):
        inner = real(schema)

        class _R:
            def invoke(self, prompt):
                if schema.__name__ == "AgentStep" and state["n"] == 0:
                    state["n"] += 1
                    llm.proposal_prompts.append(prompt)
                    raise OutputTruncated("gemini-3.1-flash-lite", 65521)
                return inner.invoke(prompt)
        return _R()
    llm.with_structured_output = flaky
    run(make_app(llm, tmp_path), "sửa calc", answers=["y"])
    assert "BỊ CẮT" in llm.proposal_prompts[-1] and "return b + a" in (project / "src" / "calc.py").read_text()


def test_cut_off_twice_applies_nothing(project, tmp_path):
    write_settings(tmp_path, explore_rounds=0, auto_run_tests=False)
    llm = FakeLLM([proposal()])

    def always_cut(schema):
        class _R:
            def invoke(self, prompt):
                raise OutputTruncated("lite", 65521)
        return _R()
    llm.with_structured_output = always_cut
    reply, _ = run(make_app(llm, tmp_path), "sửa calc")
    assert "bị cắt cụt 2 lần" in reply and "return a + b" in (project / "src" / "calc.py").read_text()


# ----------------------------------------------------------------------------- patch guards
def test_lite_may_not_rewrite_long_files(tmp_path):
    (tmp_path / "main.py").write_text(GAME)
    edit = {"path": "main.py", "action": "replace", "content": GAME.replace("return 1\n", "return 11\n")}
    _, errors, _ = ct.build_changes(tmp_path, [edit], lite=True)
    assert errors and "model lite không được viết lại" in errors[0]
    changes, errors, _ = ct.build_changes(tmp_path, [edit], lite=False)
    assert not errors and changes


def test_repeated_output_is_rejected(tmp_path):
    (tmp_path / "a.py").write_text("x = 1\n")
    looped = "x = 1\n" + "print('again')\n" * 40
    _, errors, _ = ct.build_changes(tmp_path, [{"path": "a.py", "action": "replace", "content": looped}])
    assert errors and "lặp" in errors[0]
    assert ct.repetitive("ab" * 5000) and not ct.repetitive(GAME)


def test_lost_main_guard_or_function_needs_the_plan(tmp_path):
    (tmp_path / "main.py").write_text(GAME)
    cut = GAME.split("def game_loop")[0] + "def game_loop():\n    while True:\n        pass\n"     # tail cut off
    edit = {"path": "main.py", "action": "replace", "content": cut}
    _, errors, _ = ct.build_changes(tmp_path, [edit], plan_text="sửa lỗi thức ăn")
    assert errors and "__main__" in errors[0] and "MẤT" in errors[0]
    _, errors, _ = ct.build_changes(tmp_path, [edit], plan_text="bỏ khối __main__ vì file thành module")
    assert not errors
    gone = GAME.replace("def f5():\n    return 5\n\n\n", "")
    _, errors, _ = ct.build_changes(tmp_path, [{"path": "main.py", "action": "replace", "content": gone}],
                                    plan_text="dọn code")
    assert errors and "`f5`" in errors[0]
    _, errors, _ = ct.build_changes(tmp_path, [{"path": "main.py", "action": "replace", "content": gone}],
                                    plan_text="xoá hàm f5 không dùng")
    assert not errors
    assert not ct.build_changes(tmp_path, [{"path": "main.py", "action": "replace", "content": gone}])[1]  # no plan


# ----------------------------------------------------------------------------- running the program
def _cmd(rel):
    return cmds.Command(f"python {rel}", cmds.AUTO, "smoke", "", 5, parts=[rel])


def test_gui_or_server_that_exits_at_once_is_a_failure(tmp_path):
    (tmp_path / "server.py").write_text("import http.server\nprint('started')\n")
    (tmp_path / "script.py").write_text("print('done')\n")
    result = cmds.run_command(_cmd("server.py"), tmp_path, 30, sys.executable)
    assert not result["ok"] and "THOÁT NGAY" in result["output"]
    assert cmds.run_command(_cmd("script.py"), tmp_path, 30, sys.executable)["ok"]      # plain scripts may exit


def test_kind_follows_local_imports_and_auto_smoke_only_for_headless(tmp_path):
    (tmp_path / "game.py").write_text("import pygame\n")
    (tmp_path / "main.py").write_text("import game\n\nif __name__ == '__main__':\n    game.run()\n")
    (tmp_path / "tool.py").write_text("import tkinter\n\nif __name__ == '__main__':\n    pass\n")
    (tmp_path / "cli.py").write_text("import json\n\nif __name__ == '__main__':\n    pass\n")
    assert cmds.program_kind(tmp_path, "main.py") == ("gui", "pygame")
    assert [c.parts for c in cmds.auto_smoke(tmp_path, ["main.py"], [])] == [["main.py"]]
    assert cmds.auto_smoke(tmp_path, ["tool.py"], []) == []        # tkinter would open a real window
    assert cmds.auto_smoke(tmp_path, ["cli.py"], []) == []         # plain scripts are not started automatically
    assert cmds.auto_smoke(tmp_path, ["main.py"], [_cmd("main.py")]) == []
    assert cmds._env("smoke")["SDL_VIDEODRIVER"] == "dummy" and cmds._env("smoke")["QT_QPA_PLATFORM"] == "offscreen"


SERVER = ("import os\nfrom http.server import BaseHTTPRequestHandler, HTTPServer\n\n\n"
          "def main():\n    HTTPServer(('127.0.0.1', int(os.environ.get('PORT', '0'))), BaseHTTPRequestHandler)"
          ".serve_forever()\n\n\nif __name__ == '__main__':\n    main\n")


def test_does_not_run_report_runs_the_program_first(project, tmp_path, monkeypatch):
    monkeypatch.setattr(cmds, "SMOKE_SECONDS", 2)
    write_settings(tmp_path, explore_rounds=0, python_path=sys.executable)
    (project / "server.py").write_text(SERVER)
    fix = proposal({"path": "server.py", "action": "modify", "old_str": "    main\n", "new_str": "    main()\n"})
    llm = FakeLLM([fix])
    reply, said = run(make_app(llm, tmp_path), "chạy server.py xong mở lên không chạy luôn", answers=["y"])
    first = llm.proposal_prompts[0]
    assert "<run_result>" in first and "THOÁT NGAY" in first and "if __name__" in first     # whole file read
    assert "main()" in (project / "server.py").read_text()
    assert "python server.py" in reply                       # the fixed server was started again after the patch


def test_does_not_run_counts_as_debug():
    for text in ("sửa xong mở lên không chạy luôn mà", "game tự tắt", "app crash khi mở"):
        assert ct.classify_request(text) == "debug", text
