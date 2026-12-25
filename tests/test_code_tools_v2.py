"""Big update of the Code Agent: refs, trace, multi-language repro/smoke, investigation log, small steps…"""
from pathlib import Path

from hub.agents.code import symbols


def write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


# ----------------------------------------------------------------------------- #8 refs
def test_refs_finds_definitions_and_uses_across_languages(tmp_path):
    write(tmp_path, "app/score.py", "def update_score(s, n):\n    return s + n\n")
    write(tmp_path, "app/game.py", "from app.score import update_score\n\n# update_score in a comment\nx = update_score(1, 2)\n")
    write(tmp_path, "web/score.ts", "export function updateScore(s: number) {\n  return s + 1\n}\n")
    write(tmp_path, "web/ui.tsx", "import { updateScore } from './score'\nconst v = updateScore(3)\n")
    text = symbols.find_refs(tmp_path, "update_score")
    assert text.index("app/score.py:1") < text.index("Nơi dùng")              # definition first
    assert "app/game.py:4" in text and "comment" not in text
    ts = symbols.find_refs(tmp_path, "updateScore")
    assert "web/score.ts:1" in ts and "web/ui.tsx:2" in ts
    assert "không thấy" in symbols.find_refs(tmp_path, "nothing_here")


def test_top_symbols_any_languages():
    assert symbols.top_symbols_any("a.ts", "export function f() {}\nexport const g = 1\nclass K {}\n  function inner() {}\n") \
        == ["f", "g", "K"]
    assert symbols.top_symbols_any("a.go", "func Add(a int) int {}\nfunc (s *S) Move() {}\ntype S struct{}\n") \
        == ["Add", "Move", "S"]
    assert symbols.top_symbols_any("a.rs", "pub fn run() {}\nstruct Board {}\nfn main() {}\n") == ["run", "Board"]


def test_stale_reference_in_typescript(tmp_path):
    write(tmp_path, "web/score.ts", "export function addPoints() {}\n")
    write(tmp_path, "web/ui.ts", "import { addPoints } from './score'\naddPoints()\n")
    write(tmp_path, "web/other.ts", "function addPoints() {}\naddPoints()\n")         # own function, no import
    result = symbols.stale_references_any(tmp_path, [{"path": "web/score.ts", "removed_symbols": ["addPoints"]}])
    assert result and "web/ui.ts" in result["output"] and "other.ts" not in result["output"]


def test_refs_tool_in_the_loop(tmp_path):
    from hub.agents.code import loop
    from hub.agents.code.settings import CodeSettings
    write(tmp_path, "m.py", "def f():\n    pass\n\nf()\n")
    text, _ = loop.run_tool(tmp_path, {"tool": "refs", "pattern": "f"}, CodeSettings(), None)
    assert "m.py:1" in text and "m.py:4" in text


# ----------------------------------------------------------------------------- #5 trace + shadow
import shutil  # noqa: E402

import pytest  # noqa: E402

from hub.agents.code import shadow as shadow_mod  # noqa: E402
from hub.agents.code import trace  # noqa: E402
from hub.agents.code.settings import CodeSettings  # noqa: E402

CALC = "def total(items):\n    s = 0\n    for x in items:\n        s = s + x * 2\n    return s\n"
TEST_CALC = "from calc import total\n\ndef test_total():\n    assert total([1, 2, 3]) == 6\n"


@pytest.fixture
def calc(tmp_path, monkeypatch):
    root = tmp_path / "proj"
    write(root, "calc.py", CALC)
    write(root, "tests/test_calc.py", TEST_CALC)
    write(root, "conftest.py", "")
    monkeypatch.setenv("HUB_DATA_DIR", str(tmp_path / "data"))
    return root


def test_trace_python_reads_values_without_touching_files(calc):
    before = (calc / "calc.py").read_text()
    text = trace.tool_trace(calc, "calc.py", 4, "s, x", "", CodeSettings())
    assert (calc / "calc.py").read_text() == before
    assert "Dòng 4 chạy 3 lần" in text and "#1 total(): s=0 · x=1" in text and "#3 total(): s=6 · x=3" in text
    assert "assert 12 == 6" in text or "AssertionError" in text           # the run's own result comes along


