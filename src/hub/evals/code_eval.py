"""Code Agent evaluation: does the agent solve real tasks, and what does it cost?

Each task (benchmarks/code_tasks.json) is a tiny project plus a request. The runner copies the project to a
temp folder, runs the code agent in `approval_mode=auto` (same graph, same security rules as /code), then
adds HIDDEN tests the agent never saw and runs pytest. A task passes only if those tests pass.

Measured per task: pass/fail, Gemini requests, tokens, tool calls, tool-loop calls, seconds.
Results are written as JSONL (one line per run) so runs with different settings can be compared:

    hub-eval                                   # all tasks, current settings
    hub-eval --set explore_rounds=0            # same tasks without the tool loop
    hub-eval --only add-function --repeat 3    # flakiness of one task
    hub-eval --hard                            # harder set: big projects, decoys, bug only visible in tests
    hub-eval --check-tasks                     # validate the task set itself (no LLM call)
    hub-eval real                              # the whole hub on 30 real requests (see real_eval.py)
    hub-eval 44                                # 44 tasks of an agent, 100 points (see list44.py)

Everything is local: projects live in a temp folder, the data dir (ledger, egress log, backups) is a
separate temp folder, and only the code agent's own Gemini calls leave the machine.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

DEFAULT_TASKS = Path(__file__).resolve().parents[3] / "benchmarks" / "code_tasks.json"
HARD_TASKS = DEFAULT_TASKS.with_name("code_tasks_hard.json")   # larger projects: exploration needed
DEFAULT_RESULTS = Path(__file__).resolve().parents[3] / "benchmarks" / "results"
# The hard set measures exploration: its projects (31-37k chars) must NOT fit the context, so it keeps the old
# 24k budget even though the default is now larger. Override with --set max_context_chars=...
HARD_CONTEXT_CHARS = 24_000
STOP_ANSWER = "dừng"       # answer to any question the agent asks: an eval run never waits for a human
MAX_RESUMES = 3


# --------------------------------------------------------------------------- tasks
def load_tasks(path: str | Path = DEFAULT_TASKS, only: list[str] | None = None) -> list[dict]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    tasks = data["tasks"] if isinstance(data, dict) else data
    if only:
        wanted = set(only)
        tasks = [t for t in tasks if t["id"] in wanted]
        missing = wanted - {t["id"] for t in tasks}
        if missing:
            raise SystemExit(f"Không có task: {', '.join(sorted(missing))}")
    return tasks


def write_files(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="\n")


def run_pytest(root: Path, timeout: int = 120) -> tuple[bool, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GOOGLE_", "GEMINI_"))}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"          # like the agent's own checks: Vietnamese output on Windows pipes
    try:
        done = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"], cwd=root,
                              capture_output=True, text=True, timeout=timeout, env=env, encoding="utf-8",
                              errors="replace")
    except subprocess.TimeoutExpired:
        return False, f"pytest quá {timeout}s"
    return done.returncode == 0, ((done.stdout or "") + (done.stderr or ""))[-2000:]


def check_task(task: dict, workdir: Path) -> list[str]:
    """Problems with the task itself: hidden tests must FAIL on the start files and PASS on the reference."""
    problems = []
    for variant in ("start", "reference"):
        root = workdir / f"{task['id']}-{variant}"
        write_files(root, task["files"])
        if variant == "reference":
            write_files(root, task.get("reference") or {})
        write_files(root, task["hidden_tests"])
        ok, output = run_pytest(root)
        if variant == "start" and ok:
            problems.append(f"{task['id']}: hidden tests already pass before any change")
        if variant == "reference" and not ok:
            problems.append(f"{task['id']}: reference solution fails the hidden tests\n{output[-600:]}")
    return problems


# --------------------------------------------------------------------------- one run
@contextmanager
def _env(**values):
    old = {k: os.environ.get(k) for k in values}
    os.environ.update({k: str(v) for k, v in values.items()})
    try:
        yield
    finally:
        for key, value in old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _report_title(state: dict) -> str:
    for message in reversed(state.get("messages") or []):
        if getattr(message, "type", "") == "ai":
            return str(message.content).split("\n", 1)[0]
    return ""


def run_task(task: dict, workdir: Path, settings: dict | None = None, llm_factory=None) -> dict:
    """Run the code agent on one task in its own folder; returns the scored result (never raises)."""
    from langchain_core.messages import HumanMessage
    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.types import Command

    from ..agents.code.graph import build_code_graph
    from ..model_router import TRACKER

    run_id = f"{task['id']}-{uuid.uuid4().hex[:6]}"
    root = workdir / run_id / "project"
    data = workdir / run_id / "data"
    write_files(root, task["files"])
    data.mkdir(parents=True, exist_ok=True)
    config = {"approval_mode": "auto", **(settings or {})}
    (data / "code-agent.json").write_text(json.dumps(config), encoding="utf-8")

    result: dict = {"task": task["id"], "tags": task.get("tags", []), "settings": settings or {}}
    started = time.time()
    state: dict = {}
    with _env(HUB_DATA_DIR=data, HUB_WORKSPACE_ROOTS=root, HUB_SPINNER="false"):
        graph = build_code_graph(llm_factory=llm_factory, backup_root=data / "backups", checkpointer=MemorySaver())
        thread = {"configurable": {"thread_id": run_id}, "recursion_limit": 100}
        TRACKER.begin_turn()
        try:
            out = graph.invoke({"messages": [HumanMessage(f'trong dự án "{root}" {task["request"]}')]}, thread)
            resumes = 0
            while "__interrupt__" in out and resumes < MAX_RESUMES:
                result.setdefault("asked", []).append(str(out["__interrupt__"][0].value)[:300])
                out = graph.invoke(Command(resume=STOP_ANSWER), thread)
                resumes += 1
            state = graph.get_state(thread).values
        except Exception as exc:  # a crash is a failed task, not a crashed eval
            result["crash"] = f"{type(exc).__name__}: {exc}"
        result.update({
            "seconds": round(time.time() - started, 1),
            "llm_calls": state.get("llm_calls", TRACKER.turn_calls),
            "tokens_in": TRACKER.turn_input_tokens,
            "tokens_out": TRACKER.turn_output_tokens,
            "tool_calls": state.get("tool_calls", 0),
            "loop_calls": len(state.get("explore_log") or []),
            "explore_log": list(state.get("explore_log") or [])[:30],
            "model_key": state.get("model_key", ""),
            "rounds": state.get("round", 0),
            "repairs": state.get("repair_attempts", 0),
            "agent_error": (state.get("error") or "")[:300],
            "report": _report_title(state),
            "files_changed": [a["path"] for a in state.get("applied_all") or []],
        })
    write_files(root, task["hidden_tests"])
    passed, output = run_pytest(root)
    result["passed"] = passed and "crash" not in result
    if not passed:
        result["pytest_tail"] = output[-800:]
    return result


# --------------------------------------------------------------------------- report
def summarize(results: list[dict]) -> str:
    if not results:
        return "Không có kết quả."
    lines = [f"{'task':<32} {'kết quả':<8} {'LLM':>4} {'token':>8} {'tool':>5} {'loop':>5} {'giây':>6}"]
    for r in results:
        tokens = r.get("tokens_in", 0) + r.get("tokens_out", 0)
        mark = "PASS" if r["passed"] else "FAIL"
        lines.append(f"{r['task']:<32} {mark:<8} {r.get('llm_calls', 0):>4} {tokens:>8} "
                     f"{r.get('tool_calls', 0):>5} {r.get('loop_calls', 0):>5} {r.get('seconds', 0):>6}")
    n = len(results)
    passed = sum(r["passed"] for r in results)
    avg = lambda key: sum(r.get(key, 0) for r in results) / n  # noqa: E731
    tokens = sum(r.get("tokens_in", 0) + r.get("tokens_out", 0) for r in results) / n
    lines += ["", f"Đạt {passed}/{n} ({passed / n:.0%}) · trung bình {avg('llm_calls'):.1f} request · "
                  f"{tokens:,.0f} token · {avg('loop_calls'):.1f} lệnh công cụ · {avg('seconds'):.0f}s/task"]
    failed = [r for r in results if not r["passed"]]
    for r in failed[:6]:
        why = r.get("crash") or r.get("agent_error") or r.get("report") or "hidden tests fail"
        lines.append(f"  ✗ {r['task']}: {why[:160]}")
    return "\n".join(lines)


def _parse_set(values: list[str]) -> dict:
    from ..agents.code.settings import _coerce
    out = {}
    for item in values or []:
        key, _, value = item.partition("=")
        key = key.strip()
        try:
            out[key] = _coerce(key, value.strip())
        except (KeyError, ValueError) as exc:
            raise SystemExit(f"--set {item}: {exc}") from None
    if out.get("approval_mode", "auto") != "auto":
        raise SystemExit("Eval luôn chạy approval_mode=auto (không có người duyệt).")
    return out


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["real"]:                       # the whole hub on real requests, not only the code agent
        from .real_eval import main as real
        return real(argv[1:])
    if argv[:1] == ["44"]:                         # the user's own list of 44 tasks, out of 100
        from .list44 import main as list44
        return list44(argv[1:])
    parser = argparse.ArgumentParser(prog="hub-eval", description="Chấm Code Agent trên bộ task cố định.")
    parser.add_argument("--tasks", default=None, help="file task JSON (mặc định benchmarks/code_tasks.json)")
    parser.add_argument("--hard", action="store_true", help="dùng bộ task khó (benchmarks/code_tasks_hard.json)")
    parser.add_argument("--only", default="", help="chỉ chạy các task id (phân cách bằng dấu phẩy)")
    parser.add_argument("--repeat", type=int, default=1, help="chạy mỗi task N lần (đo độ ổn định)")
    parser.add_argument("--set", action="append", default=[], metavar="KEY=VALUE",
                        help="ghi đè cấu hình Code Agent, vd --set explore_rounds=0")
    parser.add_argument("--out", default=str(DEFAULT_RESULTS), help="thư mục lưu kết quả JSONL")
    parser.add_argument("--check-tasks", action="store_true", help="chỉ kiểm tra bộ task (không gọi LLM)")
    parser.add_argument("--keep", action="store_true", help="giữ thư mục làm việc tạm để xem lại")
    args = parser.parse_args(argv)

    from dotenv import load_dotenv
    load_dotenv()
    task_file = args.tasks or (HARD_TASKS if args.hard else DEFAULT_TASKS)
    tasks = load_tasks(task_file, [s for s in args.only.split(",") if s.strip()] or None)
    workdir = Path(tempfile.mkdtemp(prefix="hub-eval-"))
    try:
        if args.check_tasks:
            problems = [p for task in tasks for p in check_task(task, workdir)]
            print("\n".join(problems) or f"OK: {len(tasks)} task hợp lệ (hidden test fail trước, pass với lời giải mẫu).")
            return 1 if problems else 0
        settings = _parse_set(args.set)
        if args.hard and not args.tasks:
            settings.setdefault("max_context_chars", HARD_CONTEXT_CHARS)
        out_dir = Path(args.out)
        out_dir.mkdir(parents=True, exist_ok=True)
        out_file = out_dir / f"code-{datetime.now():%Y%m%d-%H%M%S}.jsonl"
        results = []
        for task in tasks:
            for attempt in range(max(1, args.repeat)):
                print(f"… {task['id']}" + (f" (lần {attempt + 1})" if args.repeat > 1 else ""), flush=True)
                result = run_task(task, workdir, settings)
                result["attempt"] = attempt + 1
                results.append(result)
                with out_file.open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps(result, ensure_ascii=False) + "\n")
        print()
        print(summarize(results))
        print(f"\nKết quả chi tiết: {out_file}")
        return 0
    finally:
        if args.keep:
            print(f"Thư mục làm việc: {workdir}")
        else:
            shutil.rmtree(workdir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
