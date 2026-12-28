[← Mục lục tài liệu](README.md)

# Bắt đầu sử dụng

**Cửa sổ chat (Windows):** bấm đúp `Agent Hub.bat`. Xem [Cửa sổ chat](cua-so-chat.md).

**CLI:** bấm đúp `Agent Hub - cua so lenh.bat` hoặc gõ `hub`, rồi nói bình thường; hub tự chọn agent. Gọi thẳng agent bằng `/tên`:

```text
giải thích file src/main.py làm gì
/code trong dự án "D:\du-an\game" thêm màn hình tạm dừng khi bấm P
kiểm tra xem game bị lỗi gì
/research so sánh FastAPI và Flask năm nay
/run test
/undo
```

Lần đầu nhắc tới một thư mục dự án, hub hỏi bạn có cho phép làm việc trong đó không (`y`), rồi nhớ luôn.

**VS Code:** mở thư mục dự án (File → Open Folder), bấm biểu tượng **Agent Hub**, gõ yêu cầu. File đang mở được gửi
kèm. Code Agent đề xuất sửa thì diff mở trong trình diff của VS Code: bấm **Duyệt và ghi** hoặc **Huỷ**. Khi agent
đang chạy, gõ vào ô chat để gửi gợi ý, Esc để dừng.

**Telegram:** điền token vào `.env` ([Bước 3](cai-dat.md#bước-3-tạo-file-env)), chạy `hub-telegram`, nhắn cho bot như nhắn CLI. Xem [Telegram Bot](telegram.md).

**Code Agent hay dùng nhất:**

| Bạn muốn | Gõ |
|---|---|
| Sửa / thêm tính năng | `/code thêm nút lưu game vào main.py` |
| Tìm và sửa lỗi | `kiểm tra xem game bị lỗi gì` · `tại sao rắn đi xuyên tường` |
| Chỉ liệt kê lỗi, không sửa | `/code kiểm tra lỗi, chỉ báo thôi` |
| Việc lớn nhiều bước | `/code plan thêm đăng nhập và phân quyền`, rồi `/code tiếp` |
| Tạo dự án mới | `/code tạo game rắn săn mồi bằng pygame` |
| Nhắc thêm khi agent đang làm | `/hint lỗi nằm ở hàm update` (Telegram) · gõ vào ô chat (VS Code) |
| Hỏi chuyện khác khi agent đang làm (Telegram) | Cứ nhắn: câu hỏi, mở nhạc, nhắc việc được trả lời ngay. "Tới đâu rồi" xem tiến độ. Việc sửa code tiếp theo tự xếp hàng, có nút bỏ |
| Hoàn tác lần sửa | `/undo` |
| Xem / đổi cấu hình | `/code config` · `/code config max_llm_calls 12` |

Chi tiết từng phần: xem [mục lục tài liệu](README.md).
