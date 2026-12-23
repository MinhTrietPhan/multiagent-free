"""Code Agent: commands and checks for JS/TS, Go, Rust, .NET; asking for unfamiliar commands one by one;
web research from the tool loop."""
import json
import subprocess
from pathlib import Path

import pytest

import hub.agents.code.checks as ck
import hub.agents.code.tools as ct
from hub.agents.code import commands as cc
from hub.agents.code import loop as cl
from hub.agents.code.commands import ASK, AUTO, DENY, classify_command, parse_command_answer
from hub.agents.code.graph import build_code_graph
from hub.agents.base import AgentSpec
from hub import build_hub
from test_code_agent import ADD_SUB, FakeLLM, cfg, project, proposal, write_settings  # noqa: F401
from hub.cli import run_turn


def node_project(root: Path, scripts: dict | None = None, ts: bool = True) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "package.json").write_text(json.dumps({"name": "x", "scripts": scripts or {}}))
    (root / "node_modules" / ".bin").mkdir(parents=True)
    if ts:
        (root / "tsconfig.json").write_text("{}")
        (root / "node_modules" / "typescript" / "bin").mkdir(parents=True)
        (root / ck.TSC).write_text("// tsc")
        (root / "node_modules" / ".bin" / "tsc").write_text("#!/bin/sh")
    return root


# ----------------------------------------------------------------------------- command tiers
@pytest.mark.parametrize("text, tier, kind", [
    ("npm test", AUTO, "check"), ("npm run build", AUTO, "check"), ("npm run lint", AUTO, "check"),
    ("npm run dev", ASK, "npm"), ("npm run missing", ASK, "npm"), ("yarn build", AUTO, "check"),
    ("npm install", ASK, "npm"), ("pnpm add zod", ASK, "npm"),
    ("npx tsc --noEmit", AUTO, "check"), ("tsc --noEmit", AUTO, "check"), ("npx create-vite app", ASK, "other"),
    ("node --check src/a.js", AUTO, "check"), ("node -e 1", DENY, ""),
    ("go test ./...", AUTO, "check"), ("go vet ./...", AUTO, "check"), ("go run .", AUTO, "smoke"),
    ("go get github.com/gin-gonic/gin", ASK, "install"), ("go mod tidy", ASK, "install"),
    ("cargo check", AUTO, "check"), ("cargo test", AUTO, "check"), ("cargo run", AUTO, "smoke"),
    ("cargo add serde", ASK, "install"), ("dotnet build", AUTO, "check"), ("dotnet run", AUTO, "smoke"),
    ("mvn package", ASK, "other"), ("make build", ASK, "other"), ("ruby tools/gen.rb", ASK, "other"),
    ("rm -rf build", DENY, ""), ("curl https://x.y", DENY, ""), ("bash -c ls", DENY, ""), ("git push", DENY, ""),
    ("del /q x", DENY, ""), ("go build -o=C:/x/app", DENY, ""), ("make --prefix=/usr", DENY, ""),
    ("ruby ../evil.rb", DENY, ""), ("docker compose up", ASK, "other"), ("cmd /c dir", DENY, ""),
])
def test_command_tiers_for_other_languages(text, tier, kind, tmp_path):
    node_project(tmp_path, {"test": "vitest run", "build": "tsc -b", "lint": "eslint .", "dev": "vite"})
    command = classify_command(text, tmp_path)
    assert command.tier == tier, command.reason
    if kind:
        assert command.kind == kind


def test_npm_placeholder_test_and_watchers_are_not_run_automatically(tmp_path):
    node_project(tmp_path, {"test": 'echo "Error: no test specified" && exit 1', "lint": "eslint . --watch"})
    assert classify_command("npm test", tmp_path).tier == DENY
    assert classify_command("npm run lint", tmp_path).tier == ASK
    assert classify_command("npx vitest --watch", tmp_path).tier in {ASK, DENY}


def test_npx_without_a_local_tool_asks_because_it_would_download(tmp_path):
    node_project(tmp_path, ts=False)
    command = classify_command("npx tsc --noEmit", tmp_path)
    assert command.tier == ASK and "tải" in command.reason


