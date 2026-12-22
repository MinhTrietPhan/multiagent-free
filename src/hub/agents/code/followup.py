"""What came before this message: the conversation, and the last change the agent made in this project (0 requests).

"vẫn chưa được", "bỏ cái đó đi", "à nhầm, 8% thôi" mean nothing alone. The Code Agent used to get only the newest
message, so after "xong" it met every complaint as a stranger: it could not know what it had changed a minute ago, and
tried the same fix again. The proposal prompt now carries the last turns and the diff of the last change.

``complains`` recognises a message saying that something does not work, in the user's own words, with or without
Vietnamese accents. Such a message is work for the Code Agent (not a question to answer), and it starts from evidence:
run the program, open the page, play the game (diagnose.py).
"""
from __future__ import annotations

import difflib
import re
from datetime import datetime, timedelta
from pathlib import Path

from ...schedules import fold
from .undo import chain, list_backups

TALK_TURNS, TALK_CHARS = 3, 3500
DIFF_CHARS = 5000
RECENT = timedelta(hours=24)

# --------------------------------------------------------------------------- complaints
# All on accent-free text. "không bấm được", "ko ăn được táo"; not "tôi không biết làm được không" (not about the program)
_NO = r"(?:khong|ko|hong|chua|chang|kg)"
_NOT_MINE = r"(?!\s+(?:biet|can|muon|phai|nen|dung|lien|co the|hieu|ro)\b)"
_BROKEN = re.compile("|".join((
    rf"\b{_NO}\b{_NOT_MINE}(?:\s+\w+){{1,3}}?\s+(?:duoc|dc|noi)\b",
    rf"\b{_NO}\s+(?:thay|hien|co|bi|ra|doi|nhan)\s+(?:gi|ca)\b",
    rf"\b{_NO}\s+(?:hoat dong|chay|phan hoi|phan ung|hien|len|luu|nhan|cap nhat|an thua|dung|tang|giam|mo|tat|di chuyen)\b",
    rf"^(?:van\s+)?{_NO}\s+(?:duoc|dc|on)\b|\bvan\s+vay\b",
    r"\b(?:van|cung)\s+(?:chua|khong|ko|con|bi|loi|y|the|nhu cu|nhu vay)\b",
    r"\b(?:bi|dang|con)\s+(?:loi|sai|do|dung|lag|treo|mat|lech|vo|giat|hong|ket|trang|den|de len|tran|nguoc|nham)\b",
    r"\b(?:ra|tinh|hien|chay|in|bao|dem|cong|tru)\s+(?:bi\s+)?(?:sai|loi|nham|lech)\b",
    r"\bdung\s+(?:im|yen|hinh|cung)\b|\bmat\s+(?:tieu|luon|roi|het)\b|\bde\s+(?:len|chong)\b",
    r"\b(?:sai|loi|hong|te|xau)\s+(?:roi|vay|het|bet|nang|kia|ma)\b",
    r"\b(?:tu|bi)\s+(?:tat|thoat|dong|van)\b|\btat\s+(?:lien|ngay|luon)\b|\bvan\s+ra\b|\bcrash\b",
    r"\b(?:nhap|bam|go|dien|chon)\s+sai\b.{0,30}\bvan\b",
    r"\b(?:does ?n.?t|does not|won.?t|not)\s+work",
)))
# Orders for something new, and questions about how things are, are not complaints even with such a word inside
_ORDER = re.compile(r"^(?:(?:hay|ban|giup|cho|toi|minh|em|voi|a|à|ok|oke|roi|gio|bay gio)\s+)*"
                    r"(?:them|tao|viet|doi|xoa|bo|lam|thay|chuyen|tach|gop|cai thien|nang cap|refactor|implement|add)\b")
_HOW = re.compile(r"\b(?:la gi|nhu the nao|the nao|cach nao|lam sao de|co nen|bao nhieu|o dau|khi nao)\b")


def complains(text: str) -> bool:
    """The user says that the program does not do what it should."""
    said = " ".join(fold(text).split())
    if not said or len(said) > 1500 or _ORDER.match(said) or _HOW.search(said):
        return False
    return bool(_BROKEN.search(said))


# "thôi trả lại như cũ đi", "hoàn tác lần vừa rồi": the whole last change goes, nothing else is asked
_TINY = r"(?:thoi|a|u|uh|um|o|ok|oke|ma|the|vay|hay|ban|giup|gium|cho|toi|minh|em|di|nhe|nha|luon|lai|voi|dum|ho|khong|thich|xau|qua|te|nay|do|roi|nua)"
_BACK = re.compile(rf"(?:{_TINY}[ ,.!]+)*(?:"
                   r"(?:hoan tac|undo|revert|rollback)(?: (?:lai|cai|lan|thay doi|sua doi|code|vua roi|vua nay|vua sua|gan nhat|truoc|het))*"
                   r"|(?:tra|quay|dua|doi|khoi phuc|phuc hoi|lui|de|lam|lay|sua)(?: (?:no|lai|ve|code|file|thanh|dung))*(?: (?:nhu|ban|cai|luc|giong|trang thai))+(?: (?:nhu|ban|luc|hoi))*"
                   r" (?:cu|truoc|ban dau|luc dau|truoc do|luc truoc|hoi nay|nay|dau)(?: (?:khi )?(?:sua|doi))?"
                   r"|(?:bo|huy|xoa|go)(?: (?:het|cai|lan|nhung|cac|thay doi|sua doi|phan|gi))* (?:vua|moi)(?: (?:roi|sua|lam|doi|them|nay))+"
                   rf")(?:[ ,.!]+{_TINY})*")


