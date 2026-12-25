"""Which plain sentences are work for the Task Agent, without asking a model (0 requests to route)."""
from __future__ import annotations

import re

from ...schedules import fold

_PLACE = r"(?:desktop|man hinh chinh|downloads?|tai ve|documents?|tai lieu|pictures|videos|usb|o [c-h]\b|[c-h]:\\|may tinh|tren may)"
_THING = r"(?:file|tep|anh|hinh|video|nhac|thu muc|folder|pdf|word|excel|docx|xlsx|pptx|powerpoint|slide|tai lieu)"
_WORK = [re.compile(pattern) for pattern in (
    rf"\b(?:sap xep|don dep|don|phan loai|gom|chia)\b.*\b(?:thu muc|folder|file|tep|anh|{_PLACE})",
    rf"\bdoi ten\b.*\b(?:hang loat|cac|tat ca|toan bo|nhung)\b.*\b{_THING}|\bdoi ten\b.*\b{_THING}\b.*\b(?:trong|o|tren) .*{_PLACE}",
    rf"\btim\b.*\b{_THING}\b.*\b(?:trung(?: nhau| lap)?|giong nhau)\b",
    rf"\b(?:xoa|chuyen|di chuyen|copy|sao chep|chep|dua)\b.*\b{_THING}\b.*\b(?:trong|o|tren|sang|vao|ra|qua) .*{_PLACE}",
    rf"\b(?:tao|lam)\b(?: \w+){{0,3}} (?:thu muc|folder)\b.*{_PLACE}",
    # "đọc các file trong thư mục X ngoài desktop rồi làm báo cáo thành file word": files of this computer in, a document out
    rf"\b(?:doc|gom|tong hop|lay|dua vao|tu)\b.*\b(?:cac|tat ca|nhung|toan bo|may) {_THING}\b.*{_PLACE}.*\b(?:lam|tao|viet|xuat|luu|thanh|ra)\b.*\b(?:word|excel|pdf|docx|xlsx|csv|pptx|powerpoint|slide)\b",
    r"\b(?:doi|chuyen|xuat|convert)\b.*\b(?:word|excel|docx|xlsx|pptx|powerpoint|slide)\b.*\b(?:sang|thanh|ra) (?:file )?(?:pdf|excel|xlsx|csv|word|docx)\b",
    r"\b(?:xoay|lam mo|dong dau|chen (?:chu|logo)|gan (?:chu|logo)|them (?:chu|logo|watermark)|cat bot|ghep)\b.*\b(?:anh|hinh|pdf|video)\b")]
_NOT = re.compile(r"\b(?:cach|huong dan|la gi|tai sao|vi sao|the nao|code|du an|project|repo|ham|class|module|trang web|website|giao dien|component|commit|git|app|test)\b"
                  r"|\.(?:py|js|ts|tsx|jsx|html|css|java|go|rs|cpp|cs)\b|https?://")


def wants_task(text: str, in_project: bool = False) -> bool:
    folded = fold(" ".join((text or "").split())).casefold()
    if "?" in text or len(folded) > 400 or _NOT.search(folded) or in_project and not re.search(_PLACE, folded):
        return False
    return any(p.search(folded) for p in _WORK)


# the caption under a photo or a file: something to do with it, not a question about it
_ON_FILE = re.compile(r"^(?:(?:hay|ban|giup toi|giup minh|lam on) )*(?:xoay|lat|cat|doi|chuyen|convert|nen|giam|lam mo|lam net|dong dau|chen|gan|ghep|gop|tach|them (?:chu|logo|vien|watermark)|xoa (?:trang|chu|metadata|thong tin)|resize|"
                      r"luu (?:vao|ra)|dat (?:lam|mat khau)|dien)\b")


def on_file(caption: str) -> bool:
    folded = fold(" ".join((caption or "").split())).casefold()
    return "?" not in (caption or "") and len(folded) < 300 and not _NOT.search(folded) and bool(_ON_FILE.match(folded))
