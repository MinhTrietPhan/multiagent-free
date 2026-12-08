"""Inline buttons for the questions agents ask on Telegram (patch approval, project choice, menus).

A button only sends the same short text the user could type ("y", "n", "diff 2", "1"...), so the agent
flow is unchanged. Every button carries a token of the exact question it was shown with: a button left
over from an earlier question (an old patch, a diff page already answered) is refused, so tapping an old
"✅ Áp dụng" can never approve a different patch than the one on screen.

Pure functions only (no telegram import): tested without the bot.
"""
from __future__ import annotations

import hashlib
import re

PREFIX = "a"                 # callback_data = "a|<token>|<answer>" (Telegram limit: 64 bytes)
MAX_OPTIONS = 8
_FILE_LINE = re.compile(r"^\s+[+~] \S", re.MULTILINE)
_DIFF_PAGE = re.compile(r"Diff file (\d+)/(\d+)")
_OPTION = re.compile(r"^\s*(\d{1,2})[.)]\s+(.+?)\s*$", re.MULTILINE)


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
    if "y = áp dụng" in text:                                   # code agent: approval prompt or diff page
        rows = [[("✅ Áp dụng", "y"), ("❌ Huỷ", "n")]]
        page = _DIFF_PAGE.search(text)
        if page:
            current, total = int(page.group(1)), int(page.group(2))
            if total > 1:
                nxt = current % total + 1
                rows.append([(f"📄 Diff file {nxt}/{total}", f"diff {nxt}")])
        elif _FILE_LINE.search(text):
            rows.append([("📄 Xem diff đầy đủ", "diff 1")])
        return rows
    if text.startswith("CODE AGENT hỏi bạn"):                   # free-text answer; only "stop" is a button
        return [[("⏹ Dừng (giữ phần đã làm)", "dừng")]]
    if "Nhập 1/2/3" in text:                                     # context agent menu
        return [[("1 · map", "1"), ("2 · balanced", "2"), ("3 · full", "3")]]
    if "0 để huỷ" in text or "0 để hủy" in text:                 # numbered choice (e.g. which project)
        options = [(int(n), label) for n, label in _OPTION.findall(text) if int(n) > 0][:MAX_OPTIONS]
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
