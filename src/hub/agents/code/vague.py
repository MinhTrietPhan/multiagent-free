"""Requests that leave something out, understood by code (0 requests).

    "sửa cái file đó cho đúng đi" (first message)          which file? asked back, nothing is guessed
    "làm cho tôi cái gì đó để theo dõi uống nước"           one page that does it, on the Desktop
    "nghiên cứu cách tính âm lịch trên mạng rồi viết …"     what to look up on the web before writing
    "xây trang quản lý quán; chia việc ra làm từng phần"    a plan first, then step by step
"""
from __future__ import annotations

import re

from ...schedules import fold

_THAT = re.compile(r"(?:(?:hay|ban|giup|cho|toi|minh|em|oi|a|u|ok|roi)[ ,]+)*(?:sua|chinh|fix|xu ly|coi|xem|lam|doi)(?: (?:lai|giup|gium|dum|ho|cho|toi|minh|em))*"
                   r" (?:cai |ca |may |nhung |cac )*(?:(?:file|tep|code|doan|cho|loi|phan|bai|trang|ham) )?(?:do|nay|kia|ay|no|hoi nay|luc nay|vua roi)"
                   r"(?: (?:cho|lai|giup|gium|toi|minh|dung|chuan|chay|duoc|on|dep|tot|hon|di|nhe|nha|voi|luon|ngay|a))*")


def which_file(text: str, before: list) -> str:
    """The question to ask back when "file đó" points at nothing: no earlier message, no file sent or touched in this chat."""
    said = " ".join(fold(text).split()).strip(" .!")
    if not _THAT.fullmatch(said) or any(getattr(m, "type", "") in {"human", "ai"} for m in before):
        return ""
    from ... import act, folders
    from ...projects import bound_root
    from .followup import last_change
    ctx, root = act.current(), bound_root()
    if ctx is not None and folders.last(ctx) or root and last_change(root):
        return ""
    return ("Bạn muốn sửa file nào? Cuộc trò chuyện này chưa nhắc tới file nào nên tôi không đoán.\n"
            "Bạn gửi file vào đây, hoặc nói tên file (và nó ở thư mục hay dự án nào) kèm chỗ đang sai, ví dụ: "
            "«sửa file tinh_tien.py trong dự án shop, tổng tiền bị cộng thiếu».")


_SOMETHING = re.compile(r"^(?:(?:hãy|bạn|giúp|cho|tôi|mình|em|ơi|à)[ ,]+)*(?:làm|tạo|viết|code|dựng|build)(?:\s+(?:cho|giúp|hộ|dùm|giùm|tôi|mình|em|ra))*"
                        r"\s+(?:một\s+|1\s+)?(?:cái|thứ|con|món)\s+(?:gì|gi)(?:\s+(?:đó|do|đấy|cũng được))?\s*(?:để|giúp|mà|cho|có thể|giúp tôi|giúp mình)\s+(?P<for>.{6,300})$", re.IGNORECASE)


def as_page(text: str) -> str:
    """The request with its missing half filled in: a single page works on every computer and phone, with nothing to install."""
    found = _SOMETHING.match(" ".join((text or "").split()))
    if not found:
        return ""
    return (f"tạo trang html để {found['for'].strip(' .!')}. Chỉ một file HTML duy nhất, mở bằng trình duyệt là dùng được, không cần cài gì; "
            "giao diện tiếng Việt, đẹp, dùng tốt trên điện thoại; dữ liệu lưu bằng localStorage nên đóng mở lại vẫn còn. Tự chọn các chức năng cần thiết.")


_BY_PARTS = re.compile(r"\bchia\b(?: \w+){0,3}? (?:thanh |ra |lam |tung |cac |nhieu |nho )+(?:\w+ ){0,2}?(?:phan|buoc|giai doan|viec nho)\b|\blam (?:tung|theo tung) (?:phan|buoc|giai doan)\b")
_TEACH = re.compile(r"\b(?:huong dan|chi (?:toi|minh|em)|day (?:toi|minh)|giai thich|ham|function)\b")


def by_parts(text: str) -> bool:
    """The user asks for the work to be split up and done part by part: a plan, as with "/code plan"."""
    said = " ".join(fold(text).split())
    return len(said) >= 40 and bool(_BY_PARTS.search(said)) and not _TEACH.search(said)


_STUDY = re.compile(r"(?:^|[\s,])(?:nghiên cứu|research|tra cứu|tra|tìm hiểu|tìm|tham khảo|đọc)\s+(?P<what>.{4,200}?)\s*(?:,|;|\.|\brồi\b|\bsau đó\b|\bxong\b|\bvà\b)\s*"
                    r"(?:(?:thì|hãy|sau đó|rồi|mới|dùng nó|dựa vào đó)\s+)*(?:viết|tạo|code|làm|cài đặt|implement|thêm|dựng|sửa)\b", re.IGNORECASE)
_ONLINE = re.compile(r"\s*\b(?:ở\s+|từ\s+)?(?:trên|qua|bằng)?\s*(?:mạng|internet|web|google|online)\b", re.IGNORECASE)


def to_look_up(text: str) -> str:
    """What the user wants read on the web before code is written; '' when they did not ask for it."""
    said = " ".join((text or "").split())
    found = _STUDY.search(said)
    if not found:
        return ""
    verb = said[found.start():found.start("what")].casefold()
    if not (_ONLINE.search(said) or "nghiên cứu" in verb or "research" in verb):
        return ""                                        # "đọc file a.py rồi viết test": files, not the web
    what = " ".join(_ONLINE.sub(" ", found["what"]).split()).strip(" ,.;:")
    return f"{what}: công thức, thuật toán và ví dụ kết quả đúng"[:240] if len(what.split()) >= 2 else ""
