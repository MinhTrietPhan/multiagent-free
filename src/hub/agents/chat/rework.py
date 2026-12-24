"""«ngắn hơn», «đổi giọng vui hơn», «dịch sang tiếng Anh», «chia cho 3 người»: work on the answer just given.

The whole message has to be such a wish. The model then gets that answer in full and the wish, and nothing else: no commands
to run, no other agent, a tenth of the usual prompt.
"""
from __future__ import annotations

import re

from ... import act as hands
from ... import activity
from ...schedules import fold

SYSTEM = """Bạn là Agent Hub. Người dùng muốn câu trả lời NGAY TRƯỚC của bạn được làm lại theo ý họ (ngắn hơn, giọng khác, dịch, tính tiếp…).
Viết bằng đúng ngôn ngữ của câu trả lời đó (câu tiếng Anh thì vẫn tiếng Anh; tiếng Việt thì có dấu đầy đủ), trừ khi họ muốn ngôn ngữ khác. Chỉ viết kết quả, không mở đầu, không giải thích. Giữ đúng số liệu, tên, ý; không thêm thông tin mới.
Muốn ngắn hơn: còn chừng một phần ba. Tính tiếp: nêu kết quả trước. Bỏ dấu trích dẫn [1] và dòng Nguồn.
Họ chưa hiểu ("ý là sao", "là sao"): giải thích lại chính câu trả lời đó bằng lời đơn giản, tối đa 4 câu, thêm một ví dụ đời thường nếu giúp dễ hiểu."""
_START = r"(?:(?:vay|the|a|u|ok|oke|uh|um|thoi|hay|ban|giup|toi|minh|em|cho|noi|viet|tra loi|liet ke|tom tat|ghi|lam|rut|dien dat|trinh bay|sua|doi|giong|van|phong|kieu|cau|doan|loi|chu|cai|do|nay|kia|tren|lai|that|mot|cach)[ ,]+)*"
_HOW = (r"(?:ngan(?: gon)?|gon|dai|ro(?: rang)?|chi tiet|cu the|don gian|de hieu|vui(?: ve| tuoi)?|lich su|trang trong|than mat|than thien|hai huoc|chuyen nghiep|tu nhien|cam dong|tinh cam|nghiem tuc|nhe nhang|hay|suc tich|de thuong|lang man|tre trung)")
_MORE = r"(?: (?:hon|lai|thoi|nua|chut|xiu|mot chut|mot ti|ti|di|nhe|nha|giup toi|duoc khong|a))+"
_TONE = re.compile(rf"{_START}{_HOW}{_MORE}(?:[ ,]*(?:va )?{_HOW}{_MORE})*")
_AGAIN = re.compile(rf"(?:{_START})?(?:tom tat|viet|noi|dien dat|rut gon|gach dau dong)(?: (?:cau|doan|cai)? ?(?:do|nay|tren))? lai(?: (?:di|nhe|nha|giup toi|xem))*"
                    r"|(?:them|bo|xoa)(?: (?:vai|het|may))? (?:emoji|icon|bieu tuong)(?: (?:di|vao|nhe|nha))*|(?:cho |viet |doi )?(?:toi )?(?:mot )?cau khac(?: (?:di|xem|nhe))*")
_TRANSLATE = re.compile(r"(?:(?:vay|the|hay|giup toi|ok)[ ,]+)*dich(?: (?:lai|cau|doan|cai|no|do|nay|tren|kia|het))*(?: (?:sang|ra|qua))? tieng (?:anh|viet|nhat|han|trung|phap|duc|thai|nga|tay ban nha)(?: (?:di|nhe|nha|giup toi|xem))*")
_EXPLAIN = re.compile(r"(?:(?:u|uh|a|ua|ma|vay|the|nhung)[ ,]+)*(?:y (?:ban |do |no )?la (?:sao|gi)|(?:nghia|co nghia|tuc) la (?:sao|gi)|la sao|(?:toi |minh |em )?(?:van )?(?:chua|khong|ko) hieu(?: (?:lam|gi|y ban|y do|cho do))*|giai thich lai|noi lai)"
                      r"(?: (?:vay|the|nhi|a|ban|ha|di|nhe|nha|giup toi|xem|voi|cho de hieu|de hieu hon|don gian hon))*")
_SUM = re.compile(r"(?:(?:vay|the|roi|neu|gio|con)[ ,]+)*(?:chia|nhan|cong|tru)(?: (?:no|so do|deu|ra|them|len|di))*(?: (?:cho|voi))? \d[\d.,]*(?: (?:nguoi|phan|thang|ngay|nam|ban|dua|cai|tuan|k|nghin|trieu|%))*(?: (?:thi|la|duoc|moi|nguoi|phan|thang|ngay|dua|ban|con|het))*(?: (?:bao nhieu|nhieu|nhiu|may))?")


def wants(text: str) -> bool:
    said = fold(" ".join((text or "").split())).strip(" .!?…")
    return bool(said) and len(said) <= 80 and any(r.fullmatch(said) for r in (_TONE, _AGAIN, _TRANSLATE, _EXPLAIN, _SUM))


def last_answer(state) -> tuple[str, str]:
    """(text, agent) of the reply right before this message. A quick command answers outside the conversation: when it was
    the last to speak (the exchange rate, the weather), its reply is the one."""
    ctx = hands.current()
    if ctx is not None and (quick := activity.latest(ctx, 900)):
        return quick["done"], "quick"
    messages = list(state.get("messages", []))
    while messages and getattr(messages[-1], "type", "") != "human":
        messages.pop()
    before = messages[-2] if len(messages) > 1 else None
    if getattr(before, "type", "") != "ai" or getattr(before, "name", None) in {None, "summary"}:
        return "", ""
    content = before.content if isinstance(before.content, str) else str(before.content)
    return content.strip()[:12000], str(before.name)


def lost_its_accents(before: str, after: str) -> bool:
    """A light model now and then writes "Chuc mung sinh nhat me": Vietnamese before, no accent left after."""
    marks = re.compile(r"[ăâđêôơưàáảãạèéẻẽẹìíỉĩịòóỏõọùúủũụỳýỷỹỵấầẩẫậắằẳẵặếềểễệốồổỗộớờởỡợứừửữự]", re.IGNORECASE)
    return len(marks.findall(before)) * 12 > len(before) and len(marks.findall(after)) * 40 < len(after)


def applies(text: str, state) -> bool:
    """A program just written is changed by the agent that wrote it, not here."""
    answer, agent = last_answer(state)
    return bool(answer) and agent not in {"code", "run", "git"} and wants(text)
