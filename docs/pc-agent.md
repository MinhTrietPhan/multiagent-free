[← Mục lục tài liệu](README.md)

# PC Agent

Dùng một ứng dụng trên máy tính (Windows) thay bạn, ví dụ khi bạn đang cầm điện thoại. Nói tự nhiên cũng được: "vào PMT Studio xem có gì cần tôi làm không".

```text
/pc pmt studio: liệt kê 5 ý tưởng điểm cao nhất
/pc pmt studio: tạo video "5 chuyện ma ở rừng", khoảng 20 phút
/pc bấm Đóng                  làm tiếp trong ứng dụng vừa dùng
/pc đang canh · /pc thôi canh   việc dài đang chờ để báo bạn
/pc thôi nhìn                 bỏ các ứng dụng đã cho luôn được nhìn hình
```

- **Cách hoạt động:** Windows đưa cho hub danh sách nút, ô nhập và chữ của cửa sổ (như trình đọc màn hình), model chọn bước tiếp theo, hub bấm thẳng vào nút. Không chiếm chuột, cửa sổ có thể nằm sau cửa sổ khác. Ứng dụng chưa mở thì hub tự mở. Xong việc, bạn nhận ảnh chụp cửa sổ đó.
- **Gửi lên model:** chữ và tên nút trong cửa sổ ứng dụng đó, sau khi che khoá, email, số điện thoại. Ảnh cửa sổ chỉ gửi khi bạn đồng ý cho ứng dụng đó (xem **Nhìn hình** bên dưới).
- **Nhìn hình:** game và ứng dụng tự vẽ giao diện không cho đọc nút. Hub xin phép rồi mới chụp riêng cửa sổ đó gửi lên Gemini để biết chỗ bấm (chữ trong ảnh không được che), bấm bằng chuột thật và chụp lại để kiểm tra. Trả lời `y` cho một việc, `luôn` cho cả ứng dụng. Bạn đang dùng chuột thì hub chờ, máy khoá màn hình thì không bấm được. Đọc lại được nút là thôi gửi ảnh. Tắt hẳn bằng `HUB_IMAGES=false`.
- **Hỏi trước:** xoá, gửi, đăng, xác nhận, nhấn Enter, và ở mọi ứng dụng: nút dọn dẹp, bắt đầu việc chạy lâu hoặc tốn hạn mức; khi nhìn hình thêm chỗ không có tên. Câu hỏi nêu những gì đang điền và đang chọn; nếu cửa sổ đổi sau khi bạn đồng ý thì hub không bấm mà xem lại.
- **Bạn tự làm:** mật khẩu, khoá API, mã xác minh, thanh toán.
- **Không điều khiển:** trình duyệt (dùng `/web`), cửa sổ dòng lệnh và trình sửa code (dùng `/run`, `/code`), cửa sổ thư mục (dùng `/find`), ứng dụng giữ mật khẩu, ví, Cài đặt và phần bảo mật của Windows.
- **Việc chạy lâu:** hub nhìn cửa sổ mỗi phút (0 request) và nhắn bạn khi xong hoặc có lỗi. Đừng đóng ứng dụng, đừng để máy ngủ.
- **Giới hạn:** nhìn hình chậm (mỗi bước một request, thường 5–30 giây) và có thể bấm lệch, nên không chơi được game cần phản xạ nhanh. Mỗi việc thường 2–6 request, tối đa `HUB_PC_STEPS` (15). Tắt bằng `HUB_PC=0`.

Muốn hướng dẫn riêng cho một ứng dụng khác: thêm mục vào `src/hub/agents/pc/profiles.py`.
