"""State of the code-agent subgraph.

Shared with HubState: `messages`, `active_project_root`. Everything else is run-scoped and is reset
by the `entry` node, so a new /code request never inherits data from a previous one.
Only JSON-friendly values are stored so any LangGraph checkpointer can persist them.
"""
from typing import Annotated, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages


class CodeState(TypedDict, total=False):
    messages: Annotated[list[AnyMessage], add_messages]
    active_project_root: str

    talk: str               # earlier turns and the last change in this project (followup.py), for the proposal prompt
    request: str            # user request (agent prefix already stripped by CLI/Telegram)
    kind: str               # create | modify | refactor | debug | test
    project_root: str
    settings: dict          # CodeSettings as dict, frozen for this run
    tool_calls: int         # reads, searches, LLM calls and commands spent so far
    llm_calls: int          # Gemini requests spent by this task (capped by settings.max_llm_calls)
    focus_lines: dict       # {rel: [line numbers]} from the last failing check, used to slice files for the repair
    recipes: list[dict]     # learned recipes (.hub/skills) matching the request: preloaded files
    skills: list[str]       # names of the installed skills that fit the request (hub.skills.use)
    skill_text: str         # what the prompt gets of them
    findings: list[str]     # Python review: new definitions that look unregistered
    learned: str            # recipe written after a successful run (relative path)
    repair_attempts: int    # repair rounds used (validation failures and failed checks share it)

    context: str            # text sent to Gemini
    context_files: list[str]
    explore_log: list[str]  # tool calls the model made in the tool loop (shown in approval/report)
    touched: list[str]      # files already changed in this run (re-read first when repairing)
    feedback: str           # why the previous proposal was rejected / failed
    diagnosis: dict         # real errors found before the first proposal (diagnose.py): found, rerun, smoke, checks
    diagnosis_reply: str    # report-only / nothing found: the reply, without any request
    read_pending: bool      # no check found anything: the read_code node looks for logic bugs (bughunt.py, 1 request)
    repro_pending: bool     # a described logic bug no check shows: the repro node writes a script first
    web_notes: list[str]    # [question, what the web said] read before the first line of code: repairs need it too
    journal: list[str]      # investigation log: what was established / ruled out, each repair and its result
    hints: list[str]        # messages the user sent while the agent was working (read at each pass)
    escalated: str          # model key used after the repairs got stuck with the first one ("" = not escalated)
    failure_counts: list[int]  # number of failing checks after each attempt: shrinking = progress (extra budget)
    budget_bonus: int       # extra repair attempts granted because the repairs were making progress
    dry_run: dict           # checks run on the DRAFT patch in a copy of the project, before approval
    not_tried: str          # why some of the draft's code was not run ("" = tried): no sandbox (gate.py). Then you are asked
    unseen: bool            # the patch applied last was not shown to you (auto repair, plan step): it stays in the sandbox
    review_notes: list[str] # second model's remarks on a large patch (optional, 1 request)
    model_key: str
    proposal_model: str          # model that wrote the proposal (lite models get stricter checks)

    proposal: dict          # Proposal.model_dump()
    changes: list[dict]     # validated changes (full new text + diff), not yet applied
    diff_text: str
    warnings: list[str]
    checks_plan: list[list[str]]

    approved: bool
    cancelled: bool
    applied_all: list[dict]     # {path, action, added, removed}, merged across rounds
    backup_dirs: list[str]
    check_results: list[dict]
    round: int              # current work round (1-based)
    passes: int             # propose passes so far (bounded: stays inside LangGraph's recursion limit)
    base_request: str       # what the user originally asked
    round_goal: str         # what this round is for (follow-up rounds)
    read_next: list[str]    # files the review step wants read in the next round
    summary_log: list[dict] # {round, files, summary} per applied round
    next_action: str        # "", "continue" or "ask" (decided by the review step)
    pending_question: str
    stopped: bool           # user ended the run at a follow-up question
    need_repair: bool
    last_errors: list[str]
    notes: list[str]
    done: bool
    error: str
    new_project: bool       # project_root is a NEW folder, created by the first apply (after approval)
    commands_plan: list[dict]    # commands.Command dicts for this round (tier auto/ask/deny)
    command_results: list[dict]  # results of the commands run so far (all rounds)
    commands_wait: bool     # execute -> commands node: some commands need the user's permission
    retry_commands: list[str]    # smoke runs to repeat after a repair that brought no commands of its own
    approved_scope: list[str]    # files of the patches YOU approved in this round: repairs inside them apply unasked
    auto_applied: bool      # approval was skipped for this patch (a repair inside approved_scope)
    auto_repairs: list[dict]     # {by, files, added, removed, diff} for every fix applied without asking
    group_id: str           # backup id of the round's first apply: /undo rolls back the whole chain
    failure_sig: str        # normalized last failure: the same failure twice in a row stops the repairs
    failure_trail: list[list]    # [what failed, how many errors] of every try in this round: a new error = got past the old one
    stalled: str            # why repairs stopped early (no progress)
    plan_cmd: str           # /code plan: "new" | "show" | "cancel" | "skip" | "resume" ("" = a normal task)
    plan: dict              # the plan being made or worked through (plan.py), saved in the hub's data dir
    plan_feedback: str      # the user's changes to the proposed plan (one more request to revise it)
    plan_revisions: int
    plan_index: int         # step being worked on (-1 = none)
    step_files: list[str]   # files changed by the current step (committed when it is done)
    step_noop: str          # the step needed no change (already covered by an earlier one): why
    step_log_start: int     # summary_log entries before the current step
