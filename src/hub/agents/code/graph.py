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
from .explore import error_locations, files_in_notes, find_recipes, focus_terms, save_recipe, unregistered
from .newproject import NewProject, check_new_root, desktop_dir, detect_new_project, unique_target
from .loop import (MAX_RESEARCH, MAX_TEST_RUNS, RESEARCH_COST, Scratchpad, call_signature, check_research_query,
                   default_researcher, describe_call, normalize_calls, research_query, run_tool)
from .prompts import AgentStep, Review, build_prompt, build_review_prompt
from .report import parse_approval, render_approval_prompt, render_diff_page, render_report
from .security import in_workspace, normalize_rel
from .settings import CodeSettings, handle_config_command, load_settings_checked
from .state import CodeState
from .tools import (ToolBudget, apply_changes, build_changes, build_context, classify_request, display_command,
                    extract_paths, git_dirty_paths, git_stat, plan_checks, read_more, run_checks, stale_references, wants_shrink,
                    summarize_failures)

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
}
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
        return {**RESET, "request": text, "base_request": text, "kind": classify_request(text),
                "settings": asdict(settings), "notes": warnings}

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
            new = detect_new_project(state["request"], discover_projects())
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
            if empty and not nudge and llm_calls < settings.max_llm_calls:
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
            return {"need_repair": True, "feedback": feedback, "last_errors": errors, "changes": [],
                    "read_next": list(dict.fromkeys(involved))[:6]}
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
        commands = to_dicts(planned)
        return {"changes": changes, "diff_text": "\n".join(c["diff"] for c in changes),
                "warnings": warnings, "checks_plan": checks, "commands_plan": commands, "need_repair": False,
                "last_errors": [], "tool_calls": budget.used}

    def approval(state: CodeState) -> dict:
        if _settings(state).approval_mode == "auto":
            return {"approved": True}
        page = render_approval_prompt(state)
        for _ in range(MAX_DIFF_VIEWS + 1):
            verdict, number = parse_approval(interrupt(page))
            if verdict == "yes":
                return {"approved": True}
            if verdict == "diff":
                page = render_diff_page(state, number)
                continue
            break
        return {"approved": False, "cancelled": True}

    def continue_with(state, update: dict, goal: str, read: list[str]) -> None:
        next_round = state.get("round", 1) + 1
        update.update({"next_action": "continue", "round": next_round, "repair_attempts": 0, "feedback": "",
                       "read_next": read[:4], "round_goal": goal[:400]})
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
        result = apply_changes(root, state["changes"], backup_root or data_dir() / "code-agent" / "backups",
                               note=state.get("base_request") or state.get("request", ""))
        if not result.ok:
            return {"error": result.error, "tool_calls": budget.used}
        if state.get("new_project"):
            try:
                add_workspace_root(root)
            except OSError as exc:
                progress(f"Không lưu được workspace mới: {exc}")
        merged = {a["path"]: dict(a) for a in state.get("applied_all", [])}
        for item in result.applied:
            if item["path"] in merged:  # created earlier in this run, edited again: still "create"
                merged[item["path"]]["added"] += item["added"]
                merged[item["path"]]["removed"] += item["removed"]
            else:
                merged[item["path"]] = item
        log = [*state.get("summary_log", []), {
            "round": state.get("round", 1), "files": [i["path"] for i in result.applied],
            "summary": ((state.get("proposal") or {}).get("analysis") or "đã áp dụng patch")[:200]}]
        update = {"applied_all": list(merged.values()), "tool_calls": budget.used, "summary_log": log,
                  "touched": list(dict.fromkeys([*state.get("touched", []), *merged])),
                  "backup_dirs": [*state.get("backup_dirs", []), *([result.backup_dir] if result.backup_dir else [])],
                  "approved": False, "check_results": [], "need_repair": False, "next_action": "", "findings": []}
        if settings.auto_run_tests:
            changed = [i["path"] for i in result.applied]
            checks = run_checks(root, state.get("checks_plan") or plan_checks(root, changed, settings.python_path),
                                settings.command_timeout, budget, settings.python_path, changed=changed)
            stale = stale_references(root, state.get("changes") or [])
            if stale:
                checks = [*checks, stale]
            update["check_results"] = checks
            update["tool_calls"] = budget.used
            if any(not c["ok"] for c in checks):
                failures = summarize_failures(checks)
                locations = error_locations(root, failures)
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
                  "round_goal": f"Trả lời câu hỏi của agent: {answer[:300]}"}
        update["request"] = _follow_up_request({**state, **update}, "Hãy hoàn thành phần còn lại dựa trên câu trả lời.",
                                               extra=f"[Agent hỏi] {question}\n[Người dùng trả lời] {answer}")
        return update

    def report(state: CodeState) -> dict:
        root = state.get("project_root")
        update: dict = {"done": True}
        applied = state.get("applied_all") or []
        succeeded = (applied and not state.get("error") and not state.get("need_repair")
                     and not state.get("cancelled") and _checks_ok(state))
        if root and succeeded and not state.get("new_project") and (state.get("settings") or {}).get("learn_skills", True):
            path = save_recipe(Path(root), state.get("base_request", ""), state.get("kind", ""),
                               [a["path"] for a in applied],
                               [display_command(c) for c in state.get("checks_plan") or []],
                               state.get("summary_log") or [], files_in_notes(state.get("findings") or [], Path(root)))
            if path:
                update["learned"] = Path(path).relative_to(Path(root)).as_posix()
        stat = git_stat(Path(root), [a["path"] for a in applied]) if root else None
        update["messages"] = [AIMessage(content=render_report({**state, **update}, stat), name="code")]
        if root and Path(root).is_dir():
            update["active_project_root"] = root
        return update

    # ---- routing -------------------------------------------------------------------------------
    def can_repair(state) -> bool:
        settings = _settings(state)
        return (state.get("repair_attempts", 0) < settings.max_repair_attempts
                and state.get("passes", 0) < _pass_cap(settings)
                and state.get("llm_calls", 0) < settings.max_llm_calls)

    def after_entry(state):
        return END if state.get("done") else "resolve"

    def after_resolve(state):
        return "report" if state.get("error") else "gather"

    def after_propose(state):
        return "report" if state.get("error") else "validate"

    def after_validate(state):
        if state.get("error"):
            return "report"
        if state.get("next_action") == "ask":
            return "ask"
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
        return "report"

    def after_ask(state):
        return "report" if state.get("stopped") else "gather"

    g = StateGraph(CodeState)
    for name, fn in (("entry", entry), ("resolve", resolve), ("gather", gather), ("propose", propose),
                     ("validate", validate), ("approval", approval), ("execute", execute), ("ask", ask),
                     ("commands", commands_node), ("report", report)):
        g.add_node(name, fn)
    g.add_edge(START, "entry")
    g.add_conditional_edges("entry", after_entry, {END: END, "resolve": "resolve"})
    g.add_conditional_edges("resolve", after_resolve, {"report": "report", "gather": "gather"})
    g.add_edge("gather", "propose")
    g.add_conditional_edges("propose", after_propose, {"report": "report", "validate": "validate"})
    g.add_conditional_edges("validate", after_validate, {"report": "report", "gather": "gather", "approval": "approval",
                                                         "ask": "ask"})
    g.add_conditional_edges("approval", after_approval, {"execute": "execute", "report": "report"})
    g.add_conditional_edges("execute", after_execute, {"report": "report", "gather": "gather", "ask": "ask",
                                                       "commands": "commands"})
    g.add_conditional_edges("commands", after_execute, {"report": "report", "gather": "gather", "ask": "ask",
                                                        "commands": "commands"})
    g.add_conditional_edges("ask", after_ask, {"report": "report", "gather": "gather"})
    g.add_edge("report", END)
    # As a hub node the parent graph's checkpointer is used; standalone runs (evals) pass their own.
    return g.compile(checkpointer=checkpointer)
