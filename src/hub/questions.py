"""Classify the question an agent is waiting on (patch approval, project choice, menu...).

Agents ask with plain text (``interrupt(str)``) and take a short text answer. Interfaces that show
buttons or dialogs (Telegram, VS Code) need to know what kind of question it is: this is the one place
that reads the text markers. Pure functions, no UI imports.
"""
from __future__ import annotations

import re

APPROVAL, AGENT_QUESTION, MENU, CHOICE, TEXT = "approval", "agent_question", "menu", "choice", "text"
COMMAND = "command"          # the Code Agent asks to run commands (pip install, npm install, ...)
TOOL = "tool"                # the Chat agent asks to call an MCP tool (y / a = always / n)
FOLDER = "folder"            # a request names a folder not yet allowed: y / n (remembered)
PLAN = "plan"                # the Code Agent shows a plan: y / n, or typed changes (free text)
WEB = "web"                  # the Web, PC or Task Agent wants to do something serious: y / n, or typed changes
WEB_HAND = "web_hand"        # the Web Agent needs the user to do a step (sign in, CAPTCHA, pay): mở / xong / dừng
WEB_ASK = "web_ask"          # the Web Agent needs an information: free text
MAX_OPTIONS = 8
FILE_LINE = re.compile(r"^\s+[+~] \S", re.MULTILINE)
DIFF_PAGE = re.compile(r"Diff file (\d+)/(\d+)")
OPTION = re.compile(r"^\s*(\d{1,2})[.)]\s+(.+?)\s*$", re.MULTILINE)


def classify(question: str) -> str:
    text = question or ""
    if text.startswith("⚙️ Agent muốn chạy lệnh"):
        return COMMAND
    if text.startswith("🔌 Agent muốn dùng tool MCP"):
        return TOOL
    if text.startswith("🔐 Cho phép Agent Hub làm việc trong thư mục"):
        return FOLDER
    if text.startswith("📋 KẾ HOẠCH"):
        return PLAN
    if text.startswith(("🌐 Web Agent xin phép", "🖥 PC Agent xin phép", "🛠 Task Agent xin phép", "🧭 Agent quản lý xin phép")):
        return WEB
    if text.startswith(("🌐 Web Agent cần bạn làm bước này", "🖥 PC Agent cần bạn làm bước này")):
        return WEB_HAND
    if text.startswith(("🌐 Web Agent hỏi bạn", "🖥 PC Agent hỏi bạn", "🛠 Task Agent hỏi bạn", "🧭 Agent quản lý hỏi bạn")):
        return WEB_ASK
    if "y = áp dụng" in text:
        return APPROVAL
    if text.startswith("CODE AGENT hỏi bạn"):
        return AGENT_QUESTION
    if "Nhập 1/2/3" in text:
        return MENU
    if "0 để huỷ" in text or "0 để hủy" in text:
        return CHOICE
    return TEXT


def choice_options(question: str) -> list[tuple[int, str]]:
    """Numbered options of a CHOICE question, without the cancel entry."""
    return [(int(n), label) for n, label in OPTION.findall(question or "") if int(n) > 0][:MAX_OPTIONS]


_CANCEL_ANSWER = {APPROVAL: "n", COMMAND: "n", TOOL: "n", FOLDER: "n", CHOICE: "0", MENU: "0", WEB: "n", WEB_HAND: "dừng",
                  WEB_ASK: "dừng"}
_SHORT_NO = {"n", "no", "không", "khong", "huỷ", "hủy", "huy", "thôi", "cancel", "từ chối", "bỏ qua", "0"}


def _names_an_option(question: str, value: str) -> bool:
    """A typed answer that is one of the listed choices ("agent hub", "desktop")."""
    from .schedules import fold
    said = fold(value)
    for _n, label in choice_options(question):
        name = fold(re.split(r"\s+[—-]\s+", label)[0])
        if name and (name in said or said in name):
            return True
    return False


def looks_like_answer(kind: str, text: str, question: str = "") -> bool:
    """Is a typed message an answer to the pending question, or a new request?

    Approval, project choice and menus take short answers ("y", "2", "agent hub", a path); a long
    sentence typed while one of them is pending is a new request. Free-text questions take anything."""
    value = " ".join((text or "").split())
    if kind not in _CANCEL_ANSWER or not value:
        return True
    if value.casefold() in _SHORT_NO:
        return True
    first = value.split()[0]
    if first.startswith("/") and "/" not in first[1:]:       # "/code ...", "/qa ...": a new request
        return False
    if kind in {WEB, WEB_HAND, WEB_ASK}:                     # corrections and answers in the user's own words
        return True
    if kind == CHOICE and (re.match(r"^[A-Za-z]:[\\/]|^~|^\.|^/", value) is not None):     # a folder path
        return True
    if kind == CHOICE and question and len(value.split()) > 2:     # "tạo file ra desktop" is no answer to "ở đâu? 1. …"
        return _names_an_option(question, value)
    limit = {APPROVAL: 3, COMMAND: 3, TOOL: 3, FOLDER: 3, CHOICE: 5, MENU: 3}[kind]
    return len(value.split()) <= limit and len(value) <= 80


def cancel_answer(kind: str) -> str | None:
    """The answer that dismisses a pending question without doing anything (None: cannot be dismissed)."""
    return _CANCEL_ANSWER.get(kind)