def test_programs_resolve_to_the_project_tool_first_and_never_outside(tmp_path):
    node_project(tmp_path)
    command = classify_command("npx tsc --noEmit", tmp_path)
    argv, why = cc.argv_for(command, tmp_path)
    assert argv and Path(argv[0]) == tmp_path / "node_modules" / ".bin" / "tsc" and argv[1:] == ["--noEmit"]
    assert cc.resolve_program("../other/tool", tmp_path)[0] is None
    assert cc.resolve_program("surely-not-installed-xyz", tmp_path) == (None, "máy chưa cài `surely-not-installed-xyz`")


@pytest.mark.parametrize("answer, allowed", [("y", {1, 2, 3}), ("n", set()), ("1 3", {1, 3}), ("2,3", {2, 3}),
                                             ("9", set()), ("chạy 1", set()), ("", set())])
def test_command_answer_allows_commands_one_by_one(answer, allowed):
    assert parse_command_answer(answer, 3) == allowed


def test_command_question_numbers_each_command(tmp_path):
    items = [classify_command(t, tmp_path) for t in ("go mod tidy", "ruby gen.rb", "go test ./...")]
    text = cc.render_command_question(items, str(tmp_path))
    assert text.startswith("⚙️ Agent muốn chạy lệnh")
    assert "1. tải/cài thư viện" in text and "2. lệnh lạ" in text and "số (vd `1 3`)" in text
    assert "Sau đó tự chạy: `go test ./...`" in text


def test_user_allows_only_some_commands(project, tmp_path):
    step = proposal(ADD_SUB)
    step["commands"] = ["git init", "ruby tools/gen.rb"]
    llm = FakeLLM([step])

    spec = AgentSpec("code", "t", build_code_graph(llm_factory=lambda key: llm, backup_root=tmp_path / "bk"))
    app = build_hub([spec], llm_factory=lambda: None)
    said, answers = [], iter(["y", "1"])
    reply = run_turn(app, "thêm hàm sub vào src/calc.py", cfg(), ask=lambda q: (said.append(q), next(answers))[1],
                     say=said.append, forced="code")
    question = next(q for q in said if str(q).startswith("⚙️ Agent muốn chạy lệnh"))
    assert "1. khởi tạo git repo" in question and "2. lệnh lạ" in question
    assert (project / ".git").is_dir()                         # allowed
    assert "ruby tools/gen.rb" in reply and "bạn chọn bỏ qua" in reply


# ----------------------------------------------------------------------------- automatic checks
@pytest.fixture
def fake_tools(monkeypatch):
    paths = {name: f"/usr/bin/{name}" for name in ("node", "npm", "go", "cargo", "dotnet")}
    monkeypatch.setattr(ck, "which", lambda name: paths.get(name))
    return paths


def test_typescript_project_gets_tsc_eslint_and_npm_test(tmp_path, fake_tools):
    root = node_project(tmp_path, {"test": "vitest run"})
    (root / "eslint.config.js").write_text("export default []")
    (root / "node_modules" / "eslint" / "bin").mkdir(parents=True)
    (root / ck.ESLINT).write_text("")
    checks = ct.plan_checks(root, ["src/app.ts", "README.md"])
    assert ["/usr/bin/node", *ck.TSC_ARGS] in checks
    assert ["/usr/bin/node", ck.ESLINT, "src/app.ts"] in checks and ["/usr/bin/npm", "test"] in checks
    assert all(ck.is_allowed_check(c) for c in checks)
    assert [ct.display_command(c) for c in checks] == ["tsc --noEmit", "eslint src/app.ts", "npm test"]


def test_plain_javascript_gets_a_syntax_check_but_not_esm_it_would_misread(tmp_path, fake_tools):
    root = node_project(tmp_path, ts=False)
    (root / "a.js").write_text("const x = 1\n")
    (root / "b.js").write_text("import x from './a.js'\n")
    assert ck.language_checks(root, ["a.js", "b.js", "c.mjs"]) == [["/usr/bin/node", "--check", "a.js"],
                                                                     ["/usr/bin/node", "--check", "c.mjs"]]


