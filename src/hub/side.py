"""A question answered while another agent works ("mấy giờ rồi", "tìm giá vàng" during a long /code).

The interface runs such a message in ``beside(turn)``. Only agents that read and answer may take it (``ALLOWED``). When
it turns out to be work that changes something, the graph ends at its "later" node and the interface gets ``Later``: the
request to send again once the running work is over, so two agents never write files at the same time.

A patch that waits for the user's yes counts as such work (``Turn.waits``): a question about something else does not
cancel it.
"""
from __future__ import annotations

import re
from contextlib import contextmanager
from contextvars import ContextVar

from .cancel import Turn
from .questions import APPROVAL, COMMAND

KEPT = {APPROVAL, COMMAND}              # questions that stay while the user talks about something else
ALLOWED = {"chat", "qa", "research", "search"}
NAMES = {"code": "Code Agent", "run": "Run Agent", "git": "Git Agent", "research": "Research", "web": "Web Agent", "pc": "PC Agent", "task": "Task Agent", "manager": "Agent quản lý"}
_during: ContextVar[Turn | None] = ContextVar("hub_beside", default=None)


class Later(str):
    """Not done yet: the request, to send again when the work that is running is over."""

    label: str

    def __new__(cls, request: str, label: str = ""):
        self = super().__new__(cls, request)
        self.label = " ".join((label or request).split())[:80]
        return self


@contextmanager
def beside(turn: Turn):
    token = _during.set(turn)
    try:
        yield
    finally:
        _during.reset(token)


def during() -> Turn | None:
    """The work that goes on while this turn is answered; None in an ordinary turn."""
    return _during.get()


def must_wait(agent: str) -> bool:
    return during() is not None and agent not in ALLOWED


def _so_far(turn: Turn) -> str:
    """What the conversation says about work that is not over: for a patch that waits, what it changes."""
    return f"(đề xuất, CHƯA áp dụng, đang chờ người dùng duyệt)\n{turn.step[:3000]}" if turn.waits else "(đang làm, chưa xong)"


def conversation(store, thread: str, running: Turn | None = None) -> list:
    """The saved messages of a conversation, and the request that is being worked on in it."""
    from langchain_core.messages import AIMessage, HumanMessage
    messages = [HumanMessage(m["content"]) if m["role"] == "user" else AIMessage(m["content"], name=m.get("agent"))
                for m in store.load_history(thread)]
    if running and (running.label or running.waits):
        messages += [HumanMessage(running.label or "(yêu cầu sửa code trước đó)"), AIMessage(_so_far(running), name=running.agent or None)]
    return messages


def unseen(store, thread: str, known: list, most: int = 12) -> list:
    """The saved turns that came after the last one the graph knows: answers of commands (/niche, /viral…) are saved, but wait
    in memory for the next turn, and are lost with it when the hub is closed."""
    from langchain_core.messages import AIMessage, HumanMessage
    rows = store.load_history(thread, 2 * most)
    asked = [str(m.content) for m in known if getattr(m, "type", "") == "human"][-2 * most:]
    after = 0
    if known:
        seen = [n for n, row in enumerate(rows) if row["role"] == "user" and any(row["content"].strip() and row["content"].strip() in text for text in asked)]
        if not seen:                                                 # shortened by /compress, or much older: nothing to go by
            return []
        after = seen[-1] + 2
    return [HumanMessage(r["content"]) if r["role"] == "user" else AIMessage(r["content"][:2000], name=r.get("agent")) for r in rows[after:]]


def _time(seconds: float) -> str:
    minutes, rest = divmod(int(seconds), 60)
    return f"{minutes} phút {rest} giây" if minutes else f"{rest} giây"


def describe(turn: Turn) -> str:
    """"Code Agent đang làm «thêm nút xoá» · 2 phút 5 giây · Chạy test"."""
    who = NAMES.get(turn.agent, "Hub")
    if turn.waits:
        return f"Bản sửa{f' «{turn.label}»' if turn.label else ''} vẫn đang chờ bạn duyệt."
    return " · ".join(filter(None, (f"{who} đang làm «{turn.label}»" if turn.label else f"{who} đang làm việc", _time(turn.seconds), turn.step)))


def facts() -> str:
    """For the chat agent: what is going on behind this answer."""
    turn = during()
    if turn and turn.waits:
        return f"[Hệ thống] {describe(turn)} Nó CHƯA được áp dụng; đừng nói là đã sửa xong."
    return f"[Hệ thống] Đang chạy nền, CHƯA xong: {describe(turn)}. Đừng nói việc này đã xong; bạn không dừng hay đổi được nó." if turn else ""


_PROGRESS = re.compile(
    r"(?:(?:code agent|agent|no|bot|hub|viec (?:do|kia|nay)|cai (?:do|kia)) )?(?:(?:dang )?(?:lam|chay|sua|viet|code|tao) )?"
    r"(?:(?:toi|den) (?:dau|buoc nao|khuc nao)(?: roi)?|(?:gan |sap )?xong chua|(?:sao|the nao) roi|con (?:lau|bao lau)(?: nua)?(?: khong| ko| k)?"
    r"|dang lam gi)(?: (?:vay|the|a|ha|nhi|ban|roi|do))*")


def asks_progress(text: str) -> bool:
    """"tới đâu rồi", "xong chưa": about the running work, answered without a model."""
    from .schedules import fold
    return _PROGRESS.fullmatch(fold(" ".join((text or "").split())).strip(" .!?")) is not None


def progress_text(turn: Turn, waiting: list[str]) -> str:
    lines = [f"{'⏸' if turn.waits else '⏳'} {describe(turn)}"]
    if waiting:
        lines.append("Đang xếp hàng: " + ", ".join(f"«{w}»" for w in waiting))
    return "\n".join([*lines, "Dừng hết: /stop"])


def queued_text(label: str, turn: Turn | None, ahead: int, waits: bool = False) -> str:
    if waits:
        return f"📥 Đã xếp hàng «{label}». Bản sửa trước còn chờ bạn duyệt: bạn bấm Duyệt hoặc Huỷ ở tin đó, xong tôi làm việc này ngay."
    first = f"📥 Đã xếp hàng «{label}»" + (f", sau {ahead} việc khác" if ahead else "") + "."
    return first + (f"\n⏳ {describe(turn)}. Xong tôi làm ngay." if turn else "")
