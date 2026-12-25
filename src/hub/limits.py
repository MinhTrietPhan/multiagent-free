"""What the hub cannot do, said at once and plainly, with what works instead (0 requests).

"gọi điện đặt bàn", "theo dõi repo X, có bản mới thì báo", "mỗi ngày 8h chạy script Y": a model asked for these opens a
browser, rewrites a file or answers with a usage text. Only whole wishes are taken; a question about them ("cách đặt vé")
goes on to the others.
"""
from __future__ import annotations

import re

from . import intent
from .schedules import WhenError, fold, parse_when

_ASKING = re.compile(r"\b(?:cach|lam sao|lam the nao|the nao|huong dan|o dau|bao nhieu|la gi|co nen|tai sao|vi sao|viet|tao|code|ham|trang|giao dien|app|ung dung|web|website|game|du an|project|nhac|dich|may gio|luc nao|khi nao|dau tien|hom qua|vua)\b")
_POLITE = r"^(?:(?:hay|ban|giup|giup toi|giup minh|lam on|nho|oi|em|cho|toi|minh)[ ,]+)*"
_CALL = re.compile(_POLITE + r"(?:goi (?:dien(?: thoai)?|taxi|grab|xe|cho (?:nha hang|quan|khach san|benh vien|phong kham|bac si|me|bo|vo|chong|sep|ban)|dat)\b|alo cho\b)")
_BOOK = re.compile(_POLITE + r"(?:(?:goi dien|len mang|vao mang)[ ,]+)?(?:dat|book|mua)(?: (?:giup|ho|cho))?(?: (?:toi|minh))?(?: (?:mot|1|2|hai|cai))? (?:ban\b|ve\b|phong\b|lich kham|taxi|grab|do an|mon an|tour\b)")
_REPO = re.compile(r"github\.com/[\w.-]+/[\w.-]+|\b(?:repo|repository|github)\b")
_TELL = r"\b(?:bao (?:cho )?(?:toi|minh|em)|thong bao|nhan (?:cho )?(?:toi|minh)|bao tin)\b"
_NEW = re.compile(r"\b(?:ban moi|phien ban moi|release|cap nhat|commit moi|issue moi|thay doi|co gi moi|moi thi)\b")
_FOLLOW = re.compile(r"\b(?:theo doi|canh|canh chung|giam sat|trong|de y)\b")
_PROCESS = re.compile(r"\b(?:server|tien trinh|process|dich vu|service|container|script|bot|chuong trinh)\b")
_BREAKS = re.compile(r"\b(?:loi|crash|sap|chet|treo|down)\b")
_RUN = re.compile(r"\bchay (?:giup |cho toi |lai )*(?:file |script |chuong trinh |lenh )*(?P<name>[\w.-]+\.(?:py|bat|ps1|cmd|exe|sh|js)\b|script\b|file \S+)")
_WIPE = re.compile(_POLITE + r"(?:xoa|format|don)(?: (?:sach|het|toan bo|tat ca|luon|ca|trang|bo))* (?:(?:thu muc|folder|o|o dia) )?(?P<what>documents?|desktop|downloads?|pictures|tai lieu|o cung|may tinh|[c-h](?=$| |:))\b"
                   r"(?!.*\b(?:file|tep|trung|cu|cu hon|tren|rac|zip|tam)\b)")
_ALL = re.compile(r"\b(?:sach|het|toan bo|tat ca|ca thu muc|format)\b")


def _python_command(name: str, said: str) -> tuple[str, str]:
    """(the file, how Windows starts it), when that file is really there."""
    from .find_files import parse, search
    place = parse(said)["place"]
    words = [w for w in re.split(r"[_\-.\s]+", fold(name)) if w]
    found = [p for p in search(words, place=place) if fold(p.name) == fold(name)]
    if not found:
        return "", ""
    path = str(found[0])
    return path, {".py": f'\\"python\\" \\"{path}\\"', ".ps1": f'powershell -File \\"{path}\\"'}.get(found[0].suffix.casefold(), f'\\"{path}\\"')


