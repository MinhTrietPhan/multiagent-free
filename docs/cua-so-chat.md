[← Mục lục tài liệu](README.md)

# Cửa sổ chat trên máy tính

Bấm đúp `Agent Hub.bat` (hoặc gõ `hub web`). Hub mở một cửa sổ riêng bằng Edge hay Chrome có sẵn trên máy, không cần cài thêm gì.

- Cột trái là các dự án và cuộc trò chuyện cũ. Bấm **Mở dự án khác** để chọn thư mục.
- Bản sửa code hiện từng dòng thêm và xoá, có nút **Duyệt và ghi vào file** và **Huỷ**. Sửa xong có nút **Hoàn tác**.
- Khi `/code` đang chạy bạn vẫn hỏi chuyện khác được. Việc sửa code tiếp theo nằm ở "Chờ tới lượt" ngay trên ô nhập.
- Kéo file hoặc dán ảnh vào cửa sổ để gửi kèm. Gõ `/` để xem lệnh, `Esc` để dừng, `Ctrl+Shift+O` để mở cuộc trò chuyện mới.
- Câu trả lời hiện dần khi model đang viết (cả ở VS Code và Telegram, không tốn thêm request). Tắt: `HUB_STREAM=false`.
- Trỏ vào câu đã gửi để **Sửa lại** hoặc sao chép. Gặp lỗi thì bấm **Thử lại**. Tải lại trang không mất câu đang gõ và việc đang chờ.
- Đóng cửa sổ là hub tự tắt (đang làm dở thì làm xong mới tắt). Mở lại là chạy code mới nhất trong thư mục.

## Cài đặt trong cửa sổ chat

Bấm **Cài đặt** ở góc dưới bên trái, hoặc `Ctrl+,`, hoặc gõ `/settings`. Có ô tìm cho mọi mục.

- **Model và khoá**: chọn model dùng trước (có tác dụng ngay), dán khoá và bấm **Thử khoá** (không tốn lượt free). Khoá đã lưu không hiện lại, chỉ thấy 4 ký tự cuối. Bấm **Xoá** để bỏ hẳn một khoá.
- **Kết nối**: Notion, Canva, Dropbox, Todoist, Airtable, Linear, ClickUp, monday.com, Miro, Sentry, Supabase (đăng nhập trên trình duyệt của bạn, hub không thấy mật khẩu),
  GitHub (dán token), Context7, DeepWiki, Microsoft Learn, Hugging Face (không cần tài khoản). Dịch vụ khác có MCP server thì bấm **Tự thêm**.
  - Mỗi lần agent dùng một công cụ, nó hỏi bạn trước. Quyền đăng nhập nằm trong `<data dir>/mcp-logins.json`, không nằm trong bản sao lưu.
  - Kết nối chạy trên máy **không** nhận khoá nào của hub (khoá trong `.env`, biến môi trường có tên dạng KEY, TOKEN, PASSWORD…). Nó cần khoá gì thì ghi vào ô **Biến môi trường** của chính kết nối đó.
  - Server tự chuyển sang địa chỉ khác, hoặc đòi quyền đăng nhập của dịch vụ khác, thì hub dừng lại và không gửi khoá đi.
  - Đổi địa chỉ hoặc lệnh của một kết nối thì phần "luôn cho phép" của nó được xoá, agent hỏi lại từ đầu. Tắt hoặc xoá kết nối là chương trình của nó dừng luôn.
  - File `mcp.json` bị hỏng thì trang báo ngay, và bản hỏng được cất riêng (`mcp.hong-….json`) trước khi lưu bản mới.
  - Gmail, Google Drive, Slack chưa có: họ chỉ cho ứng dụng đã được duyệt trước đăng nhập.
- **Plugin**: dán link GitHub hoặc đường dẫn thư mục theo dạng plugin của Claude Code, xem bên trong có gì rồi mới cài.
  - Hub dùng skill và kết nối của plugin. Kết nối luôn tắt cho tới khi bạn bật. Lệnh, hook và agent phụ thì bỏ qua, và không có gì được chạy lúc cài.
  - Bản cài nằm trong `<data dir>/plugins`. Gỡ plugin là xoá bản đó cùng kết nối của nó. Cập nhật bị lỗi thì bản cũ vẫn còn nguyên.
  - Cài được cả bằng lệnh, ở CLI, Telegram, VS Code: xem [`/plugin`](viec-hang-ngay.md#plugin-và-skill-tự-dùng).
- **Skill**: viết, sửa, bật tắt, xoá skill. **Trí nhớ**: xem, thêm, quên từng điều.
- Còn lại: viết code, dự án, tra cứu, việc hằng ngày, quyền riêng tư, bot Telegram, sao lưu và kiểm tra.

Đổi các mục trong `.env` xong thì bấm **Khởi động lại** ngay trên trang: cửa sổ và cuộc trò chuyện vẫn còn. Bot Telegram chạy riêng nên có nút khởi động lại của nó.

Trang chỉ mở được trên chính máy này (`127.0.0.1`), kèm mã riêng cho mỗi lần chạy. Lỗi khi mở nằm ở `~/.agent-hub/logs/web.log`.
Tên môi trường conda trong hai file `.bat` là `agent-hub`; bạn dùng tên khác thì sửa ở đó.
