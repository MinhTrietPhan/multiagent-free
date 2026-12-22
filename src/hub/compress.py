"""`/compress`: fold the old turns of a long conversation into one summary.

The graph state of a thread keeps every message, while agents only show the model the last few turns
(``render_history``): older turns were simply dropped. ``/compress`` replaces them with ONE summary message
(name ``summary``) that every agent puts at the top of its history block, keeps the newest turns as they are,
and trims the checkpoint on disk. The readable SQLite history is untouched: ``/recall`` still finds everything.

* ``/compress``            summary written by code from the old turns (0 requests)
* ``/compress ai``         summary written by the model (1 request; falls back to the code summary on error)
* ``/compress giữ 6``      keep the 6 newest turns verbatim (default ``HUB_COMPRESS_KEEP`` = 4)
"""
from __future__ import annotations

import os
import re

from langchain_core.messages import AIMessage, HumanMessage, RemoveMessage

from .faults import swallowed

SUMMARY_NAME = "summary"
MAX_SUMMARY = 3000
_KEEP = re.compile(r"(?:giữ|giu|keep)\s+(\d+)", re.IGNORECASE)


def _keep_turns(arg: str) -> int:
    match = _KEEP.search(arg or "")
    raw = match.group(1) if match else os.getenv("HUB_COMPRESS_KEEP", "4")
    try:
        return max(1, min(20, int(raw)))
    except ValueError:
        return 4


def _text(message) -> str:
    content = getattr(message, "content", "")
    if isinstance(content, list):
        return "\n".join(b.get("text", "") if isinstance(b, dict) else str(b) for b in content)
    return str(content)


def _size(messages) -> int:
    return sum(len(_text(m)) for m in messages)


def _split(messages: list) -> tuple[list[list], list]:
    """(turns, lead): each turn starts at a human message; ``lead`` = messages before the first one."""
    turns: list[list] = []
    lead: list = []
    for message in messages:
        if getattr(message, "type", "") == "human":
            turns.append([message])
        elif turns:
            turns[-1].append(message)
        else:
            lead.append(message)
    return turns, lead


def extractive_summary(old: list, previous: str = "", limit: int = MAX_SUMMARY) -> str:
    """One line per old turn (question -> the informative lines of the answer), newest kept when over budget."""
    from .agents.qa.history import _clip, digest_answer
    turns, _lead = _split(old)
    lines = []
    for turn in turns:
        question = _clip(" ".join(_text(turn[0]).split()), 160)
        answers = [m for m in turn[1:] if getattr(m, "type", "") == "ai" and getattr(m, "name", None) != SUMMARY_NAME]
        answer = " | ".join(f"[{getattr(a, 'name', None) or 'hub'}] {digest_answer(_text(a), 220)}" for a in answers
                            if _text(a).strip())
        lines.append(f"- {question}" + (f" → {answer}" if answer else ""))
    head = [f"(Tóm tắt trước đó) {_clip(' '.join(previous.split()), 900)}"] if previous else []
    body, dropped = list(lines), 0
    while body and len("\n".join(head + body)) > limit:
        body.pop(0)                         # the oldest lines go first
        dropped += 1
    if dropped:
        body.insert(0, f"(… {dropped} lượt rất cũ đã bỏ; tìm lại bằng /recall)")
    return "\n".join(head + body)


def _ai_summary(text: str, llm_factory) -> str:
    from .model_router import get_llm
    prompt = ("Tóm tắt phần đầu của một cuộc hội thoại giữa người dùng và trợ lý để trợ lý làm việc tiếp. "
              "Tối đa 15 gạch đầu dòng, tiếng Việt, ngắn gọn. Giữ: mục tiêu của người dùng, quyết định đã chốt, "
              "tên file / hàm / lệnh / số liệu quan trọng, việc còn dở. Bỏ lời chào và chi tiết thừa.\n\n" + text)
    reply = (llm_factory or get_llm)("chat").invoke([HumanMessage(prompt)])
    return _text(reply).strip()


def _writer(app, messages: list) -> str | None:
    """Node to record the update as: one that ends the run, so the thread is not left with a pending next step
    (left to LangGraph, the hub graph would queue the supervisor)."""
    nodes = set(getattr(app, "nodes", {}) or {})
    names = [getattr(m, "name", None) for m in reversed(messages) if getattr(m, "type", "") == "ai"]
    for name in [*names[:1], "qa", "orchestrator"]:
        if name in nodes and name not in {"chat", "supervisor"}:
            return name
    return None


def compress_thread(app, config: dict, arg: str = "", llm_factory=None) -> str:
    """Fold the old turns of the thread in ``config`` into one summary message; returns the report."""
    from .checkpoint import compact_thread, pending_interrupt
    if pending_interrupt(app, config) is not None:
        return "Đang có câu hỏi của agent chờ trả lời: trả lời hoặc gửi yêu cầu khác trước, rồi /compress."
    try:
        messages = list(app.get_state(config).values.get("messages", []))
    except Exception:
        swallowed()
        messages = []
    keep = _keep_turns(arg)
    turns, lead = _split(messages)
    if len(turns) <= keep:
        return f"Hội thoại còn ngắn ({len(turns)} lượt): chưa cần nén. Lịch sử giữ nguyên {keep} lượt gần nhất."
    old = lead + [m for turn in turns[:-keep] for m in turn]
    previous = "\n".join(_text(m) for m in old if getattr(m, "name", None) == SUMMARY_NAME)
    summary = extractive_summary([m for m in old if getattr(m, "name", None) != SUMMARY_NAME], previous)
    how = "tóm tắt bằng code, 0 request"
    if re.search(r"\bai\b", arg or "", re.IGNORECASE):
        try:
            written = _ai_summary(summary, llm_factory)
            if written:
                summary, how = written[:MAX_SUMMARY], "model viết tóm tắt, 1 request"
        except Exception as exc:                  # quota, network: the code summary is still good
            how = f"model lỗi ({type(exc).__name__}), dùng tóm tắt bằng code"
    ids = [m.id for m in old if getattr(m, "id", None)]
    if not ids:
        return "Không nén được: tin nhắn cũ không có id (checkpoint quá cũ). Dùng /reset để bắt đầu lại."
    # Same id as the first old message: the summary takes its place at the top (add_messages replaces in place).
    update = [AIMessage(content=summary, name=SUMMARY_NAME, id=ids[0])] + [RemoveMessage(id=i) for i in ids[1:]]
    app.update_state(config, {"messages": update}, as_node=_writer(app, messages))
    thread = (config.get("configurable") or {}).get("thread_id")
    compact_thread(getattr(app, "checkpointer", None), thread)
    before = _size(messages)
    after = _size(app.get_state(config).values.get("messages", []))
    old_turns = len(turns) - keep
    sizes = f" Hội thoại trong bộ nhớ agent: {before:,} → {after:,} ký tự." if after < before else ""
    return (f"🗜️ Đã nén {old_turns} lượt cũ thành 1 bản tóm tắt ({len(summary)} ký tự; {how}), giữ nguyên {keep} "
            f"lượt gần nhất.{sizes}\n"
            "Mọi agent đọc bản tóm tắt ở đầu lịch sử. Lịch sử đầy đủ vẫn tìm được bằng /recall.")
