"""Inline buttons for the questions agents ask on Telegram (patch approval, project choice, menus).

A button only sends the same short text the user could type ("y", "n", "diff 2", "1"...), so the agent
flow is unchanged. Every button carries a token of the exact question it was shown with: a button left
over from an earlier question (an old patch, a diff page already answered) is refused, so tapping an old
"✅ Áp dụng" can never approve a different patch than the one on screen.

Pure functions only (no telegram import): tested without the bot.
"""
from __future__ import annotations

import hashlib

from ...questions import (APPROVAL, AGENT_QUESTION, CHOICE, COMMAND, FOLDER, PLAN, TOOL, WEB, WEB_ASK, WEB_HAND, DIFF_PAGE as _DIFF_PAGE, FILE_LINE as _FILE_LINE,
                          MENU, choice_options, classify)

PREFIX = "a"                 # callback_data = "a|<token>|<answer>" (Telegram limit: 64 bytes)


def question_token(question: str) -> str:
    return hashlib.sha1(question.encode("utf-8", "replace")).hexdigest()[:10]


def encode(answer: str, token: str) -> str:
    data = f"{PREFIX}|{token}|{answer}"
    if len(data.encode("utf-8")) > 64:
        raise ValueError(f"callback_data quá dài: {answer!r}")
    return data


def decode(data: str) -> tuple[str, str] | None:
    """'a|<token>|<answer>' -> (token, answer); anything else -> None."""
    parts = (data or "").split("|", 2)
    if len(parts) != 3 or parts[0] != PREFIX or not parts[1] or not parts[2]:
        return None
    return parts[1], parts[2]


def buttons_for(question: str) -> list[list[tuple[str, str]]]:
    """Rows of (label, answer) for a pending agent question; [] when typing is the only sensible answer."""
    text = question or ""
    kind = classify(text)
    if kind == APPROVAL:                                        # code agent: approval prompt or diff page
        rows = [[("✅ Áp dụng", "y"), ("❌ Huỷ", "n")]]
        page = _DIFF_PAGE.search(text)
        if page:
            current, total = int(page.group(1)), int(page.group(2))
            if "diff tiếp = " in text.rsplit("Trả lời:", 1)[-1]:
                rows.append([("📄 Xem phần sau", "diff tiếp")])
            if total > 1:
                nxt = current % total + 1
                rows.append([(f"📄 Diff file {nxt}/{total}", f"diff {nxt}")])
        elif _FILE_LINE.search(text):
            rows.append([("📄 Xem diff đầy đủ", "diff 1")])
        return rows
    if kind == PLAN:                                             # code agent plan: approve, cancel or type changes
        return [[("▶ Làm theo kế hoạch", "y"), ("❌ Huỷ", "n")]]
    if kind == FOLDER:                                           # a folder not allowed yet (remembered once allowed)
        return [[("✅ Cho phép", "y"), ("❌ Không", "n")]]
    if kind == COMMAND:                                          # code agent wants to run pip/npm/...
        return [[("▶ Cho phép", "y"), ("Bỏ qua", "n")]]
    if kind == TOOL:                                             # chat agent wants to call an MCP tool
        return [[("▶ Cho phép", "y"), ("✓ Luôn cho phép", "a")], [("Bỏ qua", "n")]]
    if kind == AGENT_QUESTION:                   # free-text answer; only "stop" is a button
        return [[("⏹ Dừng (giữ phần đã làm)", "dừng")]]
    if kind == WEB:                                              # web agent: send this form?
        return [[("✅ Đồng ý", "y"), ("❌ Không", "n")]]
    if kind == WEB_HAND:                                         # web agent: a step only the user does
        return [[("🖥 Mở cửa sổ", "mở"), ("✅ Xong", "xong")], [("⏹ Dừng", "dừng")]]
    if kind == WEB_ASK:
        return [[("⏹ Dừng", "dừng")]]
    if kind == MENU:                                             # context agent menu
        return [[("1 · map", "1"), ("2 · balanced", "2"), ("3 · full", "3")]]
    if kind == CHOICE:                                           # numbered choice (e.g. which project)
        options = choice_options(text)
        if not options:
            return [[("✖ Huỷ", "0")]]
        rows, row = [], []
        for number, label in options:
            name = label.split(" — ", 1)[0]                     # "agent-hub — D:\\code\\agent-hub" -> name
            row.append((f"{number}. {name[:28]}", str(number)))
            if len(row) == 2:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
        rows.append([("✖ Huỷ", "0")])
        return rows
    return []
