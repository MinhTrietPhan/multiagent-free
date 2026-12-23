"""Is a sentence that names an act a wish for it? "đóng zalo" is; "đóng zalo chưa", "đóng zalo rồi", "đừng đóng zalo" and
"đóng zalo à" are not. Plain rules, shared by everything that acts on a plain sentence. What they turn down goes to the
chat agent, which reads it with the conversation in view."""
from __future__ import annotations

import re

from .schedules import fold

_LEAD = r"^(?:(?:a|u|uh|um|o|ua|ok|oke|ma|roi|the|vay|thoi|nay|em|ban|oi|nham|xin loi|lam on|hay)[ ,]+)*"
_VERB = (r"(?:tat|mo|dong|bat|phat|tang|giam|chinh|chuyen|tua|full|toan|kin|phong|thu|khoa|cho|dung|tam dung|ngung|thoat|bo|choi|chay|chieu|"
         r"mute|skip|next|pause|nhac (?:toi|minh|em|anh|chi)|chup|im)")
# without accents "dung" is also "dừng" (stop) and "đúng": it refuses only in front of another act, and "dung phat nhac" stops
# ("cho", the unaccented "chớ", is nearly always "let": "cho mở nhạc")
_REFUSED = re.compile(rf"{_LEAD}(?:dung(?! (?:phat|choi|chay)\b)|khoi|khong|ko|chang|hong)(?: (?:co|can|phai|muon|nen|duoc|bao gio|bao))* {_VERB}\b")
# "không mở được youtube", "không full màn hình" complain that something did not happen
_COMPLAINS = re.compile(r"\b(?:khong|ko|chang|hong) (?:\w+ )?(?:thay|duoc|len|hien|ra|co gi)\b|^(?:khong|ko) (?:mo|full|toan|kin|phong|chuyen|tua|phat|chay|chieu)\b(?!.*\bnua$)")
_ASKED = re.compile(r"(?:\b(?:chua|hay khong|hay de(?: vay| yen)?|thi sao|lam gi|de lam gi|it thoi|duoc khong)(?: (?:vay|nhi|the|a|ha|ban|ta|ma|troi))*"
                    r"|(?<=\w )ha|\broi(?: (?:ma|a|ha|do|day|nha|nhe|nhi|vay))*)$")


def refused(text: str) -> bool:
    """"đừng tắt máy", "không cần full màn hình", "khỏi mở nhạc"."""
    raw = " ".join((text or "").casefold().split())
    folded = fold(raw)
    if re.match(r"(?:(?:à|ừ|ờ|ơ|ok|oke|mà|rồi|thôi|bạn|ơi|xin|làm ơn|nhưng|nhầm)[ ,]+)*(?:đừng|chớ)\s", raw):
        return True                                            # only in front: "mở bài Đừng xa em đêm nay" names a song
    if "dừng" in raw.split()[:3]:                              # accents tell: "dừng phát nhạc" is a wish
        return False
    return bool(_REFUSED.match(folded)) and not _COMPLAINS.search(folded)


# "mở bài Em đã yêu chưa", "mở nhạc đi rồi anh ơi": the end belongs to the title
_TITLE = re.compile(r"^(?:(?:hay|ban|giup|cho|toi|minh|em) )*(?:mo|bat|phat|choi|nghe|play)\b.*?\b(?:bai(?: hat)?|nhac|phim|ca khuc) (?!(?:chua|roi|ha|thi|hay|lam gi|it)\b)\w+ ")


def asks_or_tells(text: str) -> bool:
    """"đóng zalo chưa", "tắt chrome rồi mà", "tắt máy à": a question or a report, not an order."""
    raw = " ".join((text or "").casefold().split()).strip(" .!…")
    if raw.endswith("?") or re.search(r"\sà$", raw):
        return True
    return not _TITLE.match(fold(raw) + " ") and bool(_ASKED.search(fold(raw)))


def no_wish(text: str) -> bool:
    return refused(text) or asks_or_tells(text)
