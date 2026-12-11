"""LangGraph workflow of the code agent (compiled subgraph, used directly as the AgentSpec node).

entry -> resolve -> gather -> propose -> validate -> approval -> execute(+python review) -> report
              ^______ repair loop (slim context) _____|                       |
              ^______ next round (remaining work) _____________________________|
              ^______ ask -> user answers -> next round ________________________|

Why a subgraph: LangGraph re-runs an interrupted *node* from its first line on resume. As a plain
function that called Gemini before `interrupt()`, the agent would call Gemini again after the user
approves and could apply a different patch than the one shown. Here `approval` and `ask` are their own
nodes (deterministic, no LLM), so resume replays only them and the approved patch is the stored one.

Free-tier budget: a typical task costs ONE Gemini call.
* `gather` is pure Python: related files come from the import graph and symbol index, long files are
  sliced by structure, learned recipes preload the files that mattered last time.
* `propose` is the only routine LLM call. It is a tool loop (loop.py): instead of edits the model may
  return a batch of read-only `tool_calls` (read/grep/glob/ls/outline/run_tests); Python runs them and
  asks again with the results, at most `explore_rounds` tool turns. It states the work still `remaining`.
* After a patch, Python decides: remaining work -> next round, a question -> ask the user, a new
  definition nobody registers while its siblings are registered -> only then one review call.
* Repairs send the failing output and the involved files sliced around the error lines, not the
  whole project context again. `max_llm_calls` caps the requests of one task.
* Repairs after a patch you approved (auto_repair): lint failures go to `ruff/eslint --fix` first
  (0 requests); a Gemini repair that stays inside the files you approved is applied without asking
  again; the same failure twice in a row stops the loop. /undo rolls back the whole chain.
* Plan mode (`/code plan`, plan.py): gather -> plan_make (1 request) -> plan_approval (interrupt; changes typed
  by the user -> plan_make again) -> plan_begin (hub/<task> branch) -> plan_step -> the normal round for that
  step -> plan_done (commit, tick, save) -> plan_step ... -> report. `/code tiếp` resumes at plan_step.
"""
from __future__ import annotations

import re
from dataclasses import asdict
from pathlib import Path

from langchain_core.messages import AIMessage
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from ...memory.store import data_dir
from ...model_router import TRACKER, OutputTruncated, _is_lite
from ...progress import report as progress
from ..qa.project import add_workspace_root, discover_projects, resolve_project_root, workspace_roots
from .commands import (ASK, AUTO, DENY, RUN_FAILURE, auto_smoke, classify_all, from_dicts, parse_command_answer,
                       probe_entry, render_command_question, run_command, to_dicts)
from .autofix import failure_signature, lint_fixes
from . import plan as plans
from .explore import error_locations, files_in_notes, find_recipes, focus_terms, save_recipe, unregistered
from .newproject import NewProject, check_new_root, desktop_dir, detect_new_project, unique_target
from .loop import (MAX_RESEARCH, MAX_TEST_RUNS, RESEARCH_COST, Scratchpad, call_signature, check_research_query,
                   default_researcher, describe_call, normalize_calls, research_query, run_tool)
from .prompts import AgentStep, Review, build_prompt, build_review_prompt
from .report import parse_approval, render_approval_prompt, render_diff_page, render_report
from .security import in_workspace, normalize_rel
from .settings import CodeSettings, handle_config_command, load_settings_checked
from .state import CodeState
from .tools import (ToolBudget, _clean_env, apply_changes, build_changes, build_context, classify_request,
                    display_command, extract_paths, git_dirty_paths, git_stat, plan_checks, project_python, read_more,
                    run_checks, stale_references, wants_shrink, summarize_failures)

MAX_DIFF_VIEWS = 8
# One invocation of the graph is limited to 25 steps. Without a human pause (auto mode) a pass costs 5 nodes,
# so passes are capped; in approve mode every pass ends at an approval pause, which restarts the step counter.
MAX_PASSES_AUTO = 4
MAX_PASSES_APPROVE = 8
STOP_WORDS = {"n", "no", "dừng", "dung", "stop", "thôi", "thoi", "kết thúc", "ket thuc", "0", "huỷ", "huy", "cancel"}
RESET = {
    "request": "", "base_request": "", "round_goal": "", "kind": "", "project_root": "", "tool_calls": 0,
    "llm_calls": 0, "repair_attempts": 0, "round": 1, "passes": 0, "context": "", "context_files": [], "explore_log": [],
    "touched": [], "read_next": [], "focus_lines": {}, "recipes": [], "findings": [], "learned": "",
    "summary_log": [], "next_action": "", "pending_question": "", "stopped": False,
    "feedback": "", "model_key": "", "proposal_model": "", "proposal": {}, "changes": [], "diff_text": "", "warnings": [],
    "checks_plan": [], "approved": False, "cancelled": False, "applied_all": [], "backup_dirs": [],
    "check_results": [], "need_repair": False, "last_errors": [], "notes": [], "done": False, "error": "",
    "new_project": False, "commands_plan": [], "command_results": [], "commands_wait": False, "retry_commands": [],
    "approved_scope": [], "auto_applied": False, "auto_repairs": [], "group_id": "", "failure_sig": "", "stalled": "",
    "plan_cmd": "", "plan": {}, "plan_feedback": "", "plan_revisions": 0, "plan_index": -1, "step_files": [],
    "step_noop": "", "step_log_start": 0,
}
ROUND_RESET = {"approved_scope": [], "group_id": "", "failure_sig": "", "stalled": "", "auto_applied": False}
# A plan step starts like a fresh task (own request budget, repairs and passes); files changed so far stay known.
STEP_RESET = {
    **ROUND_RESET, "round": 1, "repair_attempts": 0, "passes": 0, "llm_calls": 0, "tool_calls": 0, "feedback": "",
    "need_repair": False, "next_action": "", "pending_question": "", "proposal": {}, "changes": [], "diff_text": "",
    "warnings": [], "checks_plan": [], "check_results": [], "commands_plan": [], "command_results": [],
    "commands_wait": False, "retry_commands": [], "error": "", "cancelled": False, "approved": False,
    "focus_lines": {}, "findings": [], "context": "", "context_files": [], "explore_log": [], "last_errors": [],
    "step_files": [], "step_noop": "", "stopped": False,
}
AUTO_REPAIR_MAX_LINES = 200      # bigger repairs are shown to you even inside the approved files
_CANCEL = {"0", "q", "huỷ", "hủy", "huy", "thôi", "cancel", "bỏ qua"}


class LLMBudgetExceeded(RuntimeError):
    pass


def _last_user_text(state) -> str:
    for message in reversed(state.get("messages", [])):
        if getattr(message, "type", "") == "human":
            return message.content if isinstance(message.content, str) else str(message.content)
    return ""


BIG_KINDS = {"feature", "new_project"}
TRUNCATED_NUDGE = ("Lần trả lời trước BỊ CẮT giữa chừng vì quá dài ({detail}); không có gì được áp dụng. "
                   "Lần này trả lời NGẮN: dùng modify cho từng chỗ cần sửa (old_str ngắn, đủ duy nhất), KHÔNG replace "
                   "cả file lớn, không lặp lại nội dung. Việc lớn thì làm phần chính trước, phần còn lại ghi vào remaining.")
# The model explained that the user must pick a direction but left `question` empty: ask with its own words (0 request)
_NEEDS_CHOICE = re.compile(r"\?|lựa chọn|người dùng chọn|cần (?:bạn|người dùng) (?:chọn|quyết định)|quyết định|"
                           r"hướng nào|cách nào|choose|which (?:approach|option)", re.IGNORECASE)