def test_trace_python_locals_and_unreached_line(calc):
    text = trace.tool_trace(calc, "calc.py", 5, "", "", CodeSettings())
    assert "s=12" in text and "items=[1, 2, 3]" in text
    write(calc, "calc.py", CALC + "\ndef unused():\n    return 1\n")
    assert "KHÔNG chạy lần nào" in trace.tool_trace(calc, "calc.py", 8, "", "", CodeSettings())


def test_trace_refuses_unsafe_expressions(calc):
    for bad in ("__import__('os').system('x')", "open('f').read()", "x.__class__", "(lambda: 1)()"):
        with pytest.raises(ValueError):
            trace.check_python_expr(bad)
    assert trace.check_python_expr("len(items) + s * 2") == "len(items) + s * 2"
    assert trace.split_exprs("a, b[1, 2], len(c)") == ["a", "b[1, 2]", "len(c)"]
    with pytest.raises(ValueError):
        trace.tool_trace(calc, "calc.py", 4, "s", "pip install requests", CodeSettings())


def test_instrument_other_languages():
    js = trace.instrument("function f(a) {\n  const b = a * 2\n  return b\n}\n", 3, "js", ["b", "a"])
    assert js.split("\n")[2].startswith("  try { console.log(\"HUB_TRACE \" + JSON.stringify({\"b\": (b), \"a\": (a)}))")
    go = trace.instrument('package main\n\nimport (\n\t"os"\n)\n\nfunc main() {\n\tx := 1\n\t_ = x\n}\n', 9, "go", ["x"])
    assert '\t"fmt"' in go and '\tfmt.Printf("HUB_TRACE x=%+v\\n", x)' in go
    assert trace._OTHER_EXPR.match("player.pos[0]") and not trace._OTHER_EXPR.match("process.exit(1)")


def test_shadow_copy_links_heavy_dirs_and_cleans_up(calc):
    (calc / "node_modules" / "pkg").mkdir(parents=True)
    (calc / "node_modules" / "pkg" / "index.js").write_text("module.exports = 1\n")
    with shadow_mod.Shadow(calc) as sh:
        assert (sh.root / "calc.py").read_text() == CALC
        assert (sh.root / "node_modules" / "pkg" / "index.js").is_file()          # linked, not copied
        sh.write("calc.py", "BROKEN")
        copy = sh.root
    assert not copy.exists() and (calc / "calc.py").read_text() == CALC
    assert (calc / "node_modules" / "pkg" / "index.js").is_file()                # deleting the copy kept the target


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js not installed")
def test_trace_javascript_in_a_shadow(calc, monkeypatch):
    from hub.agents.code import commands
    monkeypatch.setattr(commands, "SMOKE_SECONDS", 60)                           # Node can start slowly on a busy CI machine
    write(calc, "score.js", "function add(s, n) {\n  const t = s + n * 10\n  return t\n}\nconsole.log(add(1, 2))\n")
    text = trace.tool_trace(calc, "score.js", 3, "t, n", "node score.js", CodeSettings())
    assert 'Dòng 3 chạy 1 lần' in text and '#1: {"t":21,"n":2}' in text
    assert "HUB_TRACE" not in (calc / "score.js").read_text()


@pytest.mark.parametrize("code, says", [(None, "Chưa kết luận được"), (0, "không chạy với lệnh này")])
def test_trace_that_ran_out_of_time_does_not_blame_the_line(calc, monkeypatch, code, says):
    from hub.agents.code import commands
    write(calc, "score.js", "const t = 1\nconsole.log(t)\n")
    monkeypatch.setattr(commands, "argv_for", lambda *_a: (["node", "score.js"], ""))
    monkeypatch.setattr(commands, "run_process", lambda *_a: (code, "", 8.0))
    text = trace.tool_trace(calc, "score.js", 2, "t", "node score.js", CodeSettings())
    assert says in text and ("Chưa kết luận" in text) is (code is None)


# ----------------------------------------------------------------------------- #4 repro in the project's framework
from hub.agents.code import repro  # noqa: E402

PRICE_JS = "function total(items) {\n  return items.reduce((s, x) => s + x.price, 0) * 1.1\n}\nmodule.exports = { total }\n"
REPRO_JS = ("const test = require('node:test')\nconst assert = require('node:assert')\nconst { total } = require('./price')\n"
            "test('tổng không cộng thuế hai lần', () => {\n  assert.strictEqual(total([{ price: 10 }]), 10)\n})\n")


