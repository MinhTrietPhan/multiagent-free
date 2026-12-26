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
import time
from contextlib import nullcontext
from dataclasses import asdict
from pathlib import Path

from langchain_core.messages import AIMessage
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from ...memory.store import data_dir
from ...model_router import TRACKER, OutputTruncated, _is_lite
from ... import review_store
from ...faults import swallowed
from ...progress import report as progress
from ...schedules import fold
from ...skills import SkillRegistry, use as skill_use
from ..qa.project import add_workspace_root, discover_projects, resolve_project_root, workspace_roots
from . import bughunt, diagnose, followup, gate, hollow, vague, hints as hint_box, page_check, repro
from .imports import jsx_without_react, missing_imports
from .symbols import stale_references_any
from .commands import (ASK, AUTO, DENY, PACKAGE_MANAGERS, RUN_FAILURE, auto_smoke, classify_all, from_dicts, parse_command_answer,
                       probe_entry, render_command_question, run_command, to_dicts)
from .autofix import failure_key, failure_signature, lint_fixes
from . import plan as plans
from .explore import error_locations, files_in_notes, find_recipes, focus_terms, save_recipe, unregistered
from .newproject import NewProject, check_new_root, desktop_dir, detect_new_project, unique_target
from .loop import (MAX_RESEARCH, MAX_TEST_RUNS, RESEARCH_COST, RUNS, Scratchpad, call_signature, check_research_query,
                   default_researcher, describe_call, normalize_calls, research_query, run_tool)
from .prompts import AgentStep, Review, SecondOpinion, build_prompt, build_review_prompt, build_second_opinion_prompt
from .report import next_page, parse_approval, render_approval_prompt, render_diff_page, render_report, went_well, latest_results
from ...workspace import confirm as confirm_workspace
from .security import normalize_rel
from .settings import CodeSettings, handle_config_command, load_settings_checked
from .state import CodeState
from .tools import (ToolBudget, _clean_env, apply_changes, build_changes, build_context, classify_request,
                    display_command, extract_paths, git_dirty_paths, git_stat, plan_checks, project_python, read_more,
                    run_checks, stale_references, still_long, wants_shrink, wants_split, summarize_failures)

_PROMISES = re.compile(r"\b(?:tôi|mình|ta|chúng ta) sẽ (?:sửa|thêm|đổi|thay|cập nhật|điều chỉnh|viết|bổ sung|chỉnh)", re.IGNORECASE)
SPLIT_NOTE = "Bản nháp đầu tách file chưa đủ: file chính gần như dài như cũ"
UNKNOWN_LIBRARY = "Bản nháp cần một thư viện chưa có nên không chạy thử được: đã yêu cầu xem lại"
# One invocation of the graph is limited to 25 steps. Without a human pause (auto mode) a pass costs 5 nodes,
# so passes are capped; in approve mode every pass ends at an approval pause, which restarts the step counter.
MAX_PASSES_AUTO = 4
MAX_PASSES_APPROVE = 8
STOP_WORDS = {"n", "no", "dừng", "dung", "stop", "thôi", "thoi", "kết thúc", "ket thuc", "0", "huỷ", "huy", "cancel"}
RESET = {
    "request": "", "base_request": "", "round_goal": "", "kind": "", "project_root": "", "tool_calls": 0,
    "llm_calls": 0, "repair_attempts": 0, "round": 1, "passes": 0, "context": "", "context_files": [], "explore_log": [],
    "touched": [], "read_next": [], "focus_lines": {}, "recipes": [], "findings": [], "learned": "",
    "skills": [], "skill_text": "", "summary_log": [], "next_action": "", "pending_question": "", "stopped": False,
    "feedback": "", "model_key": "", "proposal_model": "", "proposal": {}, "changes": [], "diff_text": "", "warnings": [],
    "checks_plan": [], "approved": False, "cancelled": False, "applied_all": [], "backup_dirs": [],
    "check_results": [], "need_repair": False, "last_errors": [], "notes": [], "done": False, "error": "",
    "new_project": False, "commands_plan": [], "command_results": [], "commands_wait": False, "retry_commands": [],
    "approved_scope": [], "auto_applied": False, "auto_repairs": [], "group_id": "", "failure_sig": "", "failure_trail": [], "stalled": "",
    "plan_cmd": "", "plan": {}, "plan_feedback": "", "plan_revisions": 0, "plan_index": -1, "step_files": [],
    "step_noop": "", "step_log_start": 0, "diagnosis": {}, "diagnosis_reply": "", "repro_pending": False, "read_pending": False,
    "web_notes": [], "journal": [], "hints": [], "escalated": "", "failure_counts": [], "budget_bonus": 0, "dry_run": {}, "not_tried": "", "unseen": False,
    "review_notes": [], "talk": "",
}
ROUND_RESET = {"approved_scope": [], "group_id": "", "failure_sig": "", "failure_trail": [], "stalled": "", "auto_applied": False}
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


JOURNAL_MAX = 24
SKILL_CHARS = 20_000             # of the installed skills that fit the request; the model can read more of them


def fitting_skills(request: str, notes: list[str]) -> dict:
    """The installed skills this request is about (chosen by code, 0 requests), for the prompt of every pass."""
    try:
        found = SkillRegistry().select(request)
        text = skill_use.block(found, request, SKILL_CHARS, tool=True)
    except Exception:                    # a broken skill folder must never stop the work
        swallowed()
        return {"notes": notes}
    if not found:
        return {"notes": notes}
    names = ", ".join(s.name for s in found)
    progress(f"Dùng skill: {names}")
    return {"skills": [s.name for s in found], "skill_text": text, "notes": [*notes, f"Dùng skill: {names} (tắt: `/plugin tắt <tên>`)."]}


def journal_add(state, *entries: str, update: dict | None = None) -> list[str]:
    """The investigation log with new lines (deduplicated, short, the latest JOURNAL_MAX kept)."""
    current = list((update or {}).get("journal") or state.get("journal") or [])
    for entry in entries:
        line = " ".join(str(entry or "").split())[:240]
        if line and line not in current:
            current.append(line)
    return current[-JOURNAL_MAX:]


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


def in_short(text: str, limit: int = 260) -> str:
    """Whole sentences up to `limit`: a summary that stops in the middle of a word helps nobody."""
    text = " ".join(str(text or "").split())
    if len(text) <= limit:
        return text
    ends = [m.end() for m in re.finditer(r"[.!?…](?=\s)", text[:limit + 1])]
    return text[:ends[-1]] if ends and ends[-1] >= 40 else text[:limit].rsplit(" ", 1)[0].rstrip(" ,;:") + "…"


# "Bạn có muốn tôi thêm tính năng nào khác không?": selling more work when the asked one is done
_OFFERS_MORE = re.compile(r"\bcó (?:muốn|cần) (?:tôi |mình )?(?:thêm|làm thêm|bổ sung|mở rộng|cải thiện|hỗ trợ)|(?:tính năng|chức năng|việc) (?:nào|gì) khác",
                          re.IGNORECASE)


def nothing_left(state: dict, proposal: dict) -> bool:
    """The request is already met by what was changed a moment ago ("ừ sửa đi" after the fix). Not believed when the user
    says it does not work, or when the agent changed nothing here lately: then "done" is only a way out."""
    if proposal.get("edits") or proposal.get("tool_calls") or proposal.get("need_files") or "<last_change>" not in state.get("talk", ""):
        return False
    if followup.complains(state.get("base_request", "")):
        return False
    return bool(proposal.get("already_done") or _OFFERS_MORE.search(str(proposal.get("question") or "")))


_WAS_DONE = re.compile(r"\bđã\s+(?:được\s+)?(?:có|xong|làm|đủ|đúng|đầy đủ|tồn tại|hoàn (?:thành|tất|chỉnh)|nằm|thêm|sửa|tạo|xử lý)\b|"
                       r"\bkhông (?:cần|phải) (?:sửa|thay đổi|làm|thêm|chỉnh)|\balready\b|no changes? (?:is |are )?needed", re.IGNORECASE)
_CANNOT = re.compile(r"\b(?:không|chưa|chẳng) (?:thể|làm được|có quyền|đủ|được phép|rõ|tìm thấy)\b|\bcannot\b|\bcan't\b|\bunable\b|\bcần (?:xem|đọc|biết|có) thêm\b",
                     re.IGNORECASE)


def step_covered(state: dict) -> bool:
    """The step of the plan that is being done has changed every file it was about."""
    steps, index = (state.get("plan") or {}).get("steps") or [], state.get("plan_index", -1)
    files = steps[index].get("files") or [] if 0 <= index < len(steps) else []
    return bool(files) and set(files) <= set(state.get("step_files") or [])


def left_in_step(state: dict, remaining: list[str]) -> list[str]:
    """What is still to do in THIS step: a model that sees the whole plan also lists the steps after it, which come by themselves."""
    if not step_covered(state):
        return remaining
    later = state["plan"]["steps"][state["plan_index"] + 1:]
    files = {Path(f).name.casefold() for s in later for f in s.get("files") or []} - {Path(f).name.casefold() for f in state.get("step_files") or []}

    def comes_later(item: str) -> bool:
        words = set(re.findall(r"\w+", fold(item)))
        titles = [set(re.findall(r"\w+", fold(s.get("title") or ""))) for s in later]
        return any(f in item.casefold() for f in files) or any(t and len(t & words) >= 0.6 * len(t) for t in titles)
    return [r for r in remaining if not comes_later(r)]


