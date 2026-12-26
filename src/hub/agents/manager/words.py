"""Which messages are a job for the Manager Agent (0 requests). Careful: everything another agent does well alone stays there."""
from __future__ import annotations

import re

from ...schedules import fold

_COUNT = {"hai": 2, "ba": 3, "bon": 4, "may": 2, "nhieu": 3, "vai": 2, "cac": 2}
_HELPERS = re.compile(r"\b(?:nho|cho|dung|de|goi|giao(?: cho)?) (?P<count>\d|hai|ba|bon|may|nhieu|vai|cac) (?:con )?agents?(?: phu)?\b")
_THEN = re.compile(r"[\s,;.]+(?:(?:roi|xong|va|sau do|neu|thi)[\s,]+)*(?:(?:hay|ban|moi)\s+)?(?:so (?:sanh )?(?:lai|(?:hai |2 |cac |ca hai )?ket qua|voi nhau|xem)|doi chieu|phan xu|trai nhau|(?:ket qua )?khac nhau|neu (?:hai|2|chung|ket qua)|cai nao dung|ai dung|ben nao dung)\b.*$")
_LEAD = re.compile(r"^(?:phu\s+)?(?:(?:cung|rieng|doc lap|khac nhau|song song|cung luc|moi (?:con|agent|dua)(?: mot (?:nguon|noi))?|di|giup toi)\s+)*(?:(?:tra cuu|tra|tim hieu|tim|nghien cuu|tra loi|kiem tra|xem)\b(?: (?:giup toi|cau|cau hoi|xem|cho toi|ve))*[\s:,]*)?")
_SOURCE = re.compile(r"https?://\S+|\.(?:txt|md|docx|pdf|csv|json|log|html?)\b", re.IGNORECASE)
_ASKED_BY_NAME = re.compile(r"\b(?:agent quan ly|manager agent)\b")
_ASKS_ABOUT = re.compile(r"\b(?:la gi|la sao|the nao|hoat dong|lam duoc gi|co (?:khong|chua)|chua co)\b|\?")

# The kinds of work a step can be; a job for the manager has three different ones, one after the other.
_KINDS = {
    "web": r"(?:tra (?!loi)|tra cuu|nghien cuu|tim hieu|tim (?:tin|thong tin|gia|tren mang)|doc trang|so sanh .* tren mang|xem gia)",
    "read": r"(?:doc (?:file|cac file|noi dung file|tai lieu)|phan tich file|tinh .* trong file|mo file .* (?:doc|xem))",
    "save": r"(?:luu|ghi|xuat|viet|tao)\b.* (?:file|word|excel|docx|xlsx|markdown)\b",
    "remind": r"(?:nhac|dat (?:lich|nhac|hen)|hen gio|moi (?:sang|ngay|tuan) .* (?:gui|nhac))\b",
    "code": r"(?:sua code|viet (?:script|ham|code|chuong trinh)|chay test|sua loi)",
    "git": r"(?:commit|push|tao nhanh|mo pull request)\b",
    "app": r"(?:mo|vao) (?:ung dung|zalo|word|excel|messenger|chrome)\b|nhan (?:tin )?cho\b",
    "tidy": r"(?:sap xep|don dep|doi ten|chuyen) .*(?:file|thu muc|anh)\b",
}
_STEP = re.compile(r"\s*(?:[,;.\n]|\b(?:roi|sau do|xong thi|xong|tiep theo|cuoi cung|va)\b)\s*")
_ORDER = re.compile(r"\b(?:roi|sau do|xong|tiep theo|cuoi cung)\b")


def helpers(request: str) -> tuple[int, str]:
    """"nhờ 2 agent cùng tra giá vàng rồi so, trái nhau thì phân xử" → (2, "giá vàng"); (0, "") when it is no such thing."""
    text = " ".join(request.split())
    plain = fold(text)
    found = _HELPERS.search(plain)
    if not found or len(plain) != len(text):
        return 0, ""
    rest = plain[found.end():]
    if not (then := _THEN.search(rest)) and not re.match(r"\s+(?:cung|doc lap|rieng)\b", rest):
        return 0, ""
    start = found.end() + 1
    start += _LEAD.match(plain[start:]).end()
    named = len(_SOURCE.findall(text)) >= 2                   # two files, two links: what to compare is said after "rồi so"
    question = text[start:found.end() + then.start() if then and not named else None].strip(" ,;.:")
    count = int(found["count"]) if found["count"].isdigit() else _COUNT[found["count"]]
    return (min(4, max(2, count)), question) if len(question.split()) >= 2 else (0, "")


def kinds(request: str) -> list[str]:
    """The different kinds of work, in order."""
    out: list[str] = []
    for part in _STEP.split(" ".join(fold(request).split())):
        for name, pattern in _KINDS.items():
            if re.match(rf"(?:(?:hay|ban|giup|toi|cho|minh)\s+)*{pattern}", part) and name not in out:
                out.append(name)
                break
    return out


def wants_manager(request: str) -> bool:
    plain = " ".join(fold(request).split())
    if len(plain) > 1500 or plain.startswith("/"):
        return False
    if helpers(request)[0]:
        return True
    if _ASKED_BY_NAME.search(plain) and not _ASKS_ABOUT.search(plain):
        return len(plain.split()) >= 5
    return "?" not in request and bool(_ORDER.search(plain)) and len(kinds(request)) >= 3