def choice_question(analysis: str) -> str:
    text = (analysis or "").strip()
    if not text or not _NEEDS_CHOICE.search(text):
        return ""
    return text[:700] + "\n\nBạn muốn làm theo hướng nào? (gõ `tự chọn` để agent làm theo hướng nó đề xuất)"
REFUSAL_NUDGE = ("Lần trả lời trước KHÔNG có chỉnh sửa, không gọi công cụ, không hỏi người dùng. Lý do bạn đưa ra: {reason}\n"
                 "Yêu cầu này làm được: hãy đề xuất một phiên bản chạy được ngay (edits, có thể replace cả file, "
                 "việc còn lại ghi vào remaining), hoặc gọi công cụ nếu cần tìm hiểu thêm, hoặc dùng question để hỏi "
                 "người dùng chọn giữa 2-3 hướng làm cụ thể.")


def scaled_settings(settings: CodeSettings, kind: str) -> CodeSettings:
    """Big jobs (upgrade a game to 3D, build a new project) get a bigger request budget instead of being refused.

    The user's numbers stay the base: requests x1.5, +2 work rounds, +2 tool turns, tool calls x1.5 (within bounds).
    When the strong model runs out of quota the router falls back to the next models of the pool (lite last)."""
    if kind not in BIG_KINDS:
        return settings
    from dataclasses import replace
    from .settings import INT_BOUNDS
    def cap(key, value):
        return min(INT_BOUNDS[key][1], value)
    return replace(settings, max_llm_calls=cap("max_llm_calls", settings.max_llm_calls * 3 // 2),
                   max_rounds=cap("max_rounds", settings.max_rounds + 2),
                   explore_rounds=cap("explore_rounds", settings.explore_rounds + 2),
                   max_tool_calls=cap("max_tool_calls", int(settings.max_tool_calls * 1.5)))


def previous_attempt(state) -> str:
    """What the last repair round tried, so the next one does not repeat it (0 requests: built from state)."""
    proposal = state.get("proposal") or {}
    lines = ["<previous_attempt>"]
    if proposal.get("analysis"):
        lines.append("Hướng đã thử: " + str(proposal["analysis"]).strip()[:500])
    diff = state.get("diff_text") or ""
    if state.get("changes") and diff:
        lines.append("Patch này ĐÃ ÁP DỤNG (file trong CONTEXT là bản sau patch) nhưng kiểm tra thất bại:")
        lines.append(diff[:4000] + ("\n…(diff cắt bớt)" if len(diff) > 4000 else ""))
    else:
        edits = proposal.get("edits") or []
        if edits:
            lines.append("Patch này BỊ TỪ CHỐI, chưa áp dụng:")
            for edit in edits[:12]:
                anchor = f" (old_str: {str(edit.get('old_str') or '')[:100]!r})" if edit.get("action") == "modify" else ""
                lines.append(f"- {edit.get('action')} {edit.get('path')}{anchor}")
    lines.append("Đừng lặp lại cách trên: xác định nguyên nhân gốc rồi sửa khác đi.")
    lines.append("</previous_attempt>")
    return "\n".join(lines) if len(lines) > 3 else ""


def _settings(state) -> CodeSettings:
    return scaled_settings(CodeSettings(**state["settings"]), state.get("kind", ""))


def choose_model_key(strategy: str, attempt: int, kind: str, explicit_files: int) -> str:
    """cheap -> "code"; strong -> "code_strong"; hybrid upgrades only when the task needs it.

    hybrid: refactor/debug requests, tasks touching >= 3 files, or the SECOND repair attempt
    (the first repair usually only needs the error output, which the cheap model handles).
    """
    if strategy == "strong":
        return "code_strong"
    if strategy == "hybrid" and (attempt >= 2 or kind in {"refactor", "debug", "new_project", "feature"}
                                 or explicit_files >= 3):
        return "code_strong"
    return "code"


def _default_llm_factory(key: str):
    from ...model_router import get_llm  # lazy: importing the package must not need Gemini
    return get_llm(key)  # reads HUB_MODEL_CODE / HUB_MODEL_CODE_STRONG, falls back to MODEL_POOL


def _pass_cap(settings: CodeSettings) -> int:
    base = MAX_PASSES_AUTO if settings.approval_mode == "auto" else MAX_PASSES_APPROVE
    return base + max(0, settings.max_rounds - 3) * 2      # each extra work round may need a repair pass


def _follow_up_request(state, goal: str, extra: str = "") -> str:
    log = "\n".join(f"- Vòng {e['round']}: {e['summary']} ({', '.join(e['files'])})" for e in state.get("summary_log", []))
    parts = [state["base_request"], "[Đã hoàn thành ở các vòng trước]\n" + log]
    if extra:
        parts.append(extra)
    parts.append(f"[Việc cần làm ở vòng {state.get('round', 1)}]\n{goal}")
    return "\n\n".join(parts)


def auto_repair_blocker(state, settings: CodeSettings) -> str:
    """'' when this repair may be applied without asking: it fixes a patch YOU approved in this round, touches
    only those files, creates nothing, does not rewrite a file it did not create, stays small and needs no
    command that requires your permission. Otherwise the reason it is shown to you."""
    if not settings.auto_repair:
        return "auto_repair=false"
    if not state.get("repair_attempts"):
        return "không phải lần sửa lỗi"
    scope = set(state.get("approved_scope") or [])
    if not scope:
        return "chưa có patch nào được bạn duyệt trong vòng này"
    changes = state.get("changes") or []
    outside = [c["path"] for c in changes if c["path"] not in scope or c["action"] == "create"]
    if outside:
        return "sửa/tạo file ngoài các file bạn đã duyệt: " + ", ".join(outside[:3])
    created = {a["path"] for a in state.get("applied_all") or [] if a.get("action") == "create"}
    rewritten = [normalize_rel(e.get("path", "")) for e in (state.get("proposal") or {}).get("edits") or []
                 if e.get("action") == "replace"]
    rewritten = [r for r in rewritten if r not in created]
    if rewritten:
        return "viết lại cả file " + ", ".join(rewritten[:3])
    size = sum(c.get("added", 0) + c.get("removed", 0) for c in changes)
    if size > AUTO_REPAIR_MAX_LINES:
        return f"patch sửa lỗi lớn ({size} dòng thay đổi)"
    if any(c.get("tier") == ASK for c in state.get("commands_plan") or []):
        return "cần chạy lệnh phải hỏi bạn"
    return ""


def note_failure(state, update: dict, text: str) -> None:
    """Remember the failure; the same one right after a repair means the repair made no progress."""
    signature = failure_signature(text)
    attempt = state.get("repair_attempts", 0)
    if signature and attempt and signature == state.get("failure_sig"):
        update["stalled"] = f"lần sửa {attempt} vẫn gặp đúng lỗi như lần trước"
    update["failure_sig"] = signature


def merge_applied(previous: list[dict], applied: list[dict]) -> list[dict]:
    merged = {a["path"]: dict(a) for a in previous}
    for item in applied:
        if item["path"] in merged:  # created earlier in this run, edited again: still "create"
            merged[item["path"]]["added"] += item["added"]
            merged[item["path"]]["removed"] += item["removed"]
        else:
            merged[item["path"]] = dict(item)
    return list(merged.values())


def current_step(state) -> dict:
    """The plan step being worked on ({} outside plan mode)."""
    index, steps = state.get("plan_index", -1), (state.get("plan") or {}).get("steps") or []
    return steps[index] if 0 <= index < len(steps) else {}


def _checks_ok(state) -> bool:
    return all(r.get("ok") for r in [*(state.get("check_results") or []), *(state.get("command_results") or [])])


def build_code_graph(llm_factory=None, backup_root: Path | None = None, checkpointer=None, researcher=None):
    """`researcher(query) -> (text, llm_requests)` serves the `research` tool (default: lite Research Agent)."""
    research_fn = researcher or default_researcher

    def make_llm(key: str):
        factory = llm_factory or _default_llm_factory
        try:
            return factory(key)
        except TypeError:  # factories that take no argument (same convention as the supervisor)
            return factory()

    def ask_model(key: str, schema, prompt: str):
        result = make_llm(key).with_structured_output(schema).invoke(prompt)
        return result if isinstance(result, schema) else schema(**(result or {}))

    # ---- nodes -------------------------------------------------------------------------------
    def entry(state: CodeState) -> dict:
        text = _last_user_text(state)
        reply = handle_config_command(text)
        if reply is not None:
            return {**RESET, "done": True, "messages": [AIMessage(content=reply, name="code")]}
        settings, warnings = load_settings_checked()
        cmd, rest = plans.parse_command(text)
        if cmd == "new":
            return {**RESET, "request": rest, "base_request": rest, "kind": classify_request(rest),
                    "settings": asdict(settings), "notes": warnings, "plan_cmd": "new"}
        if not cmd:
            from ...review_store import context_for
            review = context_for(text)          # "sửa theo review PR #12": the saved findings become part of the task
            if review:
                warnings = [*warnings, "Dùng góp ý từ lần review đã lưu."]
                text = f"{text}\n\n{review}"
        return {**RESET, "request": text, "base_request": text, "kind": classify_request(text) if not cmd else "",
                "settings": asdict(settings), "notes": warnings, "plan_cmd": cmd}

    def ask_location(new: NewProject) -> Path:
        """Where to create a new project when the message did not say (replayed safely: no LLM before it)."""
        options = [("Desktop", desktop_dir())]
        options += [(root.name, root) for root in workspace_roots()[:3] if root != desktop_dir()]
        prompt = "\n".join([f"Tạo dự án mới `{new.name}` ở đâu?", "",
                            *[f"{i}. {label} — {path}" for i, (label, path) in enumerate(options, 1)], "",
                            "Nhập số, hoặc đường dẫn thư mục cha (dự án sẽ là một thư mục con mới); 0 để huỷ:"])
        first = prompt
        for _ in range(3):
            answer = str(interrupt(prompt)).strip().strip("\"'`")
            if answer.casefold() in _CANCEL:
                raise InterruptedError("Đã huỷ tạo dự án mới.")
            if answer.isdigit() and 1 <= int(answer) <= len(options):
                return options[int(answer) - 1][1]
            path = Path(answer).expanduser()
            if answer and path.is_absolute() and path.is_dir():
                return path.resolve()
            prompt = f"Không hiểu `{answer}` (cần số hoặc thư mục có sẵn).\n\n{first}"
        raise FileNotFoundError("Không xác định được nơi tạo dự án mới.")

    def resolve(state: CodeState) -> dict:
        progress("Xác định project…")
        try:
            plan_cmd = state.get("plan_cmd", "")
            new = (detect_new_project(state["request"], discover_projects()) if plan_cmd in {"", "new"} else None)
            if new is not None:
                parent = new.parent or ask_location(new)
                target = unique_target(parent, new.name)
                check_new_root(target)
                return {"project_root": str(target), "new_project": True, "kind": "new_project", "recipes": []}
        except (InterruptedError, FileNotFoundError, FileExistsError, PermissionError, OSError) as exc:
            return {"error": str(exc) or "Không tạo được dự án mới ở vị trí này."}
        try:
            root = resolve_project_root(state, state["request"])
        except (InterruptedError, FileNotFoundError, OSError) as exc:
            return {"error": str(exc) or "Không xác định được project root."}
        if not in_workspace(root):
            return {"error": f"Project nằm ngoài HUB_WORKSPACE_ROOTS: {root}. Code Agent chỉ sửa code trong "
                             "các workspace đã khai báo (đặt HUB_WORKSPACE_ROOTS trong .env)."}
        if state.get("plan_cmd") == "resume":
            plan = plans.load_plan(root)
            if plan is None or plans.next_index(plan) == -1:     # nothing to resume: "tiếp" is a normal request
                return {"project_root": str(root), "active_project_root": str(root), "plan_cmd": "",
                        "kind": classify_request(state["request"]), "recipes": find_recipes(root, state["request"])}
            return {"project_root": str(root), "active_project_root": str(root), "plan": plan,
                    "new_project": bool(plan.get("new_project")) and not Path(root).exists()}
        if state.get("plan_cmd") in {"show", "cancel", "skip"}:
            return {"project_root": str(root), "active_project_root": str(root)}
        recipes = find_recipes(root, state["request"])
        notes = list(state.get("notes", []))
        if recipes:
            notes.append("Dùng công thức đã học: " + ", ".join(r["name"] for r in recipes))
        return {"project_root": str(root), "active_project_root": str(root), "recipes": recipes, "notes": notes}

    def gather(state: CodeState) -> dict:
        """Pure Python: no LLM call. Repairs get a slim context focused on the failure."""
        update: dict = {}
        attempts = state.get("repair_attempts", 0)
        if state.get("need_repair"):
            attempts += 1
            update.update({"repair_attempts": attempts, "need_repair": False})
        update["passes"] = state.get("passes", 0) + 1
        settings = _settings(state)
        root = Path(state["project_root"])
        budget = ToolBudget(settings.max_tool_calls, state.get("tool_calls", 0))
        repair = bool(state.get("feedback"))
        progress("Đọc code quanh chỗ lỗi…" if repair else "Đọc code liên quan…")
        if state.get("new_project") and not root.exists():
            update.update({"context": "<project_tree>\n(thư mục MỚI, chưa có file nào: hãy tạo toàn bộ dự án)\n</project_tree>",
                           "context_files": [], "read_next": [], "focus_lines": {}})
            return update
        focus = {rel: set(lines) for rel, lines in (state.get("focus_lines") or {}).items()}
        extra = list(state.get("read_next", []))
        if not repair and not state.get("passes") and RUN_FAILURE.search(state.get("base_request", "")) \
                and settings.auto_run_tests and budget.try_spend():
            # "mở lên không chạy": see what actually happens before guessing, and read the WHOLE entry file
            probe = probe_entry(root, settings.command_timeout, settings.python_path)
            if probe:
                rel, result = probe
                extra = [rel, *extra]
                status = "CHẠY ĐƯỢC" if result.get("ok") else "LỖI"
                detail = result.get("note") or ""
                update["feedback"] = (f"<run_result>\nPython đã chạy thử `python {rel}` trước khi bạn sửa: {status}"
                                      f"{' (' + detail + ')' if detail else ''}, {result.get('seconds', 0)}s.\n"
                                      f"{(result.get('output') or '(không có output)')[-2500:]}\n</run_result>\n"
                                      "Người dùng nói chương trình không chạy: dựa vào kết quả chạy thật ở trên, "
                                      "đọc HẾT file chính (cả phần cuối) trước khi sửa.")
        context, shown, notes = build_context(
            root, state["request"], state.get("touched", []), settings.max_context_chars, budget,
            extra=extra, slim=repair, focus_lines=focus,
            recipes=[] if repair else state.get("recipes", []))
        update.update({"context": context, "context_files": shown, "tool_calls": budget.used,
                       "read_next": [], "focus_lines": {}, "notes": [*state.get("notes", []), *notes]})
        if repair and "<previous_attempt>" not in state["feedback"]:
            block = previous_attempt(state)
            if block:
                update["feedback"] = state["feedback"].rstrip() + "\n\n" + block
        return update

    def propose(state: CodeState) -> dict:
        settings = _settings(state)
        root = Path(state["project_root"])
        budget = ToolBudget(settings.max_tool_calls, state.get("tool_calls", 0))
        key = choose_model_key(settings.model_strategy, state.get("repair_attempts", 0),
                               state.get("kind", ""), len(state.get("context_files", [])))
        context = state.get("context", "")
        shown = list(state.get("context_files", []))
        trace = list(state.get("explore_log", []))
        llm_calls = state.get("llm_calls", 0)
        scratch = Scratchpad(max(8000, int(settings.max_context_chars * 1.5)))
        focus = focus_terms(state["request"])
        seen: set[tuple] = set()
        turns = tests_run = researched = 0
        nudge = ""               # set once when the model returned nothing usable (no edits, no tools, no question)
        truncated = False        # one retry after an answer cut off at the output limit
        while True:
            if llm_calls >= settings.max_llm_calls:
                return {"error": f"Đã dùng hết max_llm_calls={settings.max_llm_calls} lần gọi Gemini cho tác vụ này; "
                                 "dừng để giữ quota (đổi bằng /code config max_llm_calls <số>).",
                        "tool_calls": budget.used, "llm_calls": llm_calls, "explore_log": trace}
            if not budget.try_spend():
                return {"error": f"Vượt giới hạn max_tool_calls={settings.max_tool_calls}; dừng để tránh tốn token.",
                        "llm_calls": llm_calls, "explore_log": trace}
            tools_left = max(0, settings.explore_rounds - turns)
            prompt = build_prompt(state["request"], state.get("kind", ""), context,
                                  "\n\n".join(p for p in (state.get("feedback", ""), nudge) if p),
                                  state.get("repair_attempts", 0),
                                  scratch=scratch.render() if scratch else "", tools_left=tools_left)
            if turns:
                progress(f"Suy luận sau lượt công cụ {turns}…")
            else:
                progress("Đề xuất patch sửa lỗi…" if state.get("feedback") else "Đề xuất patch…")
            llm_calls += 1
            try:
                step = ask_model(key, AgentStep, prompt)
            except OutputTruncated as exc:     # never apply a cut-off answer: ask once more for small edits
                if truncated or llm_calls >= settings.max_llm_calls:
                    return {"error": f"Gemini trả lời bị cắt cụt 2 lần ({exc}); không áp dụng gì. Thử chia yêu cầu "
                                     "nhỏ hơn.", "tool_calls": budget.used, "llm_calls": llm_calls, "explore_log": trace}
                truncated = True
                nudge = TRUNCATED_NUDGE.format(detail=exc)
                progress("Câu trả lời bị cắt giữa chừng: yêu cầu làm lại ngắn gọn…")
                continue
            except RuntimeError as exc:  # ModelRouter: quota / no model available
                return {"error": f"Gemini không khả dụng: {exc}", "tool_calls": budget.used, "llm_calls": llm_calls,
                        "explore_log": trace}
            except Exception as exc:
                return {"error": f"Không nhận được đề xuất hợp lệ từ Gemini ({type(exc).__name__}: {exc})",
                        "tool_calls": budget.used, "llm_calls": llm_calls, "explore_log": trace}
            calls = normalize_calls(step)
            empty = not (step.edits or calls or step.question.strip() or step.need_files or step.remaining)
            # a plan step may rightly need no change (an earlier step covered it): no second request to insist
            if empty and not nudge and llm_calls < settings.max_llm_calls and state.get("plan_index", -1) < 0:
                nudge = REFUSAL_NUDGE.format(reason=(step.analysis or "(không có)").strip()[:400])
                progress("Gemini chưa đề xuất gì: yêu cầu làm lại…")
                continue
            if step.edits or not calls or tools_left <= 0:
                break
            turns += 1
            ran = 0
            for call in calls:
                header = describe_call(call)
                sig = call_signature(call)
                if sig in seen:
                    scratch.add(turns, header, "(đã gọi ở lượt trước: xem kết quả phía trên)")
                    continue
                if call.get("tool") in {"run_tests", "run"} and tests_run >= MAX_TEST_RUNS:
                    scratch.add(turns, header, f"BỊ CHẶN: tối đa {MAX_TEST_RUNS} lần run_tests/run mỗi lượt đề xuất.")
                    continue
                if not budget.try_spend():
                    scratch.add(turns, header, f"BỊ CHẶN: hết max_tool_calls={settings.max_tool_calls}.")
                    break
                seen.add(sig)
                if call.get("tool") == "research":
                    try:
                        if not settings.web_research:
                            raise ValueError("web_research=false: người dùng tắt tra web")
                        if researched >= MAX_RESEARCH:
                            raise ValueError(f"tối đa {MAX_RESEARCH} lần research mỗi lượt đề xuất")
                        if llm_calls + RESEARCH_COST + 1 > settings.max_llm_calls:
                            raise ValueError("không đủ ngân sách request (max_llm_calls) để tra web; dùng điều đã biết")
                        query = check_research_query(research_query(call))
                        progress(f"Tra web: {query[:80]}")
                        text, used = research_fn(query)
                        researched += 1
                        llm_calls += max(0, int(used or 0))
                        result = (text or "").strip() or "(không tìm được nguồn phù hợp)"
                    except ValueError as exc:
                        result = f"BỊ CHẶN: {exc}"
                    except Exception as exc:          # network, research deps missing...: never fatal
                        result = f"LỖI: research thất bại ({type(exc).__name__}: {exc})"
                    scratch.add(turns, header, result)
                    trace.append(header)
                    ran += 1
                    continue
                progress(f"Công cụ: {header}")
                tests_run += call.get("tool") in {"run_tests", "run"}
                result, read_path = run_tool(root, call, settings, budget, focus)
                scratch.add(turns, header, result)
                trace.append(header)
                ran += 1
                if read_path and read_path not in shown:
                    shown.append(read_path)
            if not ran:          # only repeats or nothing allowed: another turn would see nothing new
                break
        return {"proposal": step.model_dump(exclude={"tool_calls"}), "model_key": key,
                "proposal_model": TRACKER.last_model, "tool_calls": budget.used,
                "llm_calls": llm_calls, "context": context, "context_files": shown, "explore_log": trace}

    def validate(state: CodeState) -> dict:
        proposal = state.get("proposal") or {}
        edits = proposal.get("edits") or []
        if not edits:
            question = str(proposal.get("question") or "").strip() or choice_question(proposal.get("analysis") or "")
            if question:          # asking BEFORE editing (e.g. which 3D approach): a question, not a failure
                return {"next_action": "ask", "pending_question": question[:900], "need_repair": False}
            if state.get("plan_index", -1) >= 0 and not proposal.get("need_files"):
                # the step was already covered by an earlier one: nothing to change is a result, not a failure
                return {"step_noop": (proposal.get("analysis") or "không cần sửa gì")[:200], "need_repair": False}
            reason = proposal.get("analysis") or "Gemini không đề xuất chỉnh sửa nào."
            if proposal.get("need_files"):
                reason += f" (vẫn muốn đọc thêm: {', '.join(proposal['need_files'][:4])})"
            return {"error": f"Không có chỉnh sửa để áp dụng. {reason}"}
        root = Path(state["project_root"])
        plan_text = "\n".join([state.get("base_request", ""), state.get("request", ""),
                                *[str(p) for p in proposal.get("plan") or []]])
        changes, errors, warnings = build_changes(root, edits, allow_shrink=wants_shrink(state.get("base_request", "")),
                                                  lite=_is_lite(state.get("proposal_model") or ""), plan_text=plan_text)
        if errors:
            feedback = "Patch bị Python từ chối:\n" + "\n".join(f"- {e}" for e in errors)
            involved = [normalize_rel(e.get("path", "")) for e in edits if e.get("path")]
            update = {"need_repair": True, "feedback": feedback, "last_errors": errors, "changes": [],
                      "read_next": list(dict.fromkeys(involved))[:6]}
            note_failure(state, update, "\n".join(errors))
            return update
        settings = _settings(state)
        budget = ToolBudget(settings.max_tool_calls, state.get("tool_calls", 0))
        if budget.try_spend():
            dirty = git_dirty_paths(root) or set()
            for change in changes:
                if change["action"] == "modify" and change["path"] in dirty:
                    warnings.append(f"{change['path']} đang có thay đổi chưa commit trong git.")
        checks = (plan_checks(root, [c["path"] for c in changes], settings.python_path)
                  if settings.auto_run_tests else [])
        wanted = proposal.get("commands") or state.get("retry_commands") or []
        planned = classify_all(wanted, root) if settings.auto_run_tests else []
        if settings.auto_run_tests:     # the changed game/server is started once: "compiles" is not "runs"
            planned += auto_smoke(root, [c["path"] for c in changes], planned)
            check = current_step(state).get("check", "")
            if check and check not in wanted:          # the plan's own check for this step, when it runs unasked
                planned += [c for c in classify_all([check], root) if c.tier == AUTO]
        commands = to_dicts(planned)
        return {"changes": changes, "diff_text": "\n".join(c["diff"] for c in changes),
                "warnings": warnings, "checks_plan": checks, "commands_plan": commands, "need_repair": False,
                "last_errors": [], "tool_calls": budget.used}

    def approval(state: CodeState) -> dict:
        settings = _settings(state)
        if settings.approval_mode == "auto":
            return {"approved": True, "auto_applied": False}
        if state.get("plan_index", -1) >= 0 and (state.get("plan") or {}).get("auto"):
            progress(f"Áp dụng bước {state['plan_index'] + 1} trên nhánh {state['plan'].get('branch')}…")
            scope = [*state.get("approved_scope", []), *[c["path"] for c in state.get("changes") or []]]
            return {"approved": True, "auto_applied": False, "approved_scope": list(dict.fromkeys(scope))}
        blocker = auto_repair_blocker(state, settings)
        if not blocker:            # deterministic (no LLM): replaying this node on resume decides the same
            progress("Tự áp dụng bản sửa lỗi (chỉ trong các file bạn đã duyệt)…")
            return {"approved": True, "auto_applied": True}
        page = render_approval_prompt(state)
        if state.get("repair_attempts") and state.get("approved_scope") and settings.auto_repair:
            page = f"(Lần sửa lỗi này cần bạn duyệt: {blocker}.)\n" + page
        for _ in range(MAX_DIFF_VIEWS + 1):
            verdict, number = parse_approval(interrupt(page))
            if verdict == "yes":
                scope = [*state.get("approved_scope", []), *[c["path"] for c in state.get("changes") or []]]
                return {"approved": True, "auto_applied": False, "approved_scope": list(dict.fromkeys(scope))}
            if verdict == "diff":
                page = render_diff_page(state, number)
                continue
            break
        return {"approved": False, "cancelled": True}

    def continue_with(state, update: dict, goal: str, read: list[str]) -> None:
        next_round = state.get("round", 1) + 1
        update.update({"next_action": "continue", "round": next_round, "repair_attempts": 0, "feedback": "",
                       "read_next": read[:4], "round_goal": goal[:400], **ROUND_RESET})
        update["request"] = _follow_up_request({**state, **update}, goal)

    def plan_next(state: CodeState, settings: CodeSettings, budget: ToolBudget, update: dict) -> None:
        """Decide the next step after a successful patch. Python first; one LLM review only when needed."""
        if state.get("round", 1) >= settings.max_rounds or state.get("passes", 0) >= _pass_cap(settings):
            return
        root = Path(state["project_root"])
        proposal = state.get("proposal") or {}
        remaining = [r.strip() for r in proposal.get("remaining") or [] if str(r).strip()]
        question = str(proposal.get("question") or "").strip()
        if remaining:          # the model already said what is left: no review call needed
            goal = "; ".join(remaining[:3])
            continue_with(state, update, goal, extract_paths(root, goal))
            return
        if question:
            update.update({"next_action": "ask", "pending_question": question[:600]})
            return
        findings = unregistered(root, state.get("changes") or [])
        update["findings"] = findings
        if not findings:
            return
        llm_calls = update.get("llm_calls", state.get("llm_calls", 0))
        if llm_calls >= settings.max_llm_calls or not budget.try_spend():
            return
        files = files_in_notes(findings, root)
        symbols = [s for c in state.get("changes") or [] for s in [*c.get("added_symbols", []), *c.get("siblings", [])[:6]]]
        review_context, _ = read_more(root, files, 8000, budget, [s.casefold() for s in symbols])
        checks = "\n".join(f"[{'bỏ qua' if c.get('skipped') else ('OK' if c['ok'] else 'LỖI')}] {c['cmd']}"
                           for c in update.get("check_results", [])) or "(không chạy kiểm tra)"
        summary = (proposal.get("analysis") or "")[:300]
        prompt = build_review_prompt(state["base_request"], summary, state.get("diff_text", "")[:5000], checks,
                                     review_context, findings)
        update["llm_calls"] = llm_calls + 1
        progress("Rà soát patch (Python thấy symbol chưa đăng ký)…")
        try:
            result = ask_model("code", Review, prompt)
        except Exception as exc:  # review is optional: never fatal
            update["notes"] = [*update.get("notes", state.get("notes", [])), f"Bỏ qua bước rà soát ({type(exc).__name__})."]
            return
        update["summary_log"][-1]["summary"] = (result.summary or summary or "đã áp dụng patch")[:200]
        read = [r for r in result.read if r][:4] or files
        if result.status == "continue" and result.next_task.strip():
            continue_with(state, update, result.next_task.strip(), read)
        elif result.status == "ask" and result.question.strip():
            update.update({"next_action": "ask", "pending_question": result.question.strip()[:600], "read_next": read})
        else:
            update["findings"] = []          # the model judged them intentional

    def execute(state: CodeState) -> dict:
        settings = _settings(state)
        root = Path(state["project_root"])
        budget = ToolBudget(settings.max_tool_calls, state.get("tool_calls", 0))
        if not budget.try_spend():
            return {"error": f"Vượt giới hạn max_tool_calls={settings.max_tool_calls} trước khi áp dụng patch; chưa sửa file nào."}
        progress("Áp dụng patch…")
        backups = backup_root or data_dir() / "code-agent" / "backups"
        note = state.get("base_request") or state.get("request", "")
        group = state.get("group_id") or ""
        result = apply_changes(root, state["changes"], backups, note=note, group=group)
        if not result.ok:
            return {"error": result.error, "tool_calls": budget.used}
        if state.get("new_project"):
            try:
                add_workspace_root(root)
            except OSError as exc:
                progress(f"Không lưu được workspace mới: {exc}")
        group = group or (Path(result.backup_dir).name if result.backup_dir else "")
        log = [*state.get("summary_log", []), {
            "round": state.get("round", 1), "files": [i["path"] for i in result.applied],
            "summary": ((state.get("proposal") or {}).get("analysis") or "đã áp dụng patch")[:200]}]
        applied_all = merge_applied(state.get("applied_all", []), result.applied)
        step_files = list(dict.fromkeys([*state.get("step_files", []), *(i["path"] for i in result.applied)]))
        update = {"applied_all": applied_all, "tool_calls": budget.used, "summary_log": log, "group_id": group,
                  "step_files": step_files,
                  "touched": list(dict.fromkeys([*state.get("touched", []), *(a["path"] for a in applied_all)])),
                  "backup_dirs": [*state.get("backup_dirs", []), *([result.backup_dir] if result.backup_dir else [])],
                  "approved": False, "auto_applied": False, "check_results": [], "need_repair": False,
                  "next_action": "", "findings": []}
        if state.get("auto_applied"):
            update["auto_repairs"] = [*state.get("auto_repairs", []), {
                "by": f"Gemini (lần sửa {state.get('repair_attempts', 0)})", "group": group,
                "files": [i["path"] for i in result.applied],
                "added": sum(i["added"] for i in result.applied), "removed": sum(i["removed"] for i in result.applied),
                "diff": state.get("diff_text", "")}]
        if settings.auto_run_tests:
            changed = [i["path"] for i in result.applied]
            plan = state.get("checks_plan") or plan_checks(root, changed, settings.python_path)
            checks = run_checks(root, plan, settings.command_timeout, budget, settings.python_path, changed=changed)
            if any(not c["ok"] for c in checks) and settings.auto_repair:
                checks = fix_lint(state, settings, root, budget, update, plan, checks, changed, backups, note)
            stale = stale_references(root, state.get("changes") or [])
            if stale:
                checks = [*checks, stale]
            update["check_results"] = checks
            update["tool_calls"] = budget.used
            if any(not c["ok"] for c in checks):
                failures = summarize_failures(checks)
                locations = error_locations(root, failures)
                note_failure(state, update, failures)
                update.update({"need_repair": True, "feedback": "Kiểm tra thất bại sau khi áp dụng patch:\n" + failures,
                               "last_errors": ["Kiểm tra thất bại"],
                               "focus_lines": {rel: sorted(lines) for rel, lines in locations.items()},
                               "read_next": list(locations)[:6]})
                return update
        commands = from_dicts(state.get("commands_plan") or [])
        if any(c.tier == ASK for c in commands) and settings.approval_mode != "auto":
            update["commands_wait"] = True       # the `commands` node asks first (interrupt), then runs them
            return update
        finish_commands(state, settings, budget, update, commands, allowed=set())
        return update

    def fix_lint(state, settings: CodeSettings, root: Path, budget: ToolBudget, update: dict, plan, checks,
                 changed: list[str], backups: Path, note: str) -> list[dict]:
        """Lint failures: `ruff/eslint --fix` on the patch's own files, applied with backup, then check again.
        0 Gemini requests; a remaining failure goes to the normal repair with fewer errors to fix."""
        py = project_python(root, settings.python_path)
        fixed, labels = lint_fixes(root, plan, checks, py, settings.command_timeout, budget, display_command,
                                   _clean_env())
        if not fixed:
            return checks
        edits = [{"path": rel, "action": "replace", "content": text} for rel, text in fixed.items()]
        changes, errors, _ = build_changes(root, edits, allow_shrink=True)
        if errors or not changes:
            update["notes"] = [*update.get("notes", state.get("notes", [])),
                               "Không áp dụng được kết quả " + ", ".join(labels) + ": " + "; ".join(errors)[:200]]
            return checks
        result = apply_changes(root, changes, backups, note=note, group=update.get("group_id", ""))
        if not result.ok:
            return checks
        update["applied_all"] = merge_applied(update["applied_all"], result.applied)
        update["step_files"] = list(dict.fromkeys([*update.get("step_files", []), *(i["path"] for i in result.applied)]))
        update["backup_dirs"] = [*update["backup_dirs"], *([result.backup_dir] if result.backup_dir else [])]
        update["auto_repairs"] = [*update.get("auto_repairs", state.get("auto_repairs", [])), {
            "by": ", ".join(labels), "group": update.get("group_id", ""), "files": [i["path"] for i in result.applied],
            "added": sum(i["added"] for i in result.applied), "removed": sum(i["removed"] for i in result.applied),
            "diff": "\n".join(c["diff"] for c in changes)}]
        progress("Kiểm tra lại sau khi tự sửa lỗi lint…")
        return run_checks(root, plan, settings.command_timeout, budget, settings.python_path, changed=changed)

    def finish_commands(state, settings: CodeSettings, budget: ToolBudget, update: dict, commands,
                        allowed: set[int]) -> None:
        """Run the commands of this round (ASK ones only when the user allowed that one, numbered 1.. among
        the ASK commands), then repair or plan the next step."""
        root = Path(state["project_root"])
        results = []
        not_installed = False            # an install was skipped/failed: a smoke run may then miss a library
        ask_number = 0
        for command in commands:
            if command.tier == ASK:
                ask_number += 1
            if command.tier == ASK and ask_number not in allowed:
                not_installed = not_installed or command.kind in {"venv", "install", "npm"}
                note = ("approval_mode=auto: không tự chạy lệnh cần hỏi" if settings.approval_mode == "auto"
                        else "bạn chọn bỏ qua")
                results.append({"cmd": command.text, "ok": True, "skipped": True, "output": f"Bỏ qua: {note}",
                                "seconds": 0.0, "kind": command.kind})
                continue
            if command.tier == DENY:
                results.append(run_command(command, root, settings.command_timeout))
                continue
            if not budget.try_spend():
                results.append({"cmd": command.text, "ok": True, "skipped": True,
                                "output": "Bỏ qua: đạt giới hạn tool calls.", "seconds": 0.0, "kind": command.kind})
                break
            progress(f"Chạy: {command.text}")
            result = run_command(command, root, settings.command_timeout, settings.python_path)
            if command.kind in {"venv", "install", "npm"} and (not result["ok"] or result.get("skipped")):
                not_installed = True
            if (not result["ok"] and not_installed and command.kind == "smoke"
                    and not re.search(r"SyntaxError|IndentationError|NameError|TypeError|AttributeError", result["output"])):
                result.update(ok=True, skipped=True,
                              note="chưa chạy được vì thư viện chưa được cài (lệnh cài đã bị bỏ qua hoặc lỗi)")
            results.append(result)
        update["command_results"] = [*state.get("command_results", []), *results]
        update["tool_calls"] = budget.used
        update["commands_wait"] = False
        failed = [r for r in results if not r["ok"]]
        if failed:
            failures = summarize_failures(failed)
            locations = error_locations(root, failures)
            retry = [c.text for c in commands if c.tier == AUTO]
            note_failure(state, update, failures)
            update.update({"need_repair": True, "feedback": "Chạy lệnh thất bại sau khi áp dụng patch:\n" + failures,
                           "last_errors": ["Chạy lệnh thất bại"], "retry_commands": retry,
                           "focus_lines": {rel: sorted(lines) for rel, lines in locations.items()},
                           "read_next": list(locations)[:6]})
            return
        update["retry_commands"] = []
        plan_next(state, settings, budget, update)
        update["tool_calls"] = budget.used

    def commands_node(state: CodeState) -> dict:
        """Ask once for the commands that need permission, then run the whole list. No LLM before interrupt()."""
        settings = _settings(state)
        commands = from_dicts(state.get("commands_plan") or [])
        answer = str(interrupt(render_command_question(commands, state.get("project_root", "")))).strip()
        allowed = parse_command_answer(answer, sum(1 for c in commands if c.tier == ASK))
        budget = ToolBudget(settings.max_tool_calls, state.get("tool_calls", 0))
        update: dict = {}
        finish_commands(state, settings, budget, update, commands, allowed)
        return update

    def ask(state: CodeState) -> dict:
        question = state.get("pending_question", "")
        answer = str(interrupt(f"CODE AGENT hỏi bạn:\n{question}\n\n"
                               "Trả lời bằng chữ để tiếp tục · gõ `dừng` để kết thúc tại đây (phần đã làm vẫn giữ).")).strip()
        if not answer or answer.casefold() in STOP_WORDS:
            return {"stopped": True, "next_action": ""}
        update = {"round": state.get("round", 1) + 1, "repair_attempts": 0, "feedback": "", "next_action": "",
                  "round_goal": f"Trả lời câu hỏi của agent: {answer[:300]}", **ROUND_RESET}
        update["request"] = _follow_up_request({**state, **update}, "Hãy hoàn thành phần còn lại dựa trên câu trả lời.",
                                               extra=f"[Agent hỏi] {question}\n[Người dùng trả lời] {answer}")
        return update

    def report(state: CodeState) -> dict:
        root = state.get("project_root")
        update: dict = {"done": True}
        applied = state.get("applied_all") or []
        plan = dict(state.get("plan") or {})
        header = ""
        if plan.get("steps") and not plan.get("started"):          # cancelled or failed before any step ran
            if state.get("cancelled") and not state.get("error"):
                update["messages"] = [AIMessage(content="Đã huỷ kế hoạch, chưa sửa file nào.", name="code")]
                return update
        elif plan.get("steps"):
            index = state.get("plan_index", -1)
            if index >= 0 and plan["steps"][index]["status"] != plans.DONE:
                step = dict(plan["steps"][index])
                failed = state.get("error") or state.get("need_repair") or state.get("stalled") or not _checks_ok(state)
                step["status"] = plans.FAILED if failed else plans.PENDING
                step["summary"] = str(state.get("error") or ("kiểm tra chưa đạt" if failed else "dừng giữa chừng"))[:160]
                plan["steps"] = [*plan["steps"][:index], step, *plan["steps"][index + 1:]]
                plan["requests"] = plan.get("requests", 0) + state.get("llm_calls", 0)
                plans.save_plan(plan)
                update["plan"] = plan
            header = plans.render_progress(plan)
            if not applied and not state.get("error"):
                update["messages"] = [AIMessage(content=header, name="code")]
                if root and Path(root).is_dir():
                    update["active_project_root"] = root
                return update
        succeeded = (applied and not state.get("error") and not state.get("need_repair")
                     and not state.get("cancelled") and _checks_ok(state))
        if root and succeeded and not plan.get("steps") and not state.get("new_project") \
                and (state.get("settings") or {}).get("learn_skills", True):
            path = save_recipe(Path(root), state.get("base_request", ""), state.get("kind", ""),
                               [a["path"] for a in applied],
                               [display_command(c) for c in state.get("checks_plan") or []],
                               state.get("summary_log") or [], files_in_notes(state.get("findings") or [], Path(root)))
            if path:
                update["learned"] = Path(path).relative_to(Path(root)).as_posix()
        stat = git_stat(Path(root), [a["path"] for a in applied]) if root else None
        body = render_report({**state, **update}, stat)
        update["messages"] = [AIMessage(content=f"{header}\n\n{body}" if header else body, name="code")]
        if root and Path(root).is_dir():
            update["active_project_root"] = root
        return update

    # ---- plan mode (plan.py) ---------------------------------------------------------------------
    def plan_admin(state: CodeState) -> dict:
        """`/code plan` (show) · `/code plan huỷ` · `/code plan bỏ qua`: 0 requests."""
        root = state["project_root"]
        plan, cmd = plans.load_plan(root), state.get("plan_cmd")
        if plan is None:
            text = f"Dự án `{Path(root).name}` không có kế hoạch nào đang làm. Tạo bằng `/code plan <yêu cầu>`."
        elif cmd == "cancel":
            plans.archive_plan(root)
            text = "Đã huỷ kế hoạch. Code đã sửa" + (f" và các commit trên nhánh `{plan['branch']}`"
                                                    if plan.get("auto") and plan.get("branch") else "") + " vẫn giữ nguyên."
        elif cmd == "skip" and plans.next_index(plan) != -1:
            index = plans.next_index(plan)
            plan["steps"][index]["status"] = plans.SKIPPED
            plans.save_plan(plan)
            text = f"Đã bỏ qua bước {index + 1}.\n\n" + plans.render_progress(plan)
        else:
            text = plans.render_progress(plan)
        return {"done": True, "messages": [AIMessage(content=text, name="code")], "active_project_root": root}

    def plan_make(state: CodeState) -> dict:
        """The only request of the planning phase (one more per change the user asks for)."""
        settings = _settings(state)
        llm_calls = state.get("llm_calls", 0)
        if llm_calls >= settings.max_llm_calls:
            return {"error": f"Đã dùng hết max_llm_calls={settings.max_llm_calls} khi lập kế hoạch."}
        progress("Sửa kế hoạch theo góp ý…" if state.get("plan_feedback") else "Lập kế hoạch…")
        prompt = plans.plan_prompt(state["base_request"], state.get("context", ""), state.get("plan_feedback", ""),
                                   state.get("plan") or None)
        llm_calls += 1
        try:
            draft = ask_model("code_strong", plans.PlanDraft, prompt)
        except OutputTruncated as exc:
            return {"error": f"Kế hoạch bị cắt giữa chừng ({exc}); thử yêu cầu nhỏ hơn.", "llm_calls": llm_calls}
        except RuntimeError as exc:
            return {"error": f"Gemini không khả dụng: {exc}", "llm_calls": llm_calls}
        except Exception as exc:
            return {"error": f"Không nhận được kế hoạch hợp lệ ({type(exc).__name__}: {exc})", "llm_calls": llm_calls}
        plan = plans.new_plan(state["project_root"], state["base_request"], draft, bool(state.get("new_project")))
        if not plan["steps"]:
            why = (draft.question or draft.summary or "").strip()
            return {"error": "Không lập được kế hoạch" + (f": {why}" if why else "") +
                             ". Gõ lại `/code plan` với yêu cầu cụ thể hơn.", "llm_calls": llm_calls}
        plan["requests"] = llm_calls
        plans.git_setup(plan, settings)
        return {"plan": plan, "llm_calls": llm_calls, "plan_feedback": ""}

    def plan_approval(state: CodeState) -> dict:
        """Deterministic (no LLM before interrupt): resuming replays only this page and the stored plan."""
        revisions = state.get("plan_revisions", 0)
        verdict, feedback = plans.parse_answer(interrupt(plans.render_page(state["plan"], revisions)))
        if verdict == "yes":
            return {"plan_cmd": "begin"}
        if verdict == "revise" and revisions < plans.MAX_REVISIONS:
            return {"plan_cmd": "revise", "plan_feedback": feedback, "plan_revisions": revisions + 1}
        if verdict == "revise":
            return {"plan_cmd": "", "error": f"Đã sửa kế hoạch {plans.MAX_REVISIONS} lần; gõ lại `/code plan` với "
                                             "yêu cầu đầy đủ hơn."}
        return {"plan_cmd": "", "cancelled": True}

    def plan_begin(state: CodeState) -> dict:
        plan = dict(state["plan"])
        notes = list(state.get("notes", []))
        if plan.get("auto"):
            why = plans.start_branch(plan)
            if why:
                notes.append(f"Không tạo được nhánh {plan['branch']} ({why}): mỗi bước sẽ hỏi duyệt.")
                plan.update(auto=False, branch="", git_note=notes[-1])
            else:
                progress(f"Chuyển sang nhánh {plan['branch']}…")
        plan["started"] = True
        plans.save_plan(plan)
        return {"plan": plan, "plan_cmd": "", "notes": notes}

    def plan_step(state: CodeState) -> dict:
        """Start the first unfinished step as a fresh task (Python only)."""
        plan = dict(state.get("plan") or {})
        index = plans.next_index(plan)
        if index == -1:
            return {"plan": plan, "plan_index": -1, "plan_cmd": ""}
        if state.get("plan_cmd") == "resume" and plan.get("auto") and plan.get("branch"):
            why = plans.start_branch(plan)          # the user may have switched branches since
            if why:
                return {"plan_cmd": "", "plan_index": -1, "error": f"Không chuyển được sang nhánh `{plan['branch']}` "
                        f"({why}). Tự chuyển bằng `/git branch {plan['branch']}` rồi `/code tiếp`."}
        step = plan["steps"][index]
        root = Path(state["project_root"])
        request = plans.step_request(plan, index)
        progress(f"Bước {index + 1}/{len(plan['steps'])}: {step['title']}")
        return {**STEP_RESET, "plan": plan, "plan_index": index, "plan_cmd": "", "request": request,
                "base_request": request, "round_goal": step["title"][:400],
                "kind": classify_request(f"{step['title']} {step.get('detail', '')}"),
                "read_next": [f for f in step.get("files") or [] if (root / f).is_file()][:4],
                "step_log_start": len(state.get("summary_log") or [])}

    def plan_done(state: CodeState) -> dict:
        """Tick the step, commit its files on the hub branch, save; 0 requests."""
        settings = _settings(state)
        plan = dict(state["plan"])
        index = state["plan_index"]
        step = dict(plan["steps"][index])
        notes = list(state.get("notes", []))
        entries = (state.get("summary_log") or [])[state.get("step_log_start", 0):]
        step["summary"] = ("; ".join(e["summary"] for e in entries) or state.get("step_noop") or "đã làm")[:200]
        files = state.get("step_files") or []
        if plan.get("auto") and plan.get("branch") and settings.plan_commits and files:
            commit, why = plans.commit_step(state["project_root"], files, step["title"])
            step["commit"] = commit
            if why:
                notes.append(f"Bước {index + 1}: không commit được ({why}); thay đổi vẫn nằm trong thư mục.")
        step.update(status=plans.DONE, requests=state.get("llm_calls", 0))
        plan["steps"] = [*plan["steps"][:index], step, *plan["steps"][index + 1:]]
        plan["requests"] = plan.get("requests", 0) + state.get("llm_calls", 0)
        plans.save_plan(plan)
        progress(f"Xong bước {index + 1}/{len(plan['steps'])}" + (f" · commit {step['commit']}" if step["commit"] else ""))
        return {"plan": plan, "plan_index": -1 if plans.next_index(plan) == -1 else index, "notes": notes,
                "step_noop": ""}

    # ---- routing -------------------------------------------------------------------------------
    def can_repair(state) -> bool:
        settings = _settings(state)
        return (not state.get("stalled")
                and state.get("repair_attempts", 0) < settings.max_repair_attempts
                and state.get("passes", 0) < _pass_cap(settings)
                and state.get("llm_calls", 0) < settings.max_llm_calls)

    def after_entry(state):
        return END if state.get("done") else "resolve"

    def after_resolve(state):
        if state.get("error"):
            return "report"
        if state.get("plan_cmd") in {"show", "cancel", "skip"}:
            return "plan_admin"
        return "plan_step" if state.get("plan_cmd") == "resume" else "gather"

    def after_gather(state):
        return "plan_make" if state.get("plan_cmd") == "new" else "propose"

    def after_plan_make(state):
        return "report" if state.get("error") else "plan_approval"

    def after_plan_approval(state):
        return {"begin": "plan_begin", "revise": "plan_make"}.get(state.get("plan_cmd"), "report")

    def after_plan_step(state):
        return "gather" if state.get("plan_index", -1) >= 0 and not state.get("error") else "report"

    def after_plan_done(state):
        return "plan_step" if state.get("plan_index", -1) >= 0 else "report"

    def finished(state):
        """A round that needs nothing more: the end of the task, or of the current plan step."""
        return "plan_done" if state.get("plan_index", -1) >= 0 else "report"

    def after_propose(state):
        return "report" if state.get("error") else "validate"

    def after_validate(state):
        if state.get("error"):
            return "report"
        if state.get("next_action") == "ask":
            return "ask"
        if state.get("step_noop"):
            return "plan_done"
        if state.get("need_repair"):
            return "gather" if can_repair(state) else "report"
        return "approval"

    def after_approval(state):
        return "execute" if state.get("approved") else "report"

    def after_execute(state):
        if state.get("error"):
            return "report"
        if state.get("commands_wait"):
            return "commands"
        if state.get("need_repair"):
            return "gather" if can_repair(state) else "report"
        if state.get("next_action") == "continue":
            return "gather"
        if state.get("next_action") == "ask":
            return "ask"
        return finished(state)

    def after_ask(state):
        return "report" if state.get("stopped") else "gather"

    g = StateGraph(CodeState)
    for name, fn in (("entry", entry), ("resolve", resolve), ("gather", gather), ("propose", propose),
                     ("validate", validate), ("approval", approval), ("execute", execute), ("ask", ask),
                     ("commands", commands_node), ("report", report), ("plan_admin", plan_admin),
                     ("plan_make", plan_make), ("plan_approval", plan_approval), ("plan_begin", plan_begin),
                     ("plan_step", plan_step), ("plan_done", plan_done)):
        g.add_node(name, fn)
    g.add_edge(START, "entry")
    g.add_conditional_edges("entry", after_entry, {END: END, "resolve": "resolve"})
    g.add_conditional_edges("resolve", after_resolve, {"report": "report", "gather": "gather",
                                                       "plan_admin": "plan_admin", "plan_step": "plan_step"})
    g.add_conditional_edges("gather", after_gather, {"plan_make": "plan_make", "propose": "propose"})
    g.add_edge("plan_admin", END)
    g.add_conditional_edges("plan_make", after_plan_make, {"report": "report", "plan_approval": "plan_approval"})
    g.add_conditional_edges("plan_approval", after_plan_approval, {"plan_begin": "plan_begin", "plan_make": "plan_make",
                                                                   "report": "report"})
    g.add_edge("plan_begin", "plan_step")
    g.add_conditional_edges("plan_step", after_plan_step, {"gather": "gather", "report": "report"})
    g.add_conditional_edges("plan_done", after_plan_done, {"plan_step": "plan_step", "report": "report"})
    g.add_conditional_edges("propose", after_propose, {"report": "report", "validate": "validate"})
    g.add_conditional_edges("validate", after_validate, {"report": "report", "gather": "gather", "approval": "approval",
                                                         "ask": "ask", "plan_done": "plan_done"})
    g.add_conditional_edges("approval", after_approval, {"execute": "execute", "report": "report"})
    g.add_conditional_edges("execute", after_execute, {"report": "report", "gather": "gather", "ask": "ask",
                                                       "commands": "commands", "plan_done": "plan_done"})
    g.add_conditional_edges("commands", after_execute, {"report": "report", "gather": "gather", "ask": "ask",
                                                        "commands": "commands", "plan_done": "plan_done"})
    g.add_conditional_edges("ask", after_ask, {"report": "report", "gather": "gather"})
    g.add_edge("report", END)
    # As a hub node the parent graph's checkpointer is used; standalone runs (evals) pass their own.
    return g.compile(checkpointer=checkpointer)