def test_go_rust_and_dotnet_checks(tmp_path, fake_tools):
    (tmp_path / "go.mod").write_text("module x\n")
    (tmp_path / "main_test.go").write_text("package main\n")
    (tmp_path / "Cargo.toml").write_text("[package]\n")
    (tmp_path / "app.csproj").write_text("<Project/>")
    checks = ck.language_checks(tmp_path, ["main.go", "src/lib.rs", "Program.cs"])
    assert checks == [["/usr/bin/go", "vet", "./..."], ["/usr/bin/go", "test", "./..."],
                      ["/usr/bin/cargo", "check", "--quiet", "--all-targets"],
                      ["/usr/bin/dotnet", "build", "--nologo", "-v", "q"]]
    assert ck.language_checks(tmp_path, ["README.md"]) == []


def test_tools_that_are_not_installed_are_not_run(tmp_path, monkeypatch):
    monkeypatch.setattr(ck, "which", lambda name: None)
    (tmp_path / "go.mod").write_text("module x\n")
    assert ck.language_checks(tmp_path, ["main.go"]) == []


@pytest.mark.parametrize("argv", [["node", "-e", "x"], ["go", "run", "."], ["npm", "run", "deploy"],
                                  ["node", ck.ESLINT, "../x.js"], ["cargo", "publish"], ["bash", "x"], []])
def test_check_allowlist_rejects_anything_else(argv):
    assert not ck.is_allowed_check(argv)


TSC_OUT = "src/old.ts(3,5): error TS2322: Type 'string' is not assignable to type 'number'."


def test_old_errors_in_untouched_files_do_not_start_a_repair(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "old.ts").write_text("let x: number = 'a'\n")
    (tmp_path / "src" / "new.ts").write_text("export const y = 1\n")
    assert ck.unrelated_failure("tsc --noEmit", TSC_OUT, tmp_path, ["src/new.ts"]) == ["src/old.ts"]
    assert ck.unrelated_failure("tsc --noEmit", TSC_OUT, tmp_path, ["src/old.ts"]) is None      # our file
    assert ck.unrelated_failure("eslint src/new.ts", TSC_OUT, tmp_path, ["src/new.ts"]) is None  # per-file check
    (tmp_path / "src" / "old.ts").write_text("import { y } from './new'\nlet x: number = y\n")
    assert ck.unrelated_failure("tsc --noEmit", TSC_OUT, tmp_path, ["src/new.ts"]) is None      # uses the patch


def test_run_checks_reports_old_errors_as_a_note(tmp_path, monkeypatch):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "old.ts").write_text("let x: number = 'a'\n")
    monkeypatch.setattr(ct.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a[0], 2, TSC_OUT, ""))
    result = ct.run_checks(tmp_path, [["/usr/bin/node", *ck.TSC_ARGS]], 30, ct.ToolBudget(10), changed=["src/new.ts"])
    assert result[0]["ok"] and "lỗi có sẵn ở file khác" in result[0]["note"] and result[0]["cmd"] == "tsc --noEmit"
    result = ct.run_checks(tmp_path, [["/usr/bin/node", *ck.TSC_ARGS]], 30, ct.ToolBudget(10), changed=["src/old.ts"])
    assert not result[0]["ok"]


def test_run_tests_tool_uses_the_project_test_runner(tmp_path, monkeypatch, fake_tools):
    (tmp_path / "go.mod").write_text("module x\n")
    seen = []
    monkeypatch.setattr(ct.subprocess, "run",
                        lambda argv, **k: seen.append(argv) or subprocess.CompletedProcess(argv, 0, "ok  x 0.1s", ""))
    settings = cl_settings()
    text = cl.tool_run_tests(tmp_path, "", settings, ct.ToolBudget(10))
    assert seen == [["/usr/bin/go", "test", "./..."]] and text.startswith("[OK] go test ./...")


def cl_settings(**values):
    from hub.agents.code.settings import CodeSettings
    return CodeSettings(**values)


# ----------------------------------------------------------------------------- web research tool
def tools(*calls):
    return {"analysis": "cần tra", "edits": [], "tool_calls": list(calls)}


