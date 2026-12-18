"""What helps with a particular program: a map for the model, and names the rules should treat differently.

``free``: names (folded, whole) that only open a page although they sound risky. ``ask``: names that look harmless but
start something big, with the words of the question. Any other program works without an entry.
"""
from __future__ import annotations

from ...schedules import fold

PROFILES: dict[str, dict] = {
    "pmt studio": {
        "free": (r"dang video(?: \d+)?", r"xem va duyet(?: dang)?", r"cai dat", r"tai len, de rieng tu.*", r"len lich dang.*", r"chi luu vao may.*"),
        "ask": {r"bat dau": "bắt đầu làm video (dùng hạn mức Gemini của PMT Studio, có thể chạy hàng giờ)",
                r"lam tiep": "làm tiếp video dở", r"lam video nay ngay": "bắt đầu làm video",
                r"lam phan con thieu": "cho app làm các phần còn thiếu của video", r"tim y tuong moi|de app tim y tuong": "cho app tìm ý tưởng mới (vài phút)"},
        "watch": ["Đã xong", "Có lỗi", "Đã dừng"],
        "notes": """PMT Studio: app làm video kể chuyện của người dùng.
- Cột trái: ô «Kênh đang làm», các trang «Trang chủ», «Ý tưởng», «Đăng video», «Cài đặt». Việc đang chạy và đã xong cũng hiện ở cột trái.
- Làm video mới: Trang chủ, nhập ô «Tiêu đề video», bấm «Tạo video». Hộp thoại hiện ra: chọn «App làm hết» (mặc định) hoặc «Tôi làm từng bước», «Độ dài», «Giọng đọc», rồi «Bắt đầu».
- Làm từ ý tưởng: trang «Ý tưởng», bấm «Làm video này» cạnh ý tưởng, rồi «Bắt đầu». Dòng ngay trên nút là tên và lý do của ý tưởng đó.
- Video chờ duyệt: trang «Đăng video», «Xem và duyệt đăng». Trong hộp thoại, «Sau khi xuất» có 3 lựa chọn: lên lịch đăng (sẽ công khai), tải lên để riêng tư, chỉ lưu vào máy. Chọn đúng ý người dùng trước khi bấm «Xác nhận»; họ không nói rõ thì dùng ask để hỏi.
- Làm và xuất video mất từ vài chục phút tới vài giờ: bấm bắt đầu xong thì finish và đặt watch, đừng ngồi chờ.""",
    },
}


def profile_for(app: str, title: str = "") -> dict:
    name = fold(f"{app} | {title}")
    return next((p for key, p in PROFILES.items() if key in name), {})