def says_done(proposal: dict) -> bool:
    """No edits because the step is there already; "Tôi không thể làm việc này" is not that."""
    said = str(proposal.get("analysis") or "")
    return bool(proposal.get("already_done") or _WAS_DONE.search(said) and not _CANNOT.search(said))


def command_texts(state: dict) -> list[str]:
    return [str(c.get("text") or "") for c in state.get("commands_plan") or []]


def choice_question(analysis: str) -> str:
    text = (analysis or "").strip()
    if not text or not _NEEDS_CHOICE.search(text):
        return ""
    return text[:700] + "\n\nBạn muốn làm theo hướng nào? (gõ `tự chọn` để agent làm theo hướng nó đề xuất)"
_TRACEBACK_IN = re.compile(r"Traceback \(most recent call last\)|File \"[^\"]+\", line \d+|\w+Error: ")
REFUSAL_NUDGE = ("Lần trả lời trước KHÔNG có chỉnh sửa nào (`edits` trống) nên chưa có gì thay đổi. Bạn đã viết: {reason}\n"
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


DRAFT_TAG = "[BẢN NHÁP CHƯA ÁP DỤNG]"
EARLIER_DRAFT = "[bản nháp trước]"
SECOND_OPINION_LINES = 60   # a draft this large (added + removed lines) gets a second model's reading, when enabled


def changes_hash(changes: list[dict]) -> str:
    import hashlib
    blob = "\0".join(f"{c.get('path')}\0{c.get('new_text', '')}" for c in sorted(changes, key=lambda c: c.get("path", "")))
    return hashlib.sha256(blob.encode("utf-8", errors="replace")).hexdigest()[:16]


def proposal_summary(state) -> str:
    return " ".join(str((state.get("proposal") or {}).get("analysis") or "").split())[:100] or "patch"


def first_error_line(output: str) -> str:
    """The most telling line of a failure (the exception / assertion / compiler error), short."""
    lines = [ln.strip() for ln in str(output or "").splitlines() if ln.strip()]
    for line in reversed(lines):
        if re.search(r"Error|assert|FAIL|error\b|panicked|expected", line, re.IGNORECASE):
            return line[:120]
    return (lines[-1] if lines else "")[:120]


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


ADAPTIVE_EXTRA = 2          # extra repair attempts while every repair helps
ESCALATION = {"code": "code_strong", "code_strong": "code_alt"}


def error_count(results: list[dict]) -> int:
    """How many errors the failed checks report (failed tests, type errors, lint findings…), at least 1 each."""
    total = 0
    for result in results:
        if result.get("ok"):
            continue
        output = str(result.get("output") or "")
        found = 0
        for pattern in (r"(\d+) failed", r"Found (\d+) errors?", r"(\d+) errors? (?:found|generated)"):
            if m := re.search(pattern, output):
                found = max(found, int(m.group(1)))
        found = max(found, len(re.findall(r"error TS\d+|--- FAIL|^error(?:\[E\d+\])?:|^\S+:\d+:\d+: [A-Z]\d{3} ",
                                          output, re.MULTILINE)))
        total += max(1, found)
    return total


def progressing(state) -> bool:
    """The last attempt left fewer errors than the one before (and some are left), or got past one: a program stops at its
    first error, so three bugs in a row always look like "1 error". A failure that was there before is no progress."""
    counts, trail = state.get("failure_counts") or [], state.get("failure_trail") or []
    past_one = len(trail) >= 2 and trail[-1][0] not in [key for key, _count in trail[:-1]] and trail[-1][1] <= trail[-2][1]
    return past_one or len(counts) >= 2 and 0 < counts[-1] < counts[-2]


def _settings(state) -> CodeSettings:
    settings = scaled_settings(CodeSettings(**state["settings"]), state.get("kind", ""))
    attempts = calls = 0
    if settings.adaptive_budget and progressing(state):      # #2: repairs that keep helping get more room
        attempts, calls = attempts + ADAPTIVE_EXTRA, calls + ADAPTIVE_EXTRA * 2
    if state.get("escalated"):                               # #9: one more try with another model
        attempts, calls = attempts + 1, calls + 1
    if not attempts:
        return settings
    from dataclasses import replace
    return replace(settings, max_repair_attempts=settings.max_repair_attempts + attempts,
                   max_llm_calls=settings.max_llm_calls + calls)


def choose_model_key(strategy: str, attempt: int, kind: str, explicit_files: int, escalated: str = "") -> str:
    """cheap -> "code"; strong -> "code_strong"; hybrid upgrades only when the task needs it.

    hybrid: refactor/debug requests, tasks touching >= 3 files, or the SECOND repair attempt
    (the first repair usually only needs the error output, which the cheap model handles).
    `escalated`: the repairs got stuck with the usual model, another one takes over.
    """
    if escalated:
        return escalated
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
    # those you already saw with the patch you approved are asked for on their own, after this repair
    seen = state.get("retry_commands") or []
    if any(c.get("tier") == ASK and c.get("text") not in seen for c in state.get("commands_plan") or []):
        return "cần chạy lệnh phải hỏi bạn"
    if state.get("not_tried"):
        return f"chưa chạy thử được trong sandbox ({state['not_tried']})"
    return ""


def unasked(state, settings: CodeSettings) -> bool:
    """This patch would be applied without showing it to you first."""
    return (settings.approval_mode == "auto" or not auto_repair_blocker(state, settings)
            or state.get("plan_index", -1) >= 0 and bool((state.get("plan") or {}).get("auto")))


def note_failure(state, update: dict, text: str, failed: list[dict] | None = None) -> None:
    """Remember the failure; the same one right after a repair means the repair made no progress.
    ``failed``: the checks or commands that ran and failed (none for a patch that Python refused)."""
    if failed:
        update["failure_trail"] = [*(state.get("failure_trail") or []), [failure_key(text), error_count(failed)]]
    signature = failure_signature(text)
    attempt = state.get("repair_attempts", 0)
    if signature and attempt and signature == state.get("failure_sig"):
        current = state.get("model_key") or "code"
        nxt = ESCALATION.get(current, "")
        if nxt and not state.get("escalated") and (state.get("settings") or {}).get("escalate_model", True):
            # #9: the same error twice with this model: another model reads it with fresh eyes (1 more try)
            update["escalated"] = nxt
            update["journal"] = journal_add(state, f"Lần sửa {attempt} KHÔNG tiến triển (cùng lỗi như lần trước) với "
                                                   f"model {current}: đổi sang {nxt} và thử hướng khác", update=update)
            progress(f"Sửa mãi cùng một lỗi: đổi sang model {'mạnh' if nxt == 'code_strong' else 'khác'} để thử lại…")
        else:
            update["stalled"] = f"lần sửa {attempt} vẫn gặp đúng lỗi như lần trước"
            update["journal"] = journal_add(state, f"Lần sửa {attempt} KHÔNG tiến triển (cùng lỗi như lần trước): "
                                                   "cách sửa đó sai hướng", update=update)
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
    return all(r.get("ok") for r in [*(state.get("check_results") or []), *latest_results(state.get("command_results"))])


class CodeNodes:
    """The nodes and the routes of the code graph; one object per compiled graph, no state of a task in it."""

    _PAGE = re.compile(r"trang\s+html|web\s*page|landing\s*page", re.IGNORECASE)

    def __init__(self, llm_factory=None, backup_root: Path | None = None, researcher=None):
        self.llm_factory = llm_factory
        self.backup_root = backup_root
        self.research_fn = researcher or default_researcher

    def make_llm(self, key: str):
        factory = self.llm_factory or _default_llm_factory
        try:
            return factory(key)
        except TypeError:  # factories that take no argument (same convention as the supervisor)
            return factory()

    def ask_model(self, key: str, schema, prompt: str):
        result = self.make_llm(key).with_structured_output(schema).invoke(prompt)
        return result if isinstance(result, schema) else schema(**(result or {}))

    # ---- nodes -------------------------------------------------------------------------------
    def entry(self, state: CodeState) -> dict:
        text = _last_user_text(state)
        reply = handle_config_command(text)
        if reply is not None:
            return {**RESET, "done": True, "messages": [AIMessage(content=reply, name="code")]}
        from ... import save_file
        if save_file.wanted(text) and save_file.last_code(state.get("messages", [])[:-1]) is not None:
            # "tạo file gaf.html ở desktop với nội dung trên": the code is already written, only the file is missing
            from ...projects import bound_root
            saved = save_file.save(text, state.get("messages", [])[:-1], bound_root())
            return {**RESET, "done": True, "messages": [AIMessage(content=str(saved), name="code")]}
        if followup.wants_undo(text):             # "thôi trả lại như cũ đi": files go back by code, no model rewrites them
            from ...projects import bound_root
            return {**RESET, "done": True, "messages": [AIMessage(
                content=followup.undo_last(bound_root() or state.get("project_root") or None, self.backup_root), name="code")]}
        if question := vague.which_file(text, state.get("messages", [])[:-1]):
            return {**RESET, "done": True, "messages": [AIMessage(content=question, name="code")]}
        text = vague.as_page(text) or text        # "làm cho tôi cái gì đó để theo dõi …": a page that does it
        settings, warnings = load_settings_checked()
        hint_box.start_run()                  # /hint … from now on reaches this run
        cmd, rest = plans.parse_command(text)
        if not cmd and vague.by_parts(text):
            cmd = "new"                       # "chia việc ra làm từng phần cho chắc": the plan is shown first
        if cmd == "new":
            return {**RESET, "request": rest, "base_request": rest, "kind": classify_request(rest),
                    "settings": asdict(settings), "plan_cmd": "new", **fitting_skills(rest, warnings)}
        return {**RESET, "request": text, "base_request": text, "kind": classify_request(text) if not cmd else "",
                "settings": asdict(settings), "plan_cmd": cmd, **fitting_skills(text, warnings)}

    def ask_location(self, new: NewProject) -> Path:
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
            named = [path for label, path in options if re.search(rf"\b{re.escape(fold(label))}\b", fold(answer))]
            if len(named) == 1:                  # "ra desktop đi", "để ở Projects"
                return named[0]
            path = Path(answer).expanduser()
            if answer and path.is_absolute() and path.is_dir():
                return path.resolve()
            prompt = f"Không hiểu `{answer}` (cần số hoặc thư mục có sẵn).\n\n{first}"
        raise FileNotFoundError("Không xác định được nơi tạo dự án mới.")

    def resolve(self, state: CodeState) -> dict:
        progress("Xác định project…")
        try:
            plan_cmd = state.get("plan_cmd", "")
            new = (detect_new_project(state["request"], discover_projects()) if plan_cmd in {"", "new"} else None)
            if new is not None and plan_cmd != "new" and self._PAGE.search(state["request"]):
                from ...projects import bound_root
                if bound_root():
                    new = None                # "tạo trang html …" inside a project session: a page of that project
            if new is not None:
                # one page needs no project folder of its own to choose: the Desktop (shown in the diff before writing)
                parent = new.parent or (desktop_dir() if self._PAGE.search(state["request"]) else self.ask_location(new))
                target = unique_target(parent, new.name)
                check_new_root(target)
                return {"project_root": str(target), "new_project": True, "kind": "new_project", "recipes": []}
        except (InterruptedError, FileNotFoundError, FileExistsError, PermissionError, OSError) as exc:
            return {"error": str(exc) or "Không tạo được dự án mới ở vị trí này."}
        try:
            root = resolve_project_root(state, state["request"])
        except (InterruptedError, FileNotFoundError, OSError) as exc:
            return {"error": str(exc) or "Không xác định được project root."}
        ok, note = confirm_workspace(root, ask=interrupt)      # a new folder: ask once, then remembered
        if not ok:
            return {"error": note}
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
        reviewed = {}
        if not state.get("plan_cmd") and review_store.wants_review(state["request"]):
            # "sửa theo review PR #12": the findings saved for THIS project become part of the task
            if review := review_store.context_for(state["request"], root):
                notes.append("Dùng góp ý từ lần review đã lưu.")
                reviewed = {key: f"{state[key]}\n\n{review}" for key in ("request", "base_request")}
            elif review_store.context_for(state["request"]):
                notes.append("Lần review đã lưu là của dự án khác nên không dùng; gõ /review để review dự án này trước.")
        if recipes:
            notes.append("Dùng công thức đã học: " + ", ".join(r["name"] for r in recipes))
        return {"project_root": str(root), "active_project_root": str(root), "recipes": recipes, "notes": notes, **reviewed}

    def gather(self, state: CodeState) -> dict:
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
        request = state.get("base_request", "")
        first = not repair and not state.get("passes") and state.get("plan_index", -1) < 0
        if first:                             # what "vẫn chưa được", "bỏ cái đó đi" are about
            update["talk"] = followup.background(state, root, self.backup_root)
            if "<last_change>" in update["talk"]:
                extra = [*followup.last_files(root, self.backup_root), *extra]
        unhappy = first and followup.complains(request)
        if first and settings.auto_run_tests \
                and (state.get("kind") == "debug" or unhappy or diagnose.wants_diagnosis(request) or RUN_FAILURE.search(request)) \
                and not _TRACEBACK_IN.search(request) and budget.try_spend():
            # find the REAL errors first (compile, static check, tests, run the program): 0 requests, no guessing
            asked = diagnose.symptom(request) or (request if unhappy and update.get("talk") else "")
            diag = diagnose.collect(root, settings.command_timeout, settings.python_path, symptom_text=asked)
            if diagnose.report_only(request) or (not diag.found and not asked):
                update.update({"diagnosis_reply": diagnose.render_report(diag, root, diagnose.report_only(request)),
                               "diagnosis": {"found": diag.found, "checks": diagnose.render_checks(diag)},
                               "read_pending": not diag.found, "tool_calls": budget.used})
                return update
            extra = [*([diag.entry] if diag.smoke_failed else []), *diag.locations, *extra]
            focus = {rel: set(lines) for rel, lines in diag.locations.items()} | focus
            update["feedback"] = diagnose.as_feedback(diag, asked or request) + (
                f"\nChương trình chính `{diag.entry}` chạy thử bị lỗi: đọc HẾT file đó (cả phần cuối) trước khi sửa."
                if diag.smoke_failed else "")
            update["journal"] = journal_add(state, "Kiểm tra trước khi sửa: " + (
                "thấy lỗi ở " + ", ".join(list(diag.locations)[:4]) if diag.found and diag.locations
                else "thấy lỗi" if diag.found else "biên dịch/kiểm tra tĩnh/test/chạy thử đều không báo lỗi"))
            update["diagnosis"] = {"found": diag.found, "rerun": diag.rerun, "smoke": diag.smoke_failed,
                                   "checks": diagnose.render_checks(diag), "play": diagnose.play_text(diag),
                                   "replay": diag.replay,
                                   "shots": [p for _, p in (diag.play.shots if diag.play is not None else [])][-2:]}
            # a described logic bug that no check shows: reproduce it first (1 request): a Python script, or a test
            # in the project's own framework (vitest/jest/node:test/go test/cargo test)
            python_project = any(r["cmd"].startswith("biên dịch") for r in diag.results)
            runnable = python_project or repro.framework(root) is not None
            update["repro_pending"] = bool(not diag.found and asked and settings.repro_first and runnable)
            update["diagnosis"]["python"] = python_project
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

    def read_code(self, state: CodeState) -> dict:
        """1 request: nothing crashes, so the source itself is read for logic bugs. They are reported, or fixed when asked."""
        settings, root, request = _settings(state), Path(state["project_root"]), state.get("base_request", "")
        update: dict = {"read_pending": False}
        code, names, left_out = bughunt.sources(root, settings.max_context_chars)
        if not names or state.get("llm_calls", 0) >= settings.max_llm_calls:
            return update
        progress(f"Chạy không lỗi: đọc {len(names)} file để tìm lỗi logic…")
        update["llm_calls"] = state.get("llm_calls", 0) + 1
        try:
            found = self.ask_model("code", bughunt.Bugs, bughunt.build_prompt(request, code))
        except Exception as exc:              # quota, bad output: what the checks said is still true
            return {**update, "diagnosis_reply": state["diagnosis_reply"] + f"\n\n(Chưa đọc được code để tìm lỗi logic: {type(exc).__name__}.)"}
        bugs = bughunt.confirmed(root, found, names)
        if bugs and diagnose.wants_fix(request):
            return {**update, "diagnosis_reply": "", "feedback": bughunt.as_feedback(bugs), "read_next": list(dict.fromkeys(b.file for b in bugs)),
                    "focus_lines": {f: [b.line for b in bugs if b.file == f] for f in {b.file for b in bugs}},
                    "journal": journal_add(state, "Đọc code thấy lỗi ở " + ", ".join(f"{b.file}:{b.line}" for b in bugs[:4]))}
        return {**update, "diagnosis_reply": bughunt.render(bugs, (state.get("diagnosis") or {}).get("checks", ""), len(names), left_out,
                                                            found.overall, root.name)}

    def look_up(self, state: CodeState, settings: CodeSettings) -> tuple[str, str, int]:
        """"nghiên cứu … trên mạng rồi viết …": the web is really read, before the code is written. (query, what it says, requests)"""
        query = vague.to_look_up(state.get("base_request", ""))
        first = not state.get("passes", 1) > 1 and not state.get("feedback") and state.get("plan_index", -1) < 0
        if not query or not first or not settings.web_research or settings.max_llm_calls - state.get("llm_calls", 0) < RESEARCH_COST + 1:
            return "", "", 0
        try:
            progress(f"Tra web trước khi viết: {query[:80]}")
            text, used = self.research_fn(check_research_query(query))
        except Exception as exc:                  # no network, private words in the question: the code is written without it, and says so
            return query, f"LỖI: chưa tra được web ({type(exc).__name__}: {exc}). Nói rõ trong analysis là chưa tra được.", 0
        return query, ((text or "").strip() or "(không tìm được nguồn phù hợp)") + (
            "\n\nDùng đúng công thức, hằng số và ví dụ trong các nguồn trên. Test phải so với ít nhất 3 kết quả đã biết chắc (ví dụ trong nguồn hoặc "
            "sự kiện ai cũng biết), không chỉ kiểm tra kiểu dữ liệu. Ghi link nguồn chính vào docstring của file."), max(0, int(used or 0))

    def repro_node(self, state: CodeState) -> dict:
        """1 request: a script that reproduces the described logic bug; run it; its result goes to the proposal."""
        settings = _settings(state)
        root = Path(state["project_root"])
        llm_calls = state.get("llm_calls", 0)
        update: dict = {"repro_pending": False}
        if llm_calls + 2 > settings.max_llm_calls:          # keep at least one request for the fix itself
            return update
        usable, why = gate.ready()                          # nobody reads that script before it runs
        if not usable:
            update["notes"] = [*state.get("notes", []), f"Bỏ qua bước viết script tái hiện lỗi: {why}"]
            return update
        diag = dict(state.get("diagnosis") or {})
        tests = None if diag.get("python", True) else repro.framework(root)
        progress("Viết test tái hiện lỗi…" if tests else "Viết script tái hiện lỗi…")
        prompt = repro.build_prompt(diagnose.symptom(state.get("base_request", "")) or state.get("base_request", ""),
                                    state.get("context", ""), diag.get("play", ""), tests)
        try:
            step = self.ask_model("code", repro.Repro, prompt)
        except Exception as exc:          # quota, bad output: go on without a reproduction
            update["notes"] = [*state.get("notes", []), f"Bỏ qua bước tái hiện lỗi: {type(exc).__name__}"]
            update["llm_calls"] = llm_calls + 1
            return update
        progress("Chạy test tái hiện lỗi…" if tests else "Chạy script tái hiện lỗi…")
        result = repro.attempt(root, step, settings.python_path, tests, settings.command_timeout)
        if result.reproduced and result.test:
            diag.update(found=True, repro_test=result.test)
        elif result.reproduced:
            diag.update(found=True, repro=repro.argv_for(root, Path(result.script_path), settings.python_path))
        diag["repro_status"] = result.status
        what = "test tái hiện lỗi" if tests else "script tái hiện lỗi"
        diag["checks"] = diag.get("checks", "") + "\n" + {
            "reproduced": f"✗ {what}: lỗi xuất hiện đúng như mô tả (fail ở assertion)",
            "passed": f"– {what}: không tái hiện được", "broken": f"– {what}: bị hỏng",
            "skipped": f"– {what}: không viết được"}[result.status]
        if result.status != "skipped":
            update["journal"] = journal_add(state, f"Tái hiện lỗi ({what}): {result.status}"
                                            + (f" — {result.explanation[:160]}" if result.explanation else ""))
        update.update({"llm_calls": llm_calls + 1, "diagnosis": diag,
                       "feedback": (state.get("feedback", "") + "\n\n" + repro.feedback(result)).strip()})
        return update

    def propose(self, state: CodeState) -> dict:
        settings = _settings(state)
        root = Path(state["project_root"])
        budget = ToolBudget(settings.max_tool_calls, state.get("tool_calls", 0))
        key = choose_model_key(settings.model_strategy, state.get("repair_attempts", 0),
                               state.get("kind", ""), len(state.get("context_files", [])), state.get("escalated", ""))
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
        journal = list(state.get("journal") or [])
        hints = list(state.get("hints") or [])
        query, known, used = self.look_up(state, settings)
        notes = ([] if known.startswith("LỖI") else [query, known]) if query else state.get("web_notes") or []
        if notes and not query:                              # a repair works from the same sources, it does not search again
            scratch.add(0, f"research `{notes[0]}` (đã tra ở lượt trước)", notes[1])
            researched = 1
        if query:
            header = f"research `{query}`"
            scratch.add(0, header, known)
            trace.append(header)
            researched, llm_calls = 1, llm_calls + used
        if settings.auto_run_tests and any(gate.reads_only(argv, root) is None
                                           for argv in plan_checks(root, shown, settings.python_path)):
            gate.warm_up()       # the patch will need the sandbox: Docker opens while the model is thinking
        while True:
            if llm_calls >= settings.max_llm_calls:
                return {"error": f"Đã dùng hết max_llm_calls={settings.max_llm_calls} lần gọi Gemini cho tác vụ này; "
                                 "dừng để giữ quota (đổi bằng /code config max_llm_calls <số>).",
                        "tool_calls": budget.used, "llm_calls": llm_calls, "explore_log": trace}
            if not budget.try_spend():
                return {"error": f"Vượt giới hạn max_tool_calls={settings.max_tool_calls}; dừng để tránh tốn token.",
                        "llm_calls": llm_calls, "explore_log": trace}
            tools_left = max(0, settings.explore_rounds - turns) if llm_calls + 1 < settings.max_llm_calls else 0       # the last request writes
            for hint in hint_box.take_hints():       # sent by the user while the agent works (/hint …)
                hints.append(hint)
                journal = journal_add({"journal": journal}, f"Người dùng gợi ý: {hint}")
                progress(f"Nhận gợi ý của bạn: {hint[:120]}")
            prompt = build_prompt(state["request"], state.get("kind", ""), context,
                                  "\n\n".join(p for p in (state.get("feedback", ""), nudge) if p),
                                  state.get("repair_attempts", 0),
                                  scratch=scratch.render() if scratch else "", tools_left=tools_left,
                                  journal=journal, hints=hints, talk=state.get("talk", ""), skill=state.get("skill_text", ""))
            if turns:
                progress(f"Suy luận sau lượt công cụ {turns}…")
            else:
                progress("Đề xuất patch sửa lỗi…" if state.get("feedback") else "Đề xuất patch…")
            llm_calls += 1
            try:
                step = self.ask_model(key, AgentStep, prompt)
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
            if step.journal:          # what the model established / ruled out: kept for later turns and repairs
                journal = journal_add({"journal": journal}, *step.journal[:3])
                progress(f"Nhận định: {' '.join(step.journal[-1].split())[:140]}")
            # "remaining" alone changes nothing, and neither does "tôi sẽ sửa …" with one more tool when no turn is left for it
            looking = calls and (tools_left > 0 or not _PROMISES.search(step.analysis or ""))
            empty = not (step.edits or looking or step.question.strip() or step.need_files)
            # a plan step may rightly need no change (an earlier step covered it): no second request to insist
            # nothing found by the checks: "no change" is an honest answer, never push for an invented patch
            honest = bool(state.get("diagnosis")) and not state["diagnosis"].get("found") \
                and not _PROMISES.search(step.analysis or "")            # "Tôi sẽ sửa lại …" without an edit is no answer
            if nothing_left(state, step.model_dump()):
                break
            if empty and not nudge and not honest and llm_calls < settings.max_llm_calls and state.get("plan_index", -1) < 0:
                nudge = REFUSAL_NUDGE.format(reason=(step.analysis or "(không có)").strip()[:400])
                progress("Gemini chưa đề xuất gì: yêu cầu làm lại…")
                continue
            if calls and not step.edits and llm_calls >= settings.max_llm_calls:
                continue             # told to write and still looking: the budget is what ended it, and that is said
            if step.edits or not calls or tools_left <= 0:
                break
            turns += 1
            ran = refused = 0
            for call in calls:
                header = describe_call(call)
                sig = call_signature(call)
                if sig in seen:
                    scratch.add(turns, header, "(đã gọi ở lượt trước: xem kết quả phía trên)")
                    continue
                if call.get("tool") in RUNS and tests_run >= MAX_TEST_RUNS:
                    scratch.add(turns, header, f"BỊ CHẶN: tối đa {MAX_TEST_RUNS} lần chạy (run_tests/run/trace/play) "
                                               "mỗi lượt đề xuất.")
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
                            raise ValueError("đã tra web rồi: dùng kết quả research phía trên" if notes else f"tối đa {MAX_RESEARCH} lần research mỗi lượt đề xuất")
                        if llm_calls + RESEARCH_COST + 1 > settings.max_llm_calls:
                            raise ValueError("không đủ ngân sách request (max_llm_calls) để tra web; dùng điều đã biết")
                        query = check_research_query(research_query(call))
                        progress(f"Tra web: {query[:80]}")
                        text, used = self.research_fn(query)
                        researched += 1
                        llm_calls += max(0, int(used or 0))
                        result = (text or "").strip() or "(không tìm được nguồn phù hợp)"
                    except ValueError as exc:
                        result = f"BỊ CHẶN: {exc}"
                    except Exception as exc:          # network, research deps missing...: never fatal
                        result = f"LỖI: research thất bại ({type(exc).__name__}: {exc})"
                    scratch.add(turns, header, result)
                    ran += 1
                    if result.startswith("BỊ CHẶN"):
                        refused += 1             # not looked up, so the report does not say it was
                    else:
                        trace.append(header)
                    continue
                progress(f"Công cụ: {header}")
                tests_run += call.get("tool") in RUNS
                with gate.draft(root) if state.get("unseen") else nullcontext():
                    result, read_path = run_tool(root, call, settings, budget, focus, state.get("skills") or [])
                scratch.add(turns, header, result)
                trace.append(header)
                ran += 1
                if read_path and read_path not in shown:
                    shown.append(read_path)
            if refused and refused == ran:
                turns = settings.explore_rounds          # asked only for what it may not have: the next answer writes
            if not ran:          # only repeats or nothing allowed: another turn would see nothing new
                break
        return {"proposal": step.model_dump(exclude={"tool_calls"}), "model_key": key,
                "proposal_model": TRACKER.last_model, "tool_calls": budget.used,
                "llm_calls": llm_calls, "context": context, "context_files": shown, "explore_log": trace,
                "journal": journal, "hints": hints, "web_notes": notes}

    def validate(self, state: CodeState) -> dict:
        proposal = state.get("proposal") or {}
        edits = proposal.get("edits") or []
        if nothing_left(state, proposal):
            return {"need_repair": False, "diagnosis_reply": "Phần này đã xong, không cần sửa thêm.\n\n"
                                                             + in_short(proposal.get("analysis") or "", 600)}
        if not edits:
            question = str(proposal.get("question") or "").strip() or choice_question(proposal.get("analysis") or "")
            if question:          # asking BEFORE editing (e.g. which 3D approach): a question, not a failure
                return {"next_action": "ask", "pending_question": question[:900], "need_repair": False}
            if state.get("plan_index", -1) >= 0 and not proposal.get("need_files") and says_done(proposal):
                # the step was already covered by an earlier one: nothing to change is a result, not a failure
                return {"step_noop": (proposal.get("analysis") or "không cần sửa gì")[:200], "need_repair": False}
            if step_covered(state) and (state.get("summary_log") or [{}])[-1].get("round", 0) < state.get("round", 1):
                # its files were written and checked in the round before; an extra round that wrote nothing does not undo that
                return {"step_noop": "đã làm", "need_repair": False}
            reason = proposal.get("analysis") or "Gemini không đề xuất chỉnh sửa nào."
            if proposal.get("need_files"):
                reason += f" (vẫn muốn đọc thêm: {', '.join(proposal['need_files'][:4])})"
            return {"error": f"Không có chỉnh sửa để áp dụng. {reason}"}
        root = Path(state["project_root"])
        plan_text = "\n".join([state.get("base_request", ""), state.get("request", ""),
                                *[str(p) for p in proposal.get("plan") or []]])
        changes, errors, warnings = build_changes(root, edits, allow_shrink=wants_shrink(state.get("base_request", "")) or wants_split(state.get("base_request", "")),
                                                  lite=_is_lite(state.get("proposal_model") or ""), plan_text=plan_text,
                                                  request=state.get("base_request", ""))
        if errors:
            feedback = "Patch bị Python từ chối:\n" + "\n".join(f"- {e}" for e in errors)
            involved = [normalize_rel(e.get("path", "")) for e in edits if e.get("path")]
            update = {"need_repair": True, "feedback": feedback, "last_errors": errors, "changes": [],
                      "read_next": list(dict.fromkeys(involved))[:6]}
            note_failure(state, update, "\n".join(errors))
            return update
        if not proposal.get("remaining") and SPLIT_NOTE not in (state.get("journal") or []) and self.can_repair(state) \
                and (long := still_long(root, changes, state.get("base_request", ""))):
            progress("File vẫn dài gần như cũ: yêu cầu tách tiếp…")          # once: the second answer is taken as it is
            return {"need_repair": True, "feedback": f"{DRAFT_TAG} {long}\n\n<draft_diff>\n" + "\n".join(c["diff"] for c in changes)[:6000]
                    + "\n</draft_diff>", "last_errors": [long], "changes": [], "read_next": [c["path"] for c in changes][:6],
                    "journal": journal_add(state, SPLIT_NOTE)}
        if hollow.NOTE not in (state.get("journal") or []) and self.can_repair(state) and (empty := hollow.empty_tests(root, changes)):
            progress("Test chưa kiểm tra kết quả: yêu cầu viết lại…")      # once, like the split above
            return {"need_repair": True, "feedback": f"{DRAFT_TAG} {empty}\n\n<draft_diff>\n" + "\n".join(c["diff"] for c in changes)[:12000]
                    + "\n</draft_diff>\nTrả lại TOÀN BỘ chỉnh sửa (bản nháp chưa được áp dụng).", "last_errors": [empty], "changes": [],
                    "read_next": [c["path"] for c in changes][:6], "journal": journal_add(state, hollow.NOTE)}
        if not proposal.get("remaining") and (unproved := hollow.untested(root, changes)):
            if hollow.UNTESTED not in (state.get("journal") or []) and self.can_repair(state):
                progress("Test chưa gọi tới hàm chính: yêu cầu viết thêm…")
                return {"need_repair": True, "feedback": f"{DRAFT_TAG} {unproved}. Thêm test gọi đúng hàm đó với ít nhất 3 đầu vào khác nhau, so với kết quả đúng đã biết chắc "
                        "(từ nguồn đã tra, hoặc tính tay), có trường hợp biên. Đọc lại hàm đó: nó phải làm trọn việc người dùng cần, không trả lại đầu vào.\n\n<draft_diff>\n"
                        + "\n".join(c["diff"] for c in changes)[:12000] + "\n</draft_diff>\nTrả lại TOÀN BỘ chỉnh sửa (bản nháp chưa được áp dụng).",
                        "last_errors": [unproved], "changes": [], "read_next": [c["path"] for c in changes][:6], "journal": journal_add(state, hollow.UNTESTED)}
            warnings.append(f"{unproved}.")
        if copied := hollow.copied_answers(root, changes):
            if hollow.COPIED not in (state.get("journal") or []) and self.can_repair(state):
                progress("Code chép sẵn đáp án của test: yêu cầu viết thuật toán thật…")
                return {"need_repair": True, "feedback": f"{DRAFT_TAG} {copied}. Test xanh nhưng đầu vào khác sẽ ra kết quả sai. Viết thuật toán đầy đủ tính ra được mọi trường hợp, "
                        "bỏ hết các nhánh `if` trả sẵn kết quả. Không viết được thuật toán đúng thì để edits rỗng và nói rõ trong analysis, đừng làm giả.\n\n<draft_diff>\n"
                        + "\n".join(c["diff"] for c in changes)[:12000] + "\n</draft_diff>\nTrả lại TOÀN BỘ chỉnh sửa (bản nháp chưa được áp dụng).",
                        "last_errors": [copied], "changes": [], "read_next": [c["path"] for c in changes][:6], "journal": journal_add(state, hollow.COPIED)}
            warnings.append(f"{copied}. Test xanh không chứng minh được gì: đầu vào khác có thể ra sai.")
        elif rough := hollow.admits(changes, state.get("base_request", "")):
            if hollow.faked(rough, state.get("base_request", "")) and hollow.COPIED not in (state.get("journal") or []) and self.can_repair(state):
                progress("Bản nháp tự ghi là làm giả lập: yêu cầu viết thật…")
                return {"need_repair": True, "feedback": f"{DRAFT_TAG} {rough} Người dùng cần chức năng chạy thật với mọi đầu vào. Viết đầy đủ, không giả lập. "
                        "Không viết được thì để edits rỗng và nói rõ trong analysis.\n\n<draft_diff>\n" + "\n".join(c["diff"] for c in changes)[:12000]
                        + "\n</draft_diff>\nTrả lại TOÀN BỘ chỉnh sửa (bản nháp chưa được áp dụng).",
                        "last_errors": [rough], "changes": [], "read_next": [c["path"] for c in changes][:6], "journal": journal_add(state, hollow.COPIED)}
            warnings.append(rough)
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
        diff_text = "\n".join(c["diff"] for c in changes)
        update = {"changes": changes, "diff_text": diff_text, "warnings": warnings, "checks_plan": checks,
                  "commands_plan": commands, "need_repair": False, "last_errors": [], "tool_calls": budget.used,
                  "dry_run": {}, "not_tried": ""}
        draft_state = {**state, **update}
        if self.should_verify(draft_state, settings, root):
            results, update["not_tried"] = self.draft_checks(draft_state, settings, root, changes, checks, budget)
            update["tool_calls"] = budget.used
            if results is not None:
                failed = [r for r in results if not r["ok"]]
                update["dry_run"] = {"ok": not failed, "hash": changes_hash(changes),
                                     "checks": [{**{k: r.get(k) for k in ("cmd", "ok", "skipped", "note", "shot")},
                                                 "output": (r.get("output") or "")[-1500:]} for r in results]}
                if failed:
                    failures = summarize_failures(results)
                    locations = error_locations(root, failures)
                    update.update({
                        "need_repair": True, "changes": [], "last_errors": ["Bản nháp chạy thử bị lỗi"],
                        "feedback": f"{DRAFT_TAG} Python áp dụng THỬ bản nháp vào một BẢN SAO dự án và chạy kiểm tra: "
                                    f"lỗi.\n{failures}\n\n<draft_diff>\n{diff_text[:6000]}\n</draft_diff>",
                        "focus_lines": {rel: sorted(lines) for rel, lines in locations.items()},
                        "read_next": list(dict.fromkeys([*locations, *(c["path"] for c in changes)]))[:6],
                        "failure_counts": [*state.get("failure_counts", []), error_count(failed)],
                        "journal": journal_add(state, f"Bản nháp (lần sửa {state.get('repair_attempts', 0)}: "
                                                      f"{proposal_summary(state)}) chạy thử LỖI: " + "; ".join(
                                                          f"{r['cmd'][:50]}: {first_error_line(r.get('output', ''))}"
                                                          for r in failed[:2]))})
                    note_failure(state, update, failures, failed)
                    progress("Bản nháp chạy thử bị lỗi: tự sửa trước khi hỏi bạn…")
                    return update
                if UNKNOWN_LIBRARY not in (state.get("journal") or []) and not state.get("new_project") and self.can_repair(state) \
                        and (library := gate.new_library(root, update["not_tried"], state.get("base_request", ""))):
                    progress(f"Bản nháp cần thư viện {library} chưa có nên không chạy thử được: xem lại…")       # once: the second answer is taken as it is
                    return {**update, "need_repair": True, "changes": [], "last_errors": [update["not_tried"]], "read_next": [c["path"] for c in changes][:6],
                            "journal": journal_add(state, UNKNOWN_LIBRARY),
                            "feedback": f"{DRAFT_TAG} Bản nháp thêm thư viện {library}: dự án chưa dùng, người dùng không nhắc tới, máy chưa cài nên KHÔNG chạy thử được, "
                                        "không ai biết kết quả đúng hay sai. Viết lại chỉ bằng thư viện chuẩn hoặc thư viện dự án đã có, đủ thuật toán, test so với kết quả "
                                        "đã biết chắc. Chỉ giữ nó khi thật sự không thể tự viết, và nói rõ vì sao trong analysis.\n\n<draft_diff>\n" + diff_text[:6000] + "\n</draft_diff>"}
                if not update["not_tried"]:
                    progress("Bản nháp chạy thử trên bản sao dự án: OK")
        if settings.auto_run_tests and not update["not_tried"] and unasked(draft_state, settings) \
                and any(c.tier == AUTO and c.kind != "git" for c in planned):
            update["not_tried"] = gate.ready()[1]           # those commands start code you have not seen
        if review := self.second_opinion({**state, **update}, settings, changes):
            update.update(review)
        return update

    def second_opinion(self, state, settings: CodeSettings, changes: list[dict]) -> dict:
        """#10 (opt-in, 1 request): a large draft is read by another model before you see it. Real bugs it names
        go back for one repair; otherwise its remarks are shown on the approval page."""
        size = sum(c.get("added", 0) + c.get("removed", 0) for c in changes)
        llm_calls = state.get("llm_calls", 0)
        if not settings.second_opinion or state.get("review_notes") or size < SECOND_OPINION_LINES \
                or llm_calls + 1 > settings.max_llm_calls:
            return {}
        key = "code_alt" if state.get("model_key") == "code_strong" else "code_strong"
        checks = "\n".join(f"[{'OK' if c.get('ok') else 'LỖI'}] {c.get('cmd')}"
                           for c in (state.get("dry_run") or {}).get("checks") or []) or "(chưa chạy kiểm tra)"
        progress(f"Model thứ hai đọc lại patch ({size} dòng)…")
        try:
            opinion = self.ask_model(key, SecondOpinion, build_second_opinion_prompt(
                state.get("base_request", ""), state.get("diff_text", "")[:14000], checks))
        except Exception as exc:          # optional: never fatal
            return {"llm_calls": llm_calls + 1, "review_notes": [f"(không đọc lại được: {type(exc).__name__})"]}
        bugs = [" ".join(b.split())[:300] for b in opinion.bugs if str(b).strip()][:5]
        update = {"llm_calls": llm_calls + 1,
                  "review_notes": bugs if opinion.verdict == "bugs" and bugs else ["không thấy lỗi"]}
        if opinion.verdict == "bugs" and bugs and self.can_repair({**state, **update}):
            update.update({
                "review_notes": [f"{EARLIER_DRAFT} {b}" for b in bugs],
                "need_repair": True, "changes": [], "last_errors": ["Model thứ hai thấy lỗi trong bản nháp"],
                "feedback": f"{DRAFT_TAG} Một model khác đọc bản nháp và chỉ ra lỗi (kiểm tra lại, sửa nếu đúng):\n"
                            + "\n".join(f"- {b}" for b in bugs)
                            + f"\n\n<draft_diff>\n{state.get('diff_text', '')[:6000]}\n</draft_diff>",
                "journal": journal_add(state, "Model thứ hai thấy lỗi trong bản nháp: " + "; ".join(bugs)[:200])})
            progress("Model thứ hai thấy lỗi: sửa trước khi hỏi bạn…")
        return update

    def should_verify(self, state, settings: CodeSettings, root: Path) -> bool:
        """Dry-run the draft before YOU are asked, when a repair is still possible after a failure; and every draft that
        would be applied without asking you: the sandbox is the only thing that looks at it first."""
        if not (settings.auto_run_tests and root.is_dir()):
            return False
        hidden = unasked(state, settings)
        if hidden and not gate.on() or not hidden and not settings.verify_draft:
            return False
        diag = state.get("diagnosis") or {}
        touches_page = any(page_check.may_change_page(c["path"]) for c in state.get("changes") or [])
        if not (state.get("checks_plan") or touches_page or diag.get("rerun") or diag.get("repro") or diag.get("repro_test")
                or diag.get("replay")):
            return False
        return hidden or self.can_repair({**state, "repair_attempts": state.get("repair_attempts", 0)})

    def draft_checks(self, state, settings: CodeSettings, root: Path, changes: list[dict], plan: list[list[str]],
                     budget: ToolBudget) -> tuple[list[dict] | None, str]:
        """(the checks of a draft patch, run in a throw-away copy of the project; None: no copy possible,
        why some of them were not run). Checks that only read the code run here, the others in the sandbox (gate.py)."""
        from .shadow import Shadow, ShadowError
        changed = [c["path"] for c in changes]
        diag = state.get("diagnosis") or {}
        runs_code = any(gate.reads_only(argv) is None for argv in [*plan, *(diag.get("rerun") or [])]) \
            or any(diag.get(k) for k in ("repro", "repro_test", "replay", "smoke"))
        boxed = gate.on() and runs_code and gate.ready()[0]
        python = settings.python_path or project_python(root)
        try:
            with gate.draft(root) as draft, Shadow(root, link=not boxed) as sh:
                progress("Chạy thử bản nháp trên bản sao dự án (file của bạn chưa bị sửa)…")
                sh.apply(changes)
                env = sh.env(_clean_env())
                results = run_checks(sh.root, plan, settings.command_timeout, budget, python, changed=changed, env=env)
                for stale in (stale_references(sh.root, changes), stale_references_any(sh.root, changes),
                              missing_imports(sh.root, changes, command_texts(state), python, project=root), jsx_without_react(sh.root, changes)):
                    if stale:
                        results.append(stale)
                results += self.recheck_diagnosis(state, settings, sh.root, budget, env=env, shadow=sh)
                pages = page_check.run(sh.root, page_check.pages_for(sh.root, changed))
                if any(not p["ok"] for p in pages) and not (state.get("diagnosis") or {}).get("found"):
                    pages = page_check.without_old_errors(pages, root)      # broken before this patch: not its fault
                results += pages
                return [{**r, "output": sh.clean_output(r.get("output") or "")} for r in results], draft.why
        except ShadowError as exc:
            progress(f"Bỏ qua chạy thử bản nháp: {exc}")
            return None, str(exc) if gate.on() else ""

    def approval(self, state: CodeState) -> dict:
        settings = _settings(state)
        if settings.approval_mode == "auto":
            return {"approved": True, "auto_applied": False, "unseen": True}
        by_plan = state.get("plan_index", -1) >= 0 and (state.get("plan") or {}).get("auto")
        if by_plan and not state.get("not_tried"):
            progress(f"Áp dụng bước {state['plan_index'] + 1} trên nhánh {state['plan'].get('branch')}…")
            scope = [*state.get("approved_scope", []), *[c["path"] for c in state.get("changes") or []]]
            return {"approved": True, "auto_applied": False, "unseen": True, "approved_scope": list(dict.fromkeys(scope))}
        blocker = auto_repair_blocker(state, settings)
        if not blocker:            # deterministic (no LLM): replaying this node on resume decides the same
            progress("Tự áp dụng bản sửa lỗi (chỉ trong các file bạn đã duyệt)…")
            return {"approved": True, "auto_applied": True, "unseen": True}
        page = render_approval_prompt(state)
        if by_plan:
            page = "(Bước này của kế hoạch cần bạn duyệt vì chưa chạy thử được trong sandbox.)\n" + page
        elif state.get("repair_attempts") and state.get("approved_scope") and settings.auto_repair:
            page = f"(Lần sửa lỗi này cần bạn duyệt: {blocker}.)\n" + page
        where = None
        while True:                 # as many pages as you like: reading the diff is not an answer
            answer = interrupt(page)
            verdict, _number = parse_approval(answer)
            if verdict == "yes":
                scope = [*state.get("approved_scope", []), *[c["path"] for c in state.get("changes") or []]]
                return {"approved": True, "auto_applied": False, "unseen": False, "approved_scope": list(dict.fromkeys(scope))}
            if verdict == "diff":
                where = next_page(state, where, answer)
                page = render_diff_page(state, *where)
                continue
            break
        return {"approved": False, "cancelled": True}

    def continue_with(self, state, update: dict, goal: str, read: list[str]) -> None:
        next_round = state.get("round", 1) + 1
        update.update({"next_action": "continue", "round": next_round, "repair_attempts": 0, "feedback": "",
                       "read_next": read[:4], "round_goal": goal[:400], **ROUND_RESET})
        update["request"] = _follow_up_request({**state, **update}, goal)

    def plan_next(self, state: CodeState, settings: CodeSettings, budget: ToolBudget, update: dict) -> None:
        """Decide the next step after a successful patch. Python first; one LLM review only when needed."""
        if state.get("round", 1) >= settings.max_rounds or state.get("passes", 0) >= _pass_cap(settings):
            return
        root = Path(state["project_root"])
        proposal = state.get("proposal") or {}
        remaining = [r.strip() for r in proposal.get("remaining") or [] if str(r).strip()]
        remaining = left_in_step({**state, **update}, remaining)
        question = str(proposal.get("question") or "").strip()
        if remaining:          # the model already said what is left: no review call needed
            goal = "; ".join(remaining[:3])
            self.continue_with(state, update, goal, extract_paths(root, goal))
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
            result = self.ask_model("code", Review, prompt)
        except Exception as exc:  # review is optional: never fatal
            update["notes"] = [*update.get("notes", state.get("notes", [])), f"Bỏ qua bước rà soát ({type(exc).__name__})."]
            return
        update["summary_log"][-1]["summary"] = in_short(result.summary or summary or "đã áp dụng patch")
        read = [r for r in result.read if r][:4] or files
        if result.status == "continue" and result.next_task.strip():
            self.continue_with(state, update, result.next_task.strip(), read)
        elif result.status == "ask" and result.question.strip():
            update.update({"next_action": "ask", "pending_question": result.question.strip()[:600], "read_next": read})
        else:
            update["findings"] = []          # the model judged them intentional

    def execute(self, state: CodeState) -> dict:
        settings = _settings(state)
        root = Path(state["project_root"])
        budget = ToolBudget(settings.max_tool_calls, state.get("tool_calls", 0))
        if not budget.try_spend():
            return {"error": f"Vượt giới hạn max_tool_calls={settings.max_tool_calls} trước khi áp dụng patch; chưa sửa file nào."}
        progress("Áp dụng patch…")
        backups = self.backup_root or data_dir() / "code-agent" / "backups"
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
            "summary": in_short((state.get("proposal") or {}).get("analysis") or "đã áp dụng patch")}]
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
        dry = state.get("dry_run") or {}
        hidden = gate.draft(root) if state.get("unseen") else nullcontext()      # you have not seen it: sandbox only
        if settings.auto_run_tests and dry.get("ok") and not state.get("not_tried") \
                and dry.get("hash") == changes_hash(state.get("changes") or []):
            # the very patch that passed in the copy of the project: its results stand, nothing is run twice
            update["check_results"] = [{**c, "note": c.get("note") or ("" if c.get("skipped") else "đã chạy trên bản nháp trước khi duyệt")}
                                       for c in dry.get("checks") or []]
            update["failure_counts"] = [*state.get("failure_counts", []), 0]
            update["journal"] = journal_add(state, f"Vòng {state.get('round', 1)}: áp dụng bản nháp đã chạy thử OK "
                                                   f"({', '.join(i['path'] for i in result.applied)[:120]})")
        elif settings.auto_run_tests:
            changed = [i["path"] for i in result.applied]
            plan = state.get("checks_plan") or plan_checks(root, changed, settings.python_path)
            with hidden:
                checks = run_checks(root, plan, settings.command_timeout, budget, settings.python_path, changed=changed)
                if any(not c["ok"] for c in checks) and settings.auto_repair:
                    checks = self.fix_lint(state, settings, root, budget, update, plan, checks, changed, backups, note)
                for stale in (stale_references(root, state.get("changes") or []),
                              stale_references_any(root, state.get("changes") or []),
                              missing_imports(root, state.get("changes") or [], command_texts(state), settings.python_path),
                              jsx_without_react(root, state.get("changes") or [])):
                    if stale:
                        checks = [*checks, stale]
                checks = [*checks, *self.recheck_diagnosis(state, settings, root, budget),
                          *page_check.run(root, page_check.pages_for(root, changed))]
            update["check_results"] = checks
            update["tool_calls"] = budget.used
            failed = [c for c in checks if not c["ok"]]
            update["failure_counts"] = [*state.get("failure_counts", []), error_count(failed)]
            update["journal"] = journal_add(state, f"Vòng {state.get('round', 1)}, lần sửa "
                                            f"{state.get('repair_attempts', 0)}: sửa {', '.join(i['path'] for i in result.applied)[:120]}"
                                            f" — {(proposal_summary(state))} → kiểm tra "
                                            + ("OK" if not failed else "LỖI: " + "; ".join(
                                                f"{c['cmd'][:50]}: {first_error_line(c.get('output', ''))}"
                                                for c in failed[:2])))
            if failed:
                failures = summarize_failures(checks)
                locations = error_locations(root, failures)
                note_failure(state, update, failures, failed)
                update.update({"need_repair": True, "feedback": "Kiểm tra thất bại sau khi áp dụng patch:\n" + failures,
                               "last_errors": ["Kiểm tra thất bại"],
                               "retry_commands": [c["text"] for c in state.get("commands_plan") or [] if c["tier"] != DENY],      # not run yet: after the repair
                               "focus_lines": {rel: sorted(lines) for rel, lines in locations.items()},
                               "read_next": list(locations)[:6]})
                return update
        commands = from_dicts(state.get("commands_plan") or [])
        if any(c.tier == ASK for c in commands) and settings.approval_mode != "auto":
            update["commands_wait"] = True       # the `commands` node asks first (interrupt), then runs them
            return update
        self.finish_commands(state, settings, budget, update, commands, allowed=set())
        return update

    def recheck_diagnosis(self, state, settings: CodeSettings, root: Path, budget: ToolBudget, env: dict | None = None,
                          shadow=None) -> list[dict]:
        """The checks that showed the bug before the fix, run again: the fix is done only when they pass.
        With `shadow` (a copy of the project holding the draft patch) they run there, before approval."""
        diag = state.get("diagnosis") or {}
        results = []
        for argv in diag.get("rerun") or []:
            if not budget.try_spend():
                break
            label = "kiểm tra lại: " + display_command(argv)
            progress(f"Chạy {label}")
            code, output = diagnose._run(argv, root, max(settings.command_timeout, 60), env)
            results.append({"cmd": label, "ok": code in (0, gate.NOT_RUN), "skipped": code == gate.NOT_RUN,
                            "output": output[-3000:]})
        if diag.get("repro") and budget.try_spend():
            progress("Chạy lại script tái hiện lỗi…")
            code, output = repro.run_script(root, diag["repro"], env)
            results.append({"cmd": "script tái hiện lỗi (phải chạy qua sau khi sửa)", "ok": code in (0, gate.NOT_RUN),
                            "skipped": code == gate.NOT_RUN, "output": output[-3000:]})
        if diag.get("repro_test") and budget.try_spend():
            test = diag["repro_test"]
            progress(f"Chạy lại test tái hiện lỗi ({test['command']})…")
            code, output = repro.run_test(root, test, settings.command_timeout, shadow)
            results.append({"cmd": f"test tái hiện lỗi `{test['command']}` (phải chạy qua sau khi sửa)",
                            "ok": code == gate.NOT_RUN or repro.judge_test(code, output) == "passed",
                            "skipped": code == gate.NOT_RUN, "output": output[-3000:]})
        if diag.get("smoke") and budget.try_spend():
            probe = probe_entry(root, min(settings.command_timeout, 20), settings.python_path)
            if probe:
                rel, result = probe
                progress(f"Chạy thử lại {rel}…")
                results.append({"cmd": f"chạy thử lại {result.get('cmd') or rel}", "ok": bool(result.get("ok")),
                                "skipped": False,
                                "output": (result.get("output") or "")[-3000:]})
        if diag.get("replay") and budget.try_spend():
            if played := diagnose.replay(root, diag["replay"], settings.python_path):
                results.append(played)
        return results

    def fix_lint(self, state, settings: CodeSettings, root: Path, budget: ToolBudget, update: dict, plan, checks,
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

    def finish_commands(self, state, settings: CodeSettings, budget: ToolBudget, update: dict, commands,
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
            if not_installed and command.program in PACKAGE_MANAGERS and not (root / "node_modules").is_dir():
                results.append({"cmd": command.text, "ok": True, "skipped": True, "output": "Bỏ qua: chưa cài package npm", "seconds": 0.0, "kind": command.kind})
                continue
            progress(f"Chạy: {command.text}")
            started = time.time()
            # an ASK command was allowed by you; the others start code you may not have seen yet
            with gate.draft(root) if state.get("unseen") and command.tier == AUTO else nullcontext():
                result = run_command(command, root, settings.command_timeout, settings.python_path)
            if command.kind in {"venv", "install", "npm"} and (not result["ok"] or result.get("skipped")):
                not_installed = True
            if (not result["ok"] and not_installed and command.kind == "smoke"
                    and not re.search(r"SyntaxError|IndentationError|NameError|TypeError|AttributeError", result["output"])):
                result.update(ok=True, skipped=True,
                              note="chưa chạy được vì thư viện chưa được cài (lệnh cài đã bị bỏ qua hoặc lỗi)")
            results.append(result)
            if "build" in command.parts[:2] and command.program in {*PACKAGE_MANAGERS, "npx"} and result["ok"] and not result.get("skipped") \
                    and (page := page_check.built(root, started)):
                results.append({**page, "by": command.text})
        update["command_results"] = [*state.get("command_results", []), *results]
        update["tool_calls"] = budget.used
        update["commands_wait"] = False
        failed = [r for r in results if not r["ok"]]
        if failed:
            failures = summarize_failures(failed)
            locations = error_locations(root, failures)
            broken = {r.get("by") or r["cmd"] for r in failed}
            retry = [c.text for c in commands if c.tier == AUTO or c.tier == ASK and c.text in broken]
            note_failure(state, update, failures, failed)
            update.update({"need_repair": True, "feedback": "Chạy lệnh thất bại sau khi áp dụng patch:\n" + failures,
                           "last_errors": ["Chạy lệnh thất bại"], "retry_commands": retry,
                           "focus_lines": {rel: sorted(lines) for rel, lines in locations.items()},
                           "read_next": (list(locations) or list(update.get("step_files") or state.get("step_files") or []))[:6]})
            return
        update["retry_commands"] = []
        self.plan_next(state, settings, budget, update)
        update["tool_calls"] = budget.used

    def commands_node(self, state: CodeState) -> dict:
        """Ask once for the commands that need permission, then run the whole list. No LLM before interrupt()."""
        settings = _settings(state)
        commands = from_dicts(state.get("commands_plan") or [])
        answer = str(interrupt(render_command_question(commands, state.get("project_root", "")))).strip()
        allowed = parse_command_answer(answer, sum(1 for c in commands if c.tier == ASK))
        budget = ToolBudget(settings.max_tool_calls, state.get("tool_calls", 0))
        update: dict = {}
        self.finish_commands(state, settings, budget, update, commands, allowed)
        return update

    def ask(self, state: CodeState) -> dict:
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

    def report(self, state: CodeState) -> dict:
        root = state.get("project_root")
        update: dict = {"done": True}
        hint_box.end_run()
        applied = state.get("applied_all") or []
        if state.get("diagnosis_reply") and not applied:
            update["messages"] = [AIMessage(content=state["diagnosis_reply"], name="code")]
            if root and Path(root).is_dir():
                update["active_project_root"] = root
            return update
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
        diag = state.get("diagnosis") or {}
        if diag.get("checks"):
            body = f"**Kiểm tra trước khi sửa:**\n{diag['checks']}\n\n{body}"
        shots = [r["shot"] for r in state.get("check_results") or [] if r.get("shot")][-1:] or diag.get("shots") or []
        if shots:                                 # the page as it is now, or the game that was played to find the bug
            body += "\n\n" + "\n".join(f"Ảnh chụp: {p}" for p in shots)
        journal = state.get("journal") or []
        if len(journal) >= 2 and not went_well(state) and (state.get("repair_attempts") or diag or len(state.get("summary_log") or []) > 1):
            body += "\n\n**Nhật ký điều tra:**\n" + "\n".join(f"- {line}" for line in journal[-5:])
        update["messages"] = [AIMessage(content=f"{header}\n\n{body}" if header else body, name="code")]
        if root and Path(root).is_dir():
            update["active_project_root"] = root
        return update

    # ---- plan mode (plan.py) ---------------------------------------------------------------------
    def plan_admin(self, state: CodeState) -> dict:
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

    def plan_make(self, state: CodeState) -> dict:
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
            draft = self.ask_model("code_strong", plans.PlanDraft, prompt)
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

    def plan_approval(self, state: CodeState) -> dict:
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

    def plan_begin(self, state: CodeState) -> dict:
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

    def plan_step(self, state: CodeState) -> dict:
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

    def plan_done(self, state: CodeState) -> dict:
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
    def can_repair(self, state) -> bool:
        settings = _settings(state)
        return (not state.get("stalled")
                and state.get("repair_attempts", 0) < settings.max_repair_attempts
                and state.get("passes", 0) < _pass_cap(settings)
                and state.get("llm_calls", 0) < settings.max_llm_calls)

    def after_entry(self, state):
        return END if state.get("done") else "resolve"

    def after_resolve(self, state):
        if state.get("error"):
            return "report"
        if state.get("plan_cmd") in {"show", "cancel", "skip"}:
            return "plan_admin"
        return "plan_step" if state.get("plan_cmd") == "resume" else "gather"

    def after_gather(self, state):
        if state.get("read_pending"):
            return "read_code"
        if state.get("diagnosis_reply"):
            return "report"
        if state.get("repro_pending"):
            return "repro"
        return "plan_make" if state.get("plan_cmd") == "new" else "propose"

    def after_read_code(self, state):
        return "report" if state.get("diagnosis_reply") else "gather"

    def after_plan_make(self, state):
        return "report" if state.get("error") else "plan_approval"

    def after_plan_approval(self, state):
        return {"begin": "plan_begin", "revise": "plan_make"}.get(state.get("plan_cmd"), "report")

    def after_plan_step(self, state):
        return "gather" if state.get("plan_index", -1) >= 0 and not state.get("error") else "report"

    def after_plan_done(self, state):
        return "plan_step" if state.get("plan_index", -1) >= 0 else "report"

    def finished(self, state):
        """A round that needs nothing more: the end of the task, or of the current plan step."""
        return "plan_done" if state.get("plan_index", -1) >= 0 else "report"

    def after_propose(self, state):
        return "report" if state.get("error") else "validate"

    def after_validate(self, state):
        if state.get("error") or state.get("diagnosis_reply"):
            return "report"
        if state.get("next_action") == "ask":
            return "ask"
        if state.get("step_noop"):
            return "plan_done"
        if state.get("need_repair"):
            return "gather" if self.can_repair(state) else "report"
        return "approval"

    def after_approval(self, state):
        return "execute" if state.get("approved") else "report"

    def after_execute(self, state):
        if state.get("error"):
            return "report"
        if state.get("commands_wait"):
            return "commands"
        if state.get("need_repair"):
            return "gather" if self.can_repair(state) else "report"
        if state.get("next_action") == "continue":
            return "gather"
        if state.get("next_action") == "ask":
            return "ask"
        return self.finished(state)

    def after_ask(self, state):
        return "report" if state.get("stopped") else "gather"


def build_code_graph(llm_factory=None, backup_root: Path | None = None, checkpointer=None, researcher=None):
    """`researcher(query) -> (text, llm_requests)` serves the `research` tool (default: lite Research Agent)."""
    n = CodeNodes(llm_factory, backup_root, researcher)
    g = StateGraph(CodeState)
    for name, fn in (("entry", n.entry), ("resolve", n.resolve), ("gather", n.gather), ("propose", n.propose),
                     ("validate", n.validate), ("approval", n.approval), ("execute", n.execute), ("ask", n.ask),
                     ("commands", n.commands_node), ("report", n.report), ("plan_admin", n.plan_admin),
                     ("plan_make", n.plan_make), ("plan_approval", n.plan_approval), ("plan_begin", n.plan_begin),
                     ("plan_step", n.plan_step), ("plan_done", n.plan_done), ("repro", n.repro_node),
                     ("read_code", n.read_code)):
        g.add_node(name, fn)
    g.add_edge(START, "entry")
    g.add_conditional_edges("entry", n.after_entry, {END: END, "resolve": "resolve"})
    g.add_conditional_edges("resolve", n.after_resolve, {"report": "report", "gather": "gather",
                                                       "plan_admin": "plan_admin", "plan_step": "plan_step"})
    g.add_conditional_edges("gather", n.after_gather, {"plan_make": "plan_make", "propose": "propose", "report": "report",
                                                      "repro": "repro", "read_code": "read_code"})
    g.add_conditional_edges("read_code", n.after_read_code, {"report": "report", "gather": "gather"})
    g.add_edge("repro", "propose")
    g.add_edge("plan_admin", END)
    g.add_conditional_edges("plan_make", n.after_plan_make, {"report": "report", "plan_approval": "plan_approval"})
    g.add_conditional_edges("plan_approval", n.after_plan_approval, {"plan_begin": "plan_begin", "plan_make": "plan_make",
                                                                   "report": "report"})
    g.add_edge("plan_begin", "plan_step")
    g.add_conditional_edges("plan_step", n.after_plan_step, {"gather": "gather", "report": "report"})
    g.add_conditional_edges("plan_done", n.after_plan_done, {"plan_step": "plan_step", "report": "report"})
    g.add_conditional_edges("propose", n.after_propose, {"report": "report", "validate": "validate"})
    g.add_conditional_edges("validate", n.after_validate, {"report": "report", "gather": "gather", "approval": "approval",
                                                         "ask": "ask", "plan_done": "plan_done"})
    g.add_conditional_edges("approval", n.after_approval, {"execute": "execute", "report": "report"})
    g.add_conditional_edges("execute", n.after_execute, {"report": "report", "gather": "gather", "ask": "ask",
                                                       "commands": "commands", "plan_done": "plan_done"})
    g.add_conditional_edges("commands", n.after_execute, {"report": "report", "gather": "gather", "ask": "ask",
                                                        "commands": "commands", "plan_done": "plan_done"})
    g.add_conditional_edges("ask", n.after_ask, {"report": "report", "gather": "gather"})
    g.add_edge("report", END)
    # As a hub node the parent graph's checkpointer is used; standalone runs (evals) pass their own.
    return g.compile(checkpointer=checkpointer)