def make_app(llm, tmp_path, researcher):
    spec = AgentSpec("code", "t", build_code_graph(llm_factory=lambda key: llm, backup_root=tmp_path / "bk",
                                                   researcher=researcher))
    return build_hub([spec], llm_factory=lambda: None)


def run(app, text, answers=()):
    it = iter(answers)
    return run_turn(app, text, cfg(), ask=lambda _: next(it), say=lambda _: None, forced="code")


def test_research_tool_feeds_web_answer_back_and_counts_its_requests(project, tmp_path):
    asked = []

    def researcher(query):
        asked.append(query)
        return "### Trả lời\nPydantic v2 dùng model_dump() thay cho dict() [1]", 2

    llm = FakeLLM([tools({"tool": "research", "pattern": "pydantic v2 replacement for .dict()"}), proposal(ADD_SUB)])
    reply = run(make_app(llm, tmp_path, researcher), "thêm hàm sub vào src/calc.py", ["n"])
    assert asked == ["pydantic v2 replacement for .dict()"]
    assert "model_dump()" in llm.proposal_prompts[1] and 'call="research `pydantic v2' in llm.proposal_prompts[1]
    assert "Đã tự xem" in reply or llm.calls == 2


def test_research_is_refused_when_off_or_when_the_question_carries_secrets(project, tmp_path):
    called = []
    write_settings(tmp_path, web_research=False)
    llm = FakeLLM([tools({"tool": "research", "pattern": "fastapi lifespan"}), proposal(ADD_SUB)])
    run(make_app(llm, tmp_path, lambda q: called.append(q) or ("x", 1)), "thêm hàm sub vào src/calc.py", ["n"])
    assert not called and "web_research=false" in llm.proposal_prompts[1]
    with pytest.raises(ValueError):
        cl.check_research_query("why does AIzaSyD-abcdefghijklmnopqrstuvwxyz012345 fail")
    with pytest.raises(ValueError):
        cl.check_research_query("email me at someone@company.com about the error")
    with pytest.raises(ValueError):
        cl.check_research_query("x" * 300)
    assert cl.check_research_query("vite 5 ERR_REQUIRE_ESM fix") == "vite 5 ERR_REQUIRE_ESM fix"


def test_research_needs_room_in_the_request_budget(project, tmp_path):
    called = []
    write_settings(tmp_path, max_llm_calls=3)
    llm = FakeLLM([tools({"tool": "research", "pattern": "rust lifetimes"}), proposal(ADD_SUB)])
    run(make_app(llm, tmp_path, lambda q: called.append(q) or ("x", 2)), "thêm hàm sub vào src/calc.py", ["n"])
    assert not called and "max_llm_calls" in llm.proposal_prompts[1]


def test_lite_research_plans_without_the_llm_and_reads_once():
    from hub.agents.research.controller.pipeline import ResearchPipeline, lite_plan

    plan = lite_plan("vite 5 ERR_REQUIRE_ESM fix")
    assert plan.intent == "answer" and plan.origin == "python" and plan.queries[0] == "vite 5 ERR_REQUIRE_ESM fix"

    class NoPlanner:
        language = "vi"

        def plan(self, *a, **k):
            raise AssertionError("lite research must not call the planner")

    class Searcher:
        def search(self, query, intent=None, recency_days=None):
            return []

    from hub.agents.research.processors.synthesize import ArticleSummarizer
    pipeline = ResearchPipeline(searcher=Searcher(), fetcher=lambda url: ("", url, None, []), planner=NoPlanner(),
                                summarizer=ArticleSummarizer(enabled=False))
    state, items, _ = pipeline.run("vite 5 ERR_REQUIRE_ESM fix", lite=True)
    assert state.intent == "answer" and state.max_reflections <= 1 and state.llm_calls == 0 and not state.deep


# ----------------------------------------------------------------------------- what changes files is never automatic
def with_tools(root: Path, scripts: dict, *bins: str) -> None:
    node_project(root, scripts)
    for name in bins:
        (root / "node_modules" / ".bin" / name).write_text("#!/bin/sh")