def test_repro_judge_any_language():
    assert repro.judge_test(1, "not ok 1 - x\n  AssertionError [ERR_ASSERTION]: 11 !== 10") == "reproduced"
    assert repro.judge_test(1, "--- FAIL: TestHubRepro (0.00s)\n    x_test.go:9: got 11 want 10") == "reproduced"
    assert repro.judge_test(1, "# x\n./x_test.go:5:2: undefined: Totl\nFAIL x [build failed]") == "broken"
    assert repro.judge_test(1, "Error: Cannot find module './pric'") == "broken"
    assert repro.judge_test(0, "ok  \tx\t0.1s") == "passed"
    assert repro.judge_test(None, "") == "broken"


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js not installed")
def test_repro_test_runs_in_a_copy_and_reproduces(calc):
    write(calc, "price.js", PRICE_JS)
    write(calc, "package.json", '{"name": "shop", "version": "1.0.0"}')
    tests = repro.framework(calc)
    assert tests and tests[0].startswith("node:test")
    step = repro.Repro(reproducible=True, explanation="nhân 1.1 hai lần?", script=REPRO_JS,
                       path="hub_repro.test.js", command="node --test hub_repro.test.js")
    result = repro.attempt(calc, step, tests=tests, timeout=60)
    assert result.status == "reproduced", result.output
    assert not (calc / "hub_repro.test.js").exists()                    # written in the copy only
    assert "hub_repro.test.js" in repro.feedback(result) and "test hồi quy" in repro.feedback(result)
    write(calc, "price.js", PRICE_JS.replace(" * 1.1", ""))
    code, output = repro.run_test(calc, result.test, 60)
    assert repro.judge_test(code, output) == "passed"


def test_repro_test_path_rules(calc):
    write(calc, "hub_repro.test.js", "// left over")
    bad = [("hub_repro.test.js", "đã tồn tại"), ("x.test.js", "hub_repro"), ("../hub_repro.test.js", "")]
    for path, why in bad:
        rel, reason = repro.check_test(calc, repro.Repro(reproducible=True, script="x", path=path))
        assert not rel and why in reason


# ----------------------------------------------------------------------------- #7 run JS/Go/Rust servers
from hub.agents.code import commands  # noqa: E402

SERVER_JS = ("const http = require('http')\nconst server = http.createServer((q, r) => r.end('ok'))\n"
             "server.listen(0, () => console.log('listening'))\n")


def test_server_entry_detection(calc):
    assert commands.server_entry(calc) is None
    write(calc, "package.json", '{"scripts": {"start": "node src/server.js"}}')
    write(calc, "src/server.js", SERVER_JS)
    rel, cmd = commands.server_entry(calc)
    assert rel == "src/server.js" and cmd.text == "node src/server.js" and cmd.tier == commands.AUTO
    assert commands.auto_smoke(calc, ["src/routes.js"], [])[0].text == "node src/server.js"
    assert commands.auto_smoke(calc, ["README.md"], []) == []
    write(calc, "cli.js", "console.log(process.argv)\n")                   # a CLI is never started automatically
    write(calc, "package.json", '{"main": "cli.js"}')
    (calc / "src/server.js").unlink()
    assert commands.server_entry(calc) is None


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js not installed")
def test_probe_runs_a_node_server_and_catches_a_crash(calc):
    (calc / "calc.py").unlink()
    write(calc, "server.js", SERVER_JS)
    rel, result = commands.probe_entry(calc, 3)
    assert rel == "server.js" and result["ok"] and "không lỗi" in result.get("note", "")
    write(calc, "server.js", SERVER_JS.replace("r.end('ok')", "r.end(ok)") + "undefinedFn()\n")
    rel, result = commands.probe_entry(calc, 3)
    assert not result["ok"] and "undefinedFn" in result["output"]


# ----------------------------------------------------------------------------- #6 browse
from hub.agents.code import webcheck  # noqa: E402


def test_static_server_hides_private_files(calc):
    import urllib.error
    import urllib.request
    write(calc, "index.html", "<h1>Shop</h1>")
    write(calc, ".env", "API_KEY=secret")
    with webcheck.static_server(calc) as port:
        assert b"Shop" in urllib.request.urlopen(f"http://127.0.0.1:{port}/index.html").read()
        with pytest.raises(urllib.error.HTTPError):
            urllib.request.urlopen(f"http://127.0.0.1:{port}/.env")


