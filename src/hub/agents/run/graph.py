"""LangGraph subgraph of /run: prepare (Python) -> confirm (interrupt, only for commands that need a yes)
-> execute. 0 Gemini requests: the commands are exactly the ones the user typed or the project defines.

`confirm` has no work before its interrupt, so resuming after the answer runs exactly what was shown.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Annotated, TypedDict

from langchain_core.messages import AIMessage, AnyMessage
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.types import interrupt

from ...progress import report as progress
from ..code import commands as cmd
from ..code import page_check
from ..code.checks import npm_scripts
from ..code.report import with_venv
from ...workspace import confirm as confirm_workspace
from ..code.settings import load_settings
from ..qa.project import resolve_project_root
from . import plan as rp

OUTPUT_LINES = 40
OUTPUT_CHARS = 2500
WHAT = {"test": "test", "build": "build", "install": "cài thư viện"}


class RunState(TypedDict, total=False):
    messages: Annotated[list[AnyMessage], add_messages]
    active_project_root: str
    run_plan: dict           # {"root", "commands": [Command dicts], "allowed": [1-based ASK numbers]}
    run_done: bool


def _last_user_text(state) -> str:
    for message in reversed(state.get("messages", [])):
        if getattr(message, "type", "") == "human":
            return message.content if isinstance(message.content, str) else str(message.content)
    return ""


def _tail(output: str) -> str:
    lines = (output or "").strip().splitlines()
    text = "\n".join(lines[-OUTPUT_LINES:])
    if len(text) > OUTPUT_CHARS:
        text = "…" + text[-OUTPUT_CHARS:]
    elif len(lines) > OUTPUT_LINES:
        text = f"… ({len(lines) - OUTPUT_LINES} dòng đầu đã ẩn)\n" + text
    return text.replace("```", "ˋˋˋ")


def render_results(root: str, results: list[dict], stopped: str = "") -> str:
    ok = sum(1 for r in results if r["ok"] and not r["skipped"])
    failed = sum(1 for r in results if not r["ok"])
    lines = [f"▶ /run trong `{root}`"]
    for r in results:
        icon = "⏭" if r["skipped"] else "✅" if r["ok"] else "❌"
        seconds = f"{r['seconds']}s" if r["seconds"] >= 0.1 else "<0.1s"
        info = r.get("note") or (seconds if not r["skipped"] else "")
        where = f" · 🐳 {r['sandbox']}" if r.get("sandbox") else ""
        lines += ["", f"{icon} `{r['cmd']}`{where}" + (f" · {info}" if info else "")]
        body = _tail(r.get("output", ""))
        if body:
            lines += ["```", body, "```"]
    if stopped:
        lines += ["", stopped]
    summary = f"{ok} lệnh chạy xong" + (f", {failed} lệnh lỗi" if failed else "")
    if failed:
        summary += " · muốn sửa: `/code sửa lỗi <tên test hoặc file>` (Code Agent tự chạy lại kiểm tra sau khi sửa)"
    lines += ["", summary]
    return "\n".join(lines)


def render_how(root: Path, lines: list[str]) -> str:
    """How to start this project, from its files (0 requests)."""
    if lines:
        typed = with_venv(root, lines[0])
        needs = "" if ".venv" in typed or not (root / "requirements.txt").is_file() else \
            "\n\nLần đầu cần cài thư viện: `pip install -r requirements.txt`"
        return f"Chạy bằng lệnh này:\n```\ncd \"{root}\"\n{typed}\n```{needs}\n\nMuốn tôi chạy thử giúp thì nhắn \"chạy thử xem\"."
    if page := page_check.main_page(root):
        return f"Đây là trang web, không cần lệnh: mở file này bằng trình duyệt (bấm đúp vào nó):\n```\n{root / page}\n```"
    scripts = [name for name in ("dev", "start", "serve") if name in npm_scripts(root)]
    if scripts:
        return f"Chạy bằng lệnh này:\n```\ncd \"{root}\"\nnpm install\nnpm run {scripts[0]}\n```"
    return (f"Không thấy file nào là chương trình chính trong `{root}` (main.py, app.py, server, index.html). "
            "Hỏi thêm: `/qa dự án này chạy thế nào`.")


def render_page(result: dict, root: Path) -> str:
    """A web page has no command to run: it was opened and its buttons pressed."""
    lines = [f"{'✅' if result['ok'] else '❌'} Đã {result['cmd']} (`{root}`)."]
    if result["output"]:
        lines += ["", *(f"- {line}" for line in result["output"].splitlines())]
    if not result["ok"]:
        lines += ["", "Nhắn \"sửa đi\" để Code Agent sửa các lỗi này."]
    if result.get("shot"):
        lines += ["", f"Ảnh chụp: {result['shot']}"]
    return "\n".join(lines)


def build_run_graph(checkpointer=None, settings_loader=load_settings):
    def finish(text: str, root: str = "") -> dict:
        update = {"run_plan": {}, "run_done": True, "messages": [AIMessage(content=text, name="run")]}
        if root:
            update["active_project_root"] = root
        return update

    def prepare(state: RunState) -> dict:
        request, target = rp.split_target(_last_user_text(state))
        try:
            root = resolve_project_root(state, f"dự án {target}" if target else "")
        except (InterruptedError, FileNotFoundError, OSError) as exc:
            return finish(str(exc) or "Không xác định được project.")
        root = Path(root).resolve()
        ok, note = confirm_workspace(root, ask=interrupt)      # a new folder: ask once, then remembered
        if not ok:
            return finish(note)
        lines, asked = rp.expand(request, root)
        if not lines and asked == "unclear" and re.search(r"lỗi|bug|kiểm tra|check|crash|sai", request, re.IGNORECASE):
            # "/run kiểm tra lỗi": not a command, but the checks of the project answer it (0 requests)
            from ..code import diagnose
            settings = settings_loader()
            diag = diagnose.collect(root, settings.command_timeout, getattr(settings, "python_path", ""))
            return finish(diagnose.render_report(diag, root, only=True), str(root))
        if not lines and asked == "unclear":
            return finish("Không hiểu đây là lệnh nào. Gõ đúng lệnh cần chạy, vd `/run pytest -x`, `/run npm run build`, "
                          "hoặc `/run test` · `/run build` · `/run install`.", str(root))
        if asked == "how":
            return finish(render_how(root, lines), str(root))
        if asked == "try" and not lines and (page := page_check.main_page(root)):
            return finish(render_page(page_check.run(root, [page])[0], root), str(root))
        if asked == "try" and not lines:
            lines = rp.test_commands(root) or rp.build_commands(root)
        if not lines:
            what = f"lệnh {WHAT[asked]}" if asked in WHAT else "gì để chạy"
            return finish(f"Không tìm thấy {what}{' nào' if asked in WHAT else ''} trong `{root}` (không có test/pytest, package.json, "
                          "go.mod, Cargo.toml…). Gõ lệnh cụ thể, vd `/run python main.py`.", str(root))
        commands = rp.classify(lines, root)
        if all(c.tier == cmd.DENY for c in commands):
            reasons = "\n".join(f"- `{c.text}`: {c.reason}" for c in commands)
            return finish(f"Không chạy lệnh nào:\n{reasons}\n\nTạo nhánh/commit/push dùng `/git`; "
                          "xoá file hoặc lệnh hệ thống thì tự chạy trong terminal.", str(root))
        return {"run_plan": {"root": str(root), "commands": cmd.to_dicts(commands), "allowed": []},
                "run_done": False, "active_project_root": str(root)}

    def confirm(state: RunState) -> dict:
        plan = dict(state.get("run_plan") or {})
        commands = cmd.from_dicts(plan.get("commands", []))
        asks = [c for c in commands if c.tier == cmd.ASK]
        answer = interrupt(cmd.render_command_question(commands, plan.get("root", "")))
        plan["allowed"] = sorted(cmd.parse_command_answer(answer, len(asks)))
        return {"run_plan": plan}

    def execute(state: RunState) -> dict:
        plan = state.get("run_plan") or {}
        root = Path(plan["root"])
        allowed = set(plan.get("allowed") or [])
        settings = settings_loader()
        results, ask_number, stopped = [], 0, ""
        for command in cmd.from_dicts(plan.get("commands", [])):
            base = {"cmd": command.text, "ok": True, "skipped": True, "output": "", "seconds": 0.0}
            if stopped:
                results.append({**base, "note": "không chạy vì lệnh trước bị lỗi"})
                continue
            if command.tier == cmd.ASK:
                ask_number += 1
                if ask_number not in allowed:
                    results.append({**base, "note": "bạn không cho phép"})
                    continue
            progress(f"Chạy `{command.text}`…")
            result = cmd.run_command(command, root, settings.command_timeout, getattr(settings, "python_path", ""))
            results.append(result)
            if not result["ok"] and command.kind in {"venv", "install"}:
                stopped = "Dừng: bước cài đặt lỗi nên các lệnh sau sẽ không chạy đúng."
        return finish(render_results(str(root), results, stopped), str(root))

    def after_prepare(state):
        if state.get("run_done"):
            return END
        commands = (state.get("run_plan") or {}).get("commands", [])
        return "confirm" if any(c.get("tier") == cmd.ASK for c in commands) else "execute"

    g = StateGraph(RunState)
    g.add_node("prepare", prepare)
    g.add_node("confirm", confirm)
    g.add_node("execute", execute)
    g.add_edge(START, "prepare")
    g.add_conditional_edges("prepare", after_prepare, {END: END, "confirm": "confirm", "execute": "execute"})
    g.add_edge("confirm", "execute")
    g.add_edge("execute", END)
    return g.compile(checkpointer=checkpointer)
