"""The commands shown to the user: the twelve they need. Every other command still works, "/help tất cả" lists them."""
from __future__ import annotations

MAIN: list[tuple[str, str]] = [
    ("code", "Sửa hoặc tạo code trong dự án"),
    ("research", "Tra web có nguồn"),
    ("project", "Chọn dự án để làm việc"),
    ("new", "Cuộc trò chuyện mới"),
    ("sessions", "Mở lại cuộc trò chuyện cũ"),
    ("undo", "Hoàn tác lần sửa code gần nhất"),
    ("youtube", "Phát video YouTube trên máy tính"),
    ("screen", "Chụp màn hình máy tính"),
    ("status", "Máy tính đang thế nào"),
    ("stop", "Dừng việc đang chạy"),
    ("lock", "Khoá bot Telegram ngay"),
    ("help", "Hướng dẫn"),
]
NAMES = {name for name, _text in MAIN}


def wants_all(arg: str) -> bool:
    from .schedules import fold
    return fold(arg or "").strip() in {"tat ca", "het", "all", "day du"}


def short_help() -> str:
    lines = ["Cứ nhắn bình thường, tôi tự chọn cách làm. Ví dụ: «sửa lỗi ở trang đăng nhập», «giá vàng hôm nay», «30 phút nữa nhắc tôi gọi cho mẹ».", ""]
    lines += [f"/{name} — {text}" for name, text in MAIN]
    return "\n".join([*lines, "", "Còn nhiều lệnh khác vẫn dùng được: /help tất cả"])