def wants_undo(text: str) -> bool:
    said = " ".join(fold(text).split()).strip(" .!")
    return len(said) <= 80 and "?" not in text and bool(_BACK.fullmatch(said))


def undo_last(root: str | Path | None, base: Path | None = None, now: datetime | None = None) -> str:
    """Take the newest change back (0 requests). An older one is only shown: it may not be the one meant."""
    from .undo import describe, undo
    newest = next((b for b in list_backups(root, base, limit=20) if b.manifest), None)
    if newest is None:
        return "Chưa có lần sửa code nào để trả lại. Xem các lần sửa: /undo list."
    if newest.undone:
        return f"Lần sửa gần nhất đã được hoàn tác lúc {newest.undone} rồi, file đang như trước khi sửa. Xem các lần khác: /undo list."
    if (now or datetime.now()) - datetime.fromtimestamp(newest.path.stat().st_mtime) > RECENT:
        return "Lần sửa gần nhất đã lâu, bạn xem có đúng là nó không:\n\n" + describe(newest)
    done = undo(newest)
    asked = " ".join(newest.note.split())
    return f"{'↩️ ' if done.ok else ''}{done.message}" + (f"\n(Lần sửa cho yêu cầu: «{asked[:160]}»)" if done.ok and asked else "")


# --------------------------------------------------------------------------- the last change
def _old_and_new(root: Path, change: dict, backup: Path) -> tuple[str, str] | None:
    def read(path: Path) -> str:
        return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""
    try:
        new = read(root / change["path"])
        return ("" if change.get("action") == "create" else read(backup / change["path"])), new
    except OSError:
        return None


def last_change(root: str | Path, base: Path | None = None, now: datetime | None = None) -> str:
    """The newest change of the agent in this project as text for the model; '' when it is old or there is none."""
    root = Path(root)
    newest = next(iter(list_backups(root, base, limit=1)), None)
    if newest is None or not newest.manifest:
        return ""
    try:
        made = datetime.fromtimestamp(newest.path.stat().st_mtime)
    except OSError:
        return ""
    if (now or datetime.now()) - made > RECENT:
        return ""
    lines = [f"Yêu cầu lúc đó: {' '.join(newest.note.split())[:500]}"]
    if newest.undone:
        return "\n".join([*lines, "Người dùng đã HOÀN TÁC lần sửa này (/undo): file đã về như trước khi sửa."])
    left, seen = DIFF_CHARS, set()
    for member in reversed(chain(newest)):                   # oldest first: its copies are the state before it all
        for change in member.changes:
            rel = change["path"]
            pair = None if rel in seen else _old_and_new(root, change, member.path)
            seen.add(rel)
            if pair is None or left < 200:
                continue
            old, new = pair
            if not old:
                lines.append(f"Tạo file {rel} ({new.count(chr(10)) + 1} dòng)")
                continue
            diff = "\n".join(difflib.unified_diff(old.splitlines(), new.splitlines(), f"a/{rel}", f"b/{rel}", "", "", 1, ""))
            if len(diff) > left:
                diff = diff[:left].rsplit("\n", 1)[0] + "\n…(diff cắt bớt)"
            left -= len(diff)
            lines.append(diff or f"{rel}: hiện giống bản trước khi sửa")
    return "\n".join(lines)


def background(state: dict, root: str | Path | None, base: Path | None = None) -> str:
    """The block for the proposal prompt: earlier turns and the last change. '' for the first message about a project."""
    from ..qa.history import render_history
    messages = list(state.get("messages") or [])
    request = state.get("base_request", "")
    parts = []
    if talk := render_history({"messages": messages}, max_turns=TALK_TURNS, total_chars=TALK_CHARS):
        parts.append(talk)
    worked = any(getattr(m, "type", "") == "ai" and getattr(m, "name", None) == "code" for m in messages)
    if root and (worked or complains(request)):
        try:
            change = last_change(root, base)
        except OSError:
            change = ""
        if change:
            parts.append(f"<last_change>\n{change}\n</last_change>")
    return "\n\n".join(parts)


def last_files(root: str | Path, base: Path | None = None) -> list[str]:
    """Files of the newest change (read first when the user goes on about it)."""
    newest = next(iter(list_backups(root, base, limit=1)), None)
    if newest is None or newest.undone:
        return []
    return [c["path"] for c in newest.changes if (Path(root) / c["path"]).is_file()][:4]