def test_browse_tool_serves_project_html(calc, monkeypatch):
    import urllib.request

    from hub.agents.browse import page
    seen = {}

    def fake_open(url, clicks=(), **kw):
        seen["url"], seen["clicks"] = url, list(clicks)
        body = urllib.request.urlopen(url).read().decode()
        return page.PageReport(url=url, final_url=url, status=200, title="Shop", text=body,
                               console=["error: Uncaught TypeError: cart is undefined (app.js:3)"])

    monkeypatch.setattr(page, "open_page", fake_open)
    write(calc, "index.html", "<h1>Shop</h1>")
    text = webcheck.tool_browse(calc, "index.html", "Giỏ hàng; Thanh toán", CodeSettings())
    assert seen["url"].startswith("http://127.0.0.1:") and seen["clicks"] == ["Giỏ hàng", "Thanh toán"]
    assert "cart is undefined" in text and "Shop" in text
    with pytest.raises(ValueError):
        webcheck.tool_browse(calc, "https://example.com", "", CodeSettings())


# ----------------------------------------------------------------------------- #1 drafts, #2 budget, #3 journal, #9, #10, #11
from hub.agents.code import graph as code_graph  # noqa: E402
from hub.agents.code import hints  # noqa: E402
from test_code_agent import (ADD_ONLY, ADD_SUB, BREAK_ADD, FakeLLM, cfg, make_app, modify,  # noqa: E402
                             proposal, write_settings)

from hub.cli import run_turn  # noqa: E402

