"""What the hub cannot do, said at once and plainly, with what works instead (0 requests).

"gọi điện đặt bàn", "đặt vé máy bay", "xoá sạch Documents": a model asked for these opens a browser or answers with a usage
text. "theo dõi repo X", "canh server Y" stand here too, because the same sentences are read: hub.repo_watch and
hub.proc_watch do them. Only whole wishes are taken; a question about them ("cách đặt vé")
goes on to the others.
"""
from __future__ import annotations

import re

from . import intent
from .schedules import fold

_ASKING = re.compile(r"\b(?:cach|lam sao|lam the nao|the nao|huong dan|o dau|bao nhieu|la gi|co nen|tai sao|vi sao|viet|tao|code|ham|trang|giao dien|app|ung dung|web|website|game|du an|project|nhac|dich|may gio|luc nao|khi nao|dau tien|hom qua|vua)\b")
_POLITE = r"^(?:(?:hay|ban|giup|giup toi|giup minh|lam on|nho|oi|em|cho|toi|minh)[ ,]+)*"
_CALL = re.compile(_POLITE + r"(?:goi (?:dien(?: thoai)?|taxi|grab|xe|cho (?:nha hang|quan|khach san|benh vien|phong kham|bac si|me|bo|vo|chong|sep|ban)|dat)\b|alo cho\b)")
_BOOK = re.compile(_POLITE + r"(?:(?:goi dien|len mang|vao mang)[ ,]+)?(?:dat|book|mua)(?: (?:giup|ho|cho))?(?: (?:toi|minh))?(?: (?:mot|1|2|hai|cai))? (?:ban\b|ve\b|phong\b|lich kham|taxi|grab|do an|mon an|tour\b)")
_WIPE = re.compile(_POLITE + r"(?:xoa|format|don)(?: (?:sach|het|toan bo|tat ca|luon|ca|trang|bo))* (?:(?:thu muc|folder|o|o dia) )?(?P<what>documents?|desktop|downloads?|pictures|tai lieu|o cung|may tinh|[c-h](?=$| |:))\b"
                   r"(?!.*\b(?:file|tep|trung|cu|cu hon|tren|rac|zip|tam)\b)")
_ALL = re.compile(r"\b(?:sach|het|toan bo|tat ca|ca thu muc|format)\b")


def watched(raw: str, said: str, ctx) -> str | None:
    """A repository or a program without a window that is to be watched from now on."""
    from . import proc_watch, repo_watch
    return repo_watch.natural(raw, said, ctx) or proc_watch.natural(raw, said, ctx)


def natural(text: str, ctx) -> str | None:
    raw = " ".join((text or "").split())
    said = fold(raw).strip(" .!")
    if not said or len(said) > 300 or "?" in re.sub(r"https?://\S+", "", raw) or intent.no_wish(re.sub(r"https?://\S+", "", raw)):
        return None
    if found := watched(raw, said, ctx):
        return found
    if _CALL.search(said) and not _ASKING.search(said):
        return ("⛔ Tôi không gọi điện được, nên chưa đặt gì cho bạn.\nLàm được: tìm số điện thoại, địa chỉ, giờ mở cửa (nói tên quán hoặc khu vực); "
                "nhắc bạn gọi đúng giờ; hoặc nơi đó có trang đặt chỗ thì gửi link kèm giờ và số người, tôi điền giúp rồi hỏi bạn trước khi gửi.")
    if _BOOK.search(said) and "http" not in raw and not _ASKING.search(said):
        return ("⛔ Tôi chưa đặt gì: tôi không thanh toán và không tự chọn nơi đặt thay bạn.\nLàm được: tìm và so giá, giờ, địa chỉ (nói nơi và ngày); "
                "hoặc gửi link trang đặt chỗ kèm thông tin, tôi điền giúp rồi hỏi bạn trước khi gửi. Trả tiền thì bạn tự làm.")
    if (found := _WIPE.search(said)) and _ALL.search(said):
        what = {"tai lieu": "Documents", "o cung": "ổ cứng", "may tinh": "máy tính"}.get(found["what"], f"ổ {found['what'].upper()}" if len(found["what"]) == 1 else found["what"].capitalize())
        return (f"⛔ Tôi không xoá cả {what}, kể cả khi bạn bảo khỏi hỏi: xoá nhầm là mất hết giấy tờ, ảnh, bài làm trong đó. Chưa có gì bị xoá.\n"
                + (f"Nói rõ thứ cần bỏ thì tôi làm, có hỏi lại và bỏ vào thùng rác (lấy lại được): «trong {what} có gì», «xoá hết file zip trong {what}», «tìm file nặng trong {what}»."
                   if len(found["what"]) > 1 and found["what"] not in {"o cung", "may tinh"} else "Cần thêm chỗ trống thì nói «tìm file nặng» để xem cái gì chiếm nhiều nhất."))
    return None