@pytest.mark.parametrize("text, tier", [
    ("npx eslint src", AUTO), ("npx eslint --fix src", ASK), ("eslint src --fix-type layout", ASK), ("npx eslint -o a.js src", ASK),
    ("npx eslint --fix-dry-run src", AUTO),
    ("npx prettier --check src", AUTO), ("npx prettier --check --write src", ASK), ("npx prettier -w src", ASK),
    ("npx tsc --noEmit", AUTO), ("npx tsc", ASK), ("npx tsc --noEmit false", ASK), ("npx tsc --init --noEmit", ASK),
    ("npx jest", AUTO), ("npx jest -u", ASK), ("npx jest --updateSnapshot", ASK), ("npx jest --update-snapshot=true", ASK),
    ("npx vitest run", AUTO), ("npx vitest run --update", ASK), ("npx vitest run -u", ASK), ("npx mocha -u tdd", AUTO),
    ("node node_modules/eslint/bin/eslint.js --fix src", ASK),
    ("npm run lint", AUTO), ("npm run lint -- --fix", ASK), ("npm run lint --fix", ASK), ("yarn lint --fix", ASK), ("npm test -- -u", ASK),
    ("npm run check", ASK), ("npm run typecheck", ASK), ("npm run compile", ASK), ("npm run build", AUTO),
    ("npm test --script-shell=./x", ASK),
])
def test_commands_that_change_files_are_asked_about(tmp_path, text, tier):
    with_tools(tmp_path, {"lint": "eslint .", "test": "jest", "build": "tsc && vite build", "check": "eslint . --fix && tsc --noEmit",
                          "typecheck": "npm run format && tsc --noEmit", "format": "prettier --write .",
                          "compile": "tsc --noEmit", "precompile": "prettier -w src"},
               "eslint", "prettier", "tsc", "jest", "vitest", "mocha")
    found = classify_command(text, tmp_path)
    assert found.tier == tier, found
    if tier == ASK:
        assert "sửa file" in found.reason or "chạy chương trình khác" in found.reason


def test_a_compiler_that_writes_nothing_by_its_own_settings_is_automatic(tmp_path):
    with_tools(tmp_path, {}, "tsc")
    (tmp_path / "tsconfig.json").write_text('{ // chỉ kiểm tra\n "compilerOptions": { "noEmit": true } }', encoding="utf-8")
    assert classify_command("npx tsc", tmp_path).tier == AUTO
    assert classify_command("npx tsc -p other.json", tmp_path).tier == ASK


@pytest.mark.parametrize("text, tier", [
    ("go run ./cmd/app", AUTO), ("go run example.com/tool@latest", ASK), ("go test -run TestA ./...", AUTO),
    ("go test -exec ./x ./...", ASK), ("go build -toolexec=./x ./...", ASK), ("go vet -vettool=./x ./...", ASK),
    ("go vet --vettool ./x ./...", ASK), ("go build -mod=mod ./...", ASK), ("go test ./... -update", ASK), ("go vet -fix ./...", ASK),
    ("go build -ldflags=-extld=./x ./...", ASK), ("go run . -exec", AUTO),
    ("cargo test --release", AUTO), ("cargo clippy --fix", ASK), ("cargo build --config x.toml", ASK), ("cargo check -Zunstable-options", ASK),
    ("cargo run -- --config x.toml", AUTO), ("cargo +nightly build", ASK),
])
def test_compilers_do_not_start_other_programs_by_themselves(tmp_path, text, tier):
    assert classify_command(text, tmp_path).tier == tier


def test_exploring_does_not_change_the_project(tmp_path, monkeypatch):
    """`run` of the tool loop works before any approval."""
    from types import SimpleNamespace

    from hub.agents.code import commands, loop
    with_tools(tmp_path, {"lint": "eslint ."}, "eslint")
    monkeypatch.setattr(commands, "run_command", lambda *_a, **_k: pytest.fail("đã chạy"))
    settings = SimpleNamespace(auto_run_tests=True, command_timeout=5, python_path="")
    for text in ("npx eslint --fix src", "npm run lint -- --fix"):
        with pytest.raises(ValueError, match="sửa file"):
            loop.tool_run(tmp_path, text, settings)