@pytest.fixture
def project(tmp_path, monkeypatch):
    """The same small pytest project as test_code_agent.project."""
    root = tmp_path / "proj"
    write(root, "pyproject.toml", '[project]\nname = "x"\n')
    write(root, "src/calc.py", ADD_ONLY)
    write(root, "tests/test_calc.py", "from src.calc import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n")
    monkeypatch.chdir(root)
    monkeypatch.setenv("HUB_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("HUB_WORKSPACE_ROOTS", raising=False)
    return root


BROKEN_SUB = modify(ADD_ONLY, "def add(a, b):\n    return a - b\n\n\ndef sub(a, b):\n    return a - b\n")


def run_pages(app, text, answers=()):
    """Like test_code_agent.run: `pages` are the questions the user was shown."""
    pages, it = [], iter(answers)
    return run_turn(app, text, cfg(), ask=lambda _: next(it), say=pages.append, forced="code"), pages


def test_broken_draft_is_repaired_before_you_are_asked(project, tmp_path):
    llm = FakeLLM([proposal(BROKEN_SUB), proposal(ADD_SUB)])
    reply, pages = run_pages(make_app(llm, tmp_path), "thêm hàm sub vào src/calc.py", ["y"])
    assert llm.calls == 2 and len(pages) == 1                    # one approval, for the draft that passed
    assert "BẢN NHÁP trước của bạn CHƯA được áp dụng" in llm.proposal_prompts[1]
    assert "<draft_diff>" in llm.proposal_prompts[1] and "assert" in llm.proposal_prompts[1]
    assert "Đã chạy thử bản nháp" in pages[0] and "pytest" in pages[0]
    text = (project / "src" / "calc.py").read_text()
    assert "return a + b" in text and "def sub" in text and "hoàn tất" in reply
    assert "Nhật ký điều tra" not in reply                      # it ended well: how it got there is not shown


def test_your_files_are_untouched_while_the_draft_is_checked(project, tmp_path, monkeypatch):
    calls = []
    real = code_graph.run_checks

    def spy(root, *args, **kwargs):
        calls.append((Path(root), (project / "src" / "calc.py").read_text()))
        return real(root, *args, **kwargs)

    monkeypatch.setattr(code_graph, "run_checks", spy)
    reply, pages = run_pages(make_app(FakeLLM([proposal(ADD_SUB)]), tmp_path), "thêm hàm sub vào src/calc.py", ["y"])
    assert len(calls) == 1 and calls[0][0] != project and calls[0][1] == ADD_ONLY   # ran once, in the copy
    assert "def sub" in (project / "src" / "calc.py").read_text() and "hoàn tất" in reply


def test_error_counts_and_adaptive_budget():
    assert code_graph.error_count([{"ok": False, "output": "== 3 failed, 2 passed in 0.1s =="}]) == 3
    assert code_graph.error_count([{"ok": False, "output": "a.ts(1,2): error TS2304\nb.ts(3,4): error TS2551"}]) == 2
    assert code_graph.error_count([{"ok": False, "output": "boom"}, {"ok": True, "output": "1 failed"}]) == 1
    base = {"settings": {}, "kind": ""}
    assert not code_graph.progressing({**base, "failure_counts": [2, 2]})
    assert code_graph.progressing({**base, "failure_counts": [5, 3]})
    assert not code_graph.progressing({**base, "failure_counts": [3, 0]})
    plain = code_graph._settings(base)
    more = code_graph._settings({**base, "failure_counts": [5, 3]})
    assert more.max_repair_attempts == plain.max_repair_attempts + 2 and more.max_llm_calls == plain.max_llm_calls + 4
    off = code_graph._settings({"settings": {"adaptive_budget": False}, "kind": "", "failure_counts": [5, 3]})
    assert off.max_repair_attempts == plain.max_repair_attempts


def test_getting_past_one_error_is_progress():
    past = lambda *trail: code_graph.progressing({"failure_trail": [list(t) for t in trail]})  # noqa: E731
    assert past(("KeyError", 1), ("TypeError", 1)) and past(("a", 3), ("b", 1))
    assert not past(("a", 1)) and not past(("a", 1), ("a", 1))
    assert not past(("a", 1), ("b", 1), ("a", 1))                    # back at an old error: going in circles
    assert not past(("a", 1), ("b", 4))                              # it got worse


def test_a_wrong_result_in_other_words_is_the_same_failure():
    from hub.agents.code.autofix import failure_key
    pytest_says = "E       assert {!r} == 'c'\nFAILED tests/test_a.py::test_x - AssertionError"
    assert failure_key(pytest_says.format("a")) == failure_key(pytest_says.format("b"))
    assert failure_key(pytest_says.format("a")) != failure_key(pytest_says.format("a").replace("test_x", "test_y"))
    crash = "Traceback (most recent call last):\n  File \"app.py\", line 6, in <module>\n{}"
    assert failure_key(crash.format("KeyError: 'row'")) != failure_key(crash.format("TypeError: unsupported operand type(s)"))


CHAIN = """rows = [1, "2", 3]
first = {"a": 1}["b"]
second = sum(rows)
third = undefined_later
fourth = [][0]
print("ok")
"""


def test_a_chain_of_bugs_is_repaired_to_its_end(project, tmp_path):
    """Each run shows one bug; after the usual 2 repairs there is still one left."""
    write_settings(tmp_path, verify_draft=False, escalate_model=False)
    (project / "app.py").write_text("print('ok')\n", encoding="utf-8")
    edit = lambda old, new: {"path": "app.py", "action": "modify", "old_str": old, "new_str": new}  # noqa: E731
    start = {**proposal({"path": "app.py", "action": "replace", "content": CHAIN.replace("third = undefined_later\n", "")}), "commands": ["python app.py"]}
    llm = FakeLLM([start, proposal(edit('{"a": 1}["b"]', "1")), proposal(edit('"2"', "2")), proposal(edit("[][0]", "4"))])
    reply, _ = run_pages(make_app(llm, tmp_path), "viết lại app.py rồi chạy python app.py", ["y"] * 4)
    assert llm.calls == 4 and "hoàn tất" in reply, reply


def test_stuck_repairs_switch_to_another_model(project, tmp_path):
    write_settings(tmp_path, verify_draft=False, model_strategy="cheap", max_repair_attempts=1)
    llm = FakeLLM([proposal(BREAK_ADD), proposal(modify("return a - b", "return a - b + 0")),
                   proposal(modify("return a - b + 0", "return a + b"))])
    reply, _ = run_pages(make_app(llm, tmp_path), "đổi add trong src/calc.py", ["y"])
    assert llm.proposal_keys == ["code", "code", "code_strong"]      # same error twice: the strong model takes over
    assert "hoàn tất" in reply and "return a + b" in (project / "src" / "calc.py").read_text()
    assert "Gemini:" not in reply


def test_second_opinion_on_a_large_draft(project, tmp_path):
    write_settings(tmp_path, second_opinion=True)
    big = "\n".join(f"X{i} = {i}" for i in range(70)) + "\n"
    first = {"path": "src/table.py", "action": "create", "content": big.replace("X2 = 2", "X2 = 3")}
    fixed = {"path": "src/table.py", "action": "create", "content": big}
    llm = FakeLLM([proposal(first), {"verdict": "bugs", "bugs": ["src/table.py:3 — X2 phải là 2 — sửa thành 2"]},
                   proposal(fixed)])
    reply, pages = run_pages(make_app(llm, tmp_path), "tạo bảng hằng số src/table.py X0..X69", ["y"])
    assert llm.calls == 3 and len(pages) == 1
    assert llm.proposal_keys[1] in {"code_strong", "code_alt"} and llm.proposal_keys[1] != llm.proposal_keys[0]
    assert "đã chỉ ra ở bản nháp trước" in pages[0] and "X2 phải là 2" in pages[0]
    assert "X2 phải là 2" in llm.proposal_prompts[2] and "X2 = 2" in (project / "src" / "table.py").read_text()


def test_hint_reaches_the_running_agent(project, tmp_path, monkeypatch):
    original = hints.start_run

    def start_with_hint():
        original()
        assert "Đã gửi" in hints.add_hint("lỗi nằm ở hàm add")

    monkeypatch.setattr(hints, "start_run", start_with_hint)
    llm = FakeLLM([proposal(ADD_SUB)])
    run_pages(make_app(llm, tmp_path), "thêm hàm sub vào src/calc.py", ["y"])
    assert "GỢI Ý NGƯỜI DÙNG" in llm.proposal_prompts[0] and "lỗi nằm ở hàm add" in llm.proposal_prompts[0]
    assert "Không có Code Agent nào đang chạy" in hints.add_hint("muộn rồi")          # the run has ended


def test_model_journal_is_kept_for_the_repair(project, tmp_path):
    write_settings(tmp_path, verify_draft=False)
    first = {**proposal(BREAK_ADD), "journal": ["add trả về sai dấu: nghi phép trừ ở dòng 2"]}
    llm = FakeLLM([first, proposal(modify("return a - b", "return a + b"))])
    reply, _ = run_pages(make_app(llm, tmp_path), "đổi add trong src/calc.py", ["y"])
    assert "NHẬT KÝ ĐIỀU TRA" in llm.proposal_prompts[1] and "nghi phép trừ ở dòng 2" in llm.proposal_prompts[1]
    assert "lần sửa 0" in llm.proposal_prompts[1] and "LỖI" in llm.proposal_prompts[1]


def test_code_alt_pool_starts_with_a_different_model(monkeypatch):
    from hub import model_router
    monkeypatch.delenv("HUB_MODEL_CODE_STRONG", raising=False)
    monkeypatch.delenv("HUB_MODEL_CODE_ALT", raising=False)
    monkeypatch.setattr(model_router, "MODEL_POOL", ["a-lite", "b-lite", "c-flash", "d-pro"])
    assert model_router.pool_for("code_strong")[0] == "c-flash"
    alt = model_router.pool_for("code_alt")
    assert alt[0] == "d-pro" and alt[-1] == "c-flash" and sorted(alt) == sorted(model_router.MODEL_POOL)


def test_telegram_hint_skips_the_queue():
    pytest.importorskip("telegram.ext")
    import asyncio
    from types import SimpleNamespace

    from hub.interfaces.telegram.bot import hint_first_processor, is_hint_update
    msg = lambda text: SimpleNamespace(effective_message=SimpleNamespace(text=text))  # noqa: E731
    assert is_hint_update(msg("/hint lỗi ở update")) and not is_hint_update(msg("/code sửa"))

    async def scenario():
        processor, order, release = hint_first_processor(), [], asyncio.Event()

        async def long_run():
            await release.wait()
            order.append("code")

        async def hint():
            order.append("hint")
            release.set()

        first = asyncio.create_task(processor.do_process_update(msg("/code sửa"), long_run()))
        await asyncio.sleep(0)
        await asyncio.wait_for(processor.do_process_update(msg("/hint x"), hint()), 2)
        await asyncio.wait_for(first, 2)
        return order

    assert asyncio.run(scenario()) == ["hint", "code"]
