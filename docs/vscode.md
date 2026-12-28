[← Mục lục tài liệu](README.md)

# VS Code

Extension trong `vscode-extension/` đưa hub vào VS Code: khung chat ở thanh bên trái, tự gửi kèm file đang mở và đoạn đang chọn. Khi Code Agent đề xuất sửa file, mỗi file mở trong **trình diff của VS Code** (trái: file trên đĩa, phải: bản đề xuất). Bấm **Duyệt và ghi** hoặc **Huỷ** trong khung chat hoặc trên thông báo. Chưa có gì được ghi trước khi bạn duyệt.

**Cài đặt:** xem [Bước 5 của phần Cài đặt](cai-dat.md#bước-5-cài-extension-vs-code-build-cả-extension-lẫn-webview) (build extension và webview, cài `.vsix`, đặt `agentHub.pythonPath` và `agentHub.hubDir`).

**Cách dùng**
- Biểu tượng **Agent Hub** ở thanh bên trái → gõ câu hỏi như trong CLI. Không có prefix thì hub tự định tuyến.
- Gõ **`/`** để hiện 12 lệnh hay dùng; gõ thêm chữ để tìm các lệnh và agent khác (`/qa`, `/review`, `/doc`…, `/help tất cả` liệt kê hết); dùng mũi tên và Enter để chọn.
- **Đính kèm file:** nút 📎, gõ **`@`** để chọn file trong workspace, kéo file từ Explorer vào ô nhập (giữ Shift), hoặc dán ảnh chụp màn hình bằng Ctrl+V. Một file tài liệu hoặc ảnh không kèm agent được trả lời trực tiếp (1 request); kèm `/code`, `/qa`… thì nội dung file được đưa cho agent đó.
- File đang mở hiện thành chip trên ô nhập (bấm để tắt gửi kèm). Đường dẫn file trong câu trả lời bấm được để mở; khối code có nút sao chép và chèn vào editor; sau khi Code Agent sửa file có nút **Hoàn tác**.
- Chuột phải vào đoạn code đang chọn → **Agent Hub: Hỏi về đoạn đang chọn**.
- Câu hỏi của agent (chọn project, menu, "CODE AGENT hỏi bạn") hiện thành nút bấm; vẫn gõ trả lời được.
- Trước khi áp dụng, extension cảnh báo nếu file có thay đổi chưa lưu hoặc đã đổi từ lúc agent đọc.
- Nút **+** trên khung chat mở cuộc trò chuyện mới. Lịch sử và câu hỏi đang chờ được giữ khi đóng/mở lại VS Code.
- Log backend: lệnh **Agent Hub: Mở log**.

**Trang Cài đặt**: bấm biểu tượng ⚙ trên khung chat, gõ `/settings`, hoặc chạy lệnh **Agent Hub: Cài đặt**. Trang này có:
- **Tổng quan**: phiên bản, Python, đường dẫn `.env` và thư mục dữ liệu, agent nào dùng model nào, gói tuỳ chọn đã cài chưa.
- **Model & API, Workspace, Quyền riêng tư, Research, Ảnh & tài liệu, Telegram**: sửa các khoá trong `.env`.
  - Secret (API key, token) không bao giờ hiện ra, chỉ hiện "Đã đặt (••••1234)". Để trống ô secret là giữ nguyên giá trị cũ.
  - Mỗi lần lưu, bản cũ được giữ ở `.env.bak`, rồi backend tự khởi động lại.
  - Bot Telegram chạy riêng, nên phải khởi động lại bot thì mới nhận cài đặt mới.
- **Code Agent**: số vòng, giới hạn request, tự chạy kiểm tra… (giống `/code config`). Chế độ `auto` vẫn chỉ bật được bằng cách sửa tay file JSON.
- **MCP**:
  - Thêm, sửa, bật/tắt, xoá các MCP server mà hub kết nối tới: lệnh chạy local (stdio) hoặc URL (HTTP).
  - **Agent Chat tự dùng tool của các server đang bật** khi câu hỏi cần, vd "xem issue mới trên github", "dùng tool calc tính…".
    - Trước mỗi lần gọi, agent hỏi **Cho phép / Luôn cho phép / Bỏ qua**, hiện rõ tool và tham số.
    - "Luôn cho phép" chỉ áp dụng cho đúng tool đó. Muốn bỏ thì bấm "Hỏi lại trước khi gọi" ở trang MCP.
    - Mỗi câu hỏi gọi tối đa 3 vòng tool. Kết quả tool được gửi cho Gemini dưới dạng dữ liệu, qua gateway như mọi prompt (có che dữ liệu nhạy cảm và ghi nhật ký gửi đi).
    - Câu nhắc tên server (vd "github") hoặc chữ "mcp" được chuyển thẳng cho agent Chat. CLI và Telegram cũng hỏi như vậy (Telegram có nút).
  - **Kiểm tra kết nối** liệt kê tool của server, không cần cài thêm gói.
  - Nhập server từ Claude Desktop hoặc Cursor. Server được nhập vào ở trạng thái tắt.
  - Lệnh và cấu hình JSON để dùng chính Agent Hub làm MCP server.
- **Lượng dùng & kiểm tra**: `/usage`, `/privacy`, `/doctor`.

**Cách hoạt động**: extension chạy `python -m hub.interfaces.vscode.server` (`hub-serve`), nói chuyện bằng JSON lines qua stdin/stdout. Workspace folder đang mở (và `agentHub.extraWorkspaceRoots`) được hub tự nhớ là thư mục được phép, cộng với `HUB_WORKSPACE_ROOTS` trong `.env`; CLI và Telegram cũng dùng được các thư mục này. Mọi request Gemini vẫn đi qua gateway như CLI. VS Code chỉ dùng chế độ duyệt: nếu Code Agent đang ở `approval_mode=auto`, backend từ chối thay vì sửa file mà không cho xem diff.