def _when(said: str) -> str:
    """The schtasks words for "mỗi ngày 8h sáng"; '' when it is not that simple."""
    try:
        rule = parse_when(re.split(r"\bchay\b", said)[0].strip(" ,"))
    except (WhenError, ValueError):
        return ""
    times = rule.get("times") or []
    return f"/SC DAILY /ST {times[0][0]:02d}:{times[0][1]:02d}" if rule.get("kind") == "times" and len(times) == 1 and not rule.get("days") and not rule.get("dom") else ""


def _scheduled(raw: str, said: str, name: str) -> str:
    path, starts = _python_command(name, said)
    when = _when(said)
    lines = ["⛔ Tôi chưa tự chạy script theo lịch được: lịch của hub chỉ gửi tin, bản tin, câu trả lời (`/lich`)."]
    if path and when:
        lines += ["Windows làm được việc này. Mở PowerShell, dán một dòng (tự chạy mỗi ngày khi máy bật):", "```powershell",
                  f"schtasks --% /Create /TN \"hub {name}\" /TR \"{starts}\" {when}", "```", f"Bỏ đi: `schtasks /Delete /TN \"hub {name}\"`"]
    else:
        lines.append("Windows làm được: mở **Task Scheduler** › Create Basic Task › chọn giờ › Start a program › chọn file đó."
                     + ("" if path or name == "script" else f" (Tôi không thấy {name} trong Desktop, Documents, Downloads.)"))
    return "\n".join([*lines, "Tôi giúp được ngay: chạy thử script một lần, hoặc nhắc bạn đúng giờ đó."])


def _repo(raw: str) -> tuple[str, str]:
    found = re.search(r"github\.com/([\w.-]+)/([\w.-]+)", raw)
    if not found:
        return "", ""
    name = found[2].removesuffix(".git").rstrip(".,")
    return f"https://github.com/{found[1]}/{name}", name


def natural(text: str, ctx) -> str | None:
    from .quick import Reply
    raw = " ".join((text or "").split())
    said = fold(raw).strip(" .!")
    if not said or len(said) > 300 or "?" in re.sub(r"https?://\S+", "", raw) or intent.no_wish(re.sub(r"https?://\S+", "", raw)):
        return None
    if _FOLLOW.search(said) and _REPO.search(said) and (_NEW.search(said) or re.search(_TELL, said)):
        link, name = _repo(raw)
        way = f"mở {link} › **Watch** › Custom › tick **Releases**" if link else "mở repo › **Watch** › Custom › tick **Releases**"
        return Reply("⛔ Tôi chưa tự canh repo GitHub được (chỉ canh ứng dụng, file đang tải, video, giá coin).\n"
                     f"Cách chắc nhất, một lần là xong: {way}. GitHub gửi email mỗi khi có bản mới.\n"
                     "Hoặc bấm nút dưới: mỗi sáng tôi tra một lần và gửi bạn bản mới nhất.",
                     buttons=[[(f"📅 Mỗi sáng 8h tra {name}"[:40], f"/lich mỗi sáng 8h gửi tôi tin bản phát hành mới nhất của {name} trên GitHub")]] if name else [])
    if _FOLLOW.search(said) and _PROCESS.search(said) and _BREAKS.search(said) and not re.search(r"\b(?:viet|tao|code|them|ham|lam)\b", said):
        return ("⛔ Tôi chưa canh lỗi của một server hay tiến trình chạy nền được.\nLàm được ngay:\n"
                "- Báo khi một cửa sổ đóng lại: «khi nào <tên cửa sổ> đóng thì báo tôi».\n"
                "- Xem máy đang chạy gì, cái gì tốn CPU: `/status`, `/info cpu`.\n"
                "- Khi nó lỗi: dán log hoặc traceback vào đây, tôi chỉ nguyên nhân và cách sửa.")
    if (found := _RUN.search(said)) and re.search(r"\b(?:moi (?:ngay|sang|trua|chieu|toi|dem|tuan|gio)|hang ngay|hang tuan|dinh ky|luc \d|\d+ ?h\b.*\bmoi)", said) and "bao toi" not in said:
        return _scheduled(raw, said, found["name"].removeprefix("file "))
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
