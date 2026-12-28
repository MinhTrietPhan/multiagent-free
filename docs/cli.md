[← Mục lục tài liệu](README.md)

# CLI

```text
hub
/research Tin tức AI mới nhất hôm nay
/research deep so sánh chi phí xe điện và xe xăng ở Việt Nam
/qa Giải thích ModelRouter
/search ModelRouter
/context full cho .
/code trong dự án "D:\path\to\project" thêm hàm ... vào src/utils.py
/code plan thêm đăng nhập và phân quyền
/code tiếp
/git commit push
/run test
/data D:\so-lieu\ban-hang.xlsx | tổng doanh thu theo tháng, vẽ biểu đồ
/browse localhost:5173 mobile
/review pr 12
/usage
/privacy
/allow
/recall train_model
/review
/undo
/doc D:/tai-lieu/hop-dong.pdf | thời hạn thanh toán?
/doctor
/agents
/models
/help
```

Các lệnh `/chat`, `/qa`, `/search`, `/context`, `/research`, `/code`, `/git`, `/run`, `/data`, `/browse`, `/web` gọi agent trực tiếp, không qua bước định tuyến. Câu không có prefix được Python định tuyến theo từ khoá (tắt bằng `HUB_KEYWORD_ROUTER=false`). Câu mơ hồ vào thẳng Chat, không tốn request điều phối:
- Chat trả lời được (trò chuyện, kiến thức chung, code mẫu) thì trả lời luôn: tổng **1 request**.
- Cần đọc/sửa dự án hoặc tra web: Chat chỉ trả về khối `handoff`, hub chuyển nguyên tin nhắn cho QA/Code/Research. Tổng 2 request, nhưng người quyết định đã thấy lịch sử hội thoại. Mỗi lượt chuyển tối đa một lần.
- Gõ `/chat` thì Chat không chuyển việc.
- Muốn quay lại kiểu cũ (1 request LLM điều phối cho câu mơ hồ, có thể giao song song nhiều agent): `HUB_LLM_ROUTER=true`.

Muốn chắc chắn dùng Code Agent thì cứ gọi `/code`.

Các lệnh khác trong CLI:

- `/usage`: request và token hôm nay, so với `HUB_LIMITS`.
- `/usage errors [số ngày]` (mặc định 7): model nào lỗi hoặc trả lời rỗng, vì sao, mất bao lâu. Trả lời rỗng thì hub tự hỏi model kế tiếp một lần.
- `/usage routes [số ngày]` (mặc định 7) đọc log định tuyến. Mỗi lượt ghi: cách định tuyến (`forced`, `keyword`, `chat`…), Chat có chuyển việc không và chuyển cho ai, agent trả lời, số request, token, thời gian, 160 ký tự đầu câu (đã che secret). Báo cáo gồm:
  - tỉ lệ Chat tự trả lời so với chuyển việc;
  - chi phí trung bình theo từng đường đi;
  - các câu bị chuyển việc gần nhất, là ứng viên cho luật từ khoá.

  Log chỉ nằm trên máy (`usage.sqlite3`), tắt bằng `HUB_TURN_LOG=false`.
- `/privacy`: những gì đã gửi lên Gemini gần đây.
- `/recall <từ khoá>`: tìm trong hội thoại cũ bằng SQLite FTS5, không dấu, không gọi LLM.
- `/open <tên trang | link | từ khoá>` và `/youtube <từ khoá>`: mở trang hoặc **tìm rồi phát luôn** video YouTube
  trên máy đang chạy hub, bằng code (0 request) ([opener.py](../src/hub/opener.py)). Nói tự nhiên cũng được:
  "mở youtube hoạt hình cho bé", "cho bé xem phim hoạt hình", "bật nhạc thư giãn", "mở gmail giúp tôi".
  Muốn tự chọn: nói "tìm video hoạt hình" (hoặc `/youtube tìm hoạt hình`), hub gửi 5 video kèm kênh và thời lượng; bấm nút
  trong Telegram hoặc nhắn "chọn 2" để phát. Phát nhầm thì bấm **Chọn video khác**.
  Câu nói về file, code, lỗi hay localhost vẫn đi tới agent như cũ. Qua Telegram (cả tin nhắn thoại) thì trang mở trên
  máy tính ở nhà, hợp với bot chạy nền. Tên có sẵn: youtube, gmail, zalo, facebook, drive, maps, shopee, vnexpress…;
  thêm tên riêng bằng `HUB_OPEN_SITES`. YouTube phát trong [một tab Chrome của bạn](viec-hang-ngay.md). `HUB_YOUTUBE_KIDS=1`:
  yêu cầu cho bé mở YouTube Kids thay vì phát video đầu tiên. `HUB_OPEN=0` để tắt (máy chủ không màn hình).
- `/compress [ai] [giữ N]`: nén hội thoại dài. Các lượt cũ gộp thành **một bản tóm tắt** (câu hỏi, file, số liệu, việc còn dở),
  `N` lượt mới nhất giữ nguyên (mặc định `HUB_COMPRESS_KEEP=4`). Mặc định tóm tắt bằng code (0 request); `/compress ai`
  để model viết (1 request, lỗi thì quay về bản bằng code). Mọi agent đọc bản tóm tắt ở đầu lịch sử, nên các lượt cũ
  không bị "quên" như khi chỉ cắt cửa sổ; checkpoint trên đĩa cũng nhỏ lại. Lịch sử đầy đủ vẫn còn cho `/recall`.
  Có ở CLI, Telegram và VS Code (mỗi khung chat nén riêng).
- `/review [đường dẫn]`: review các thay đổi chưa commit của project đang chọn (1 request). `/review pr <số> [gửi]`: review một pull request GitHub, `gửi` để đăng góp ý lên PR. Xem [Tiện ích](du-an.md#tiện-ích).
- `/undo`, `/undo list`, `/undo <id>`, `/undo yes <id>`: xem hoặc hoàn tác một lần sửa code của `/code` (0 request). Ngay sau khi sửa code, nói "trả lại như cũ đi" là hoàn tác luôn lần vừa sửa.
- Nói tiếp một câu ngắn cũng được, đều 0 request: "đổi thành 9h" (dời lời nhắc vừa đặt), "khỏi nhắc nữa", "nhắc trước 15 phút", "mở nhạc rồi 1 tiếng nữa tắt máy", "xem xong rồi tắt", "mở word với chrome", "máy sao chậm vậy", "cuối tuần Đà Lạt có mưa không".
- `/doc <đường dẫn> | <câu hỏi>`: hỏi một file PDF/DOCX/văn bản/code hoặc ảnh; bỏ câu hỏi để tóm tắt (1 request).
- **Ảnh trong terminal** (Gemini đọc ảnh trực tiếp, không cần model khác):
  - Kéo file ảnh vào cửa sổ terminal (đường dẫn được dán vào tin nhắn), hoặc chụp bằng `Win+Shift+S` rồi gõ `/paste [câu hỏi]`.
  - Không có tên agent: Gemini trả lời thẳng về ảnh (1 request). Ví dụ: `/paste lỗi này là gì?`.
  - Có tên agent (`/code`, `/qa`, `/research`…): Gemini chép nội dung ảnh thành chữ (log, traceback, code được chép nguyên văn; sơ đồ thành danh sách khối/mũi tên), rồi agent chạy như bình thường với phần chữ đó (+1 request). Ví dụ: `/paste /code sửa lỗi này trong dự án "D:\proj"`.
  - Tối đa 4 ảnh/lần, mỗi ảnh ≤ `HUB_IMAGE_MAX_MB` (mặc định 8); ảnh lớn được thu nhỏ còn cạnh dài 1568 px. Ảnh dán từ clipboard lưu ở `<HUB_DATA_DIR>/uploads/cli/` (giữ 10 ảnh gần nhất).
  - **Chữ trong ảnh không che được** (key, email, đường dẫn…): mỗi lần gửi đều có cảnh báo, egress log ghi `[ảnh <mime> sha256:…]` thay cho nội dung. Tắt hẳn bằng `HUB_IMAGES=false`.
- `/doctor [ping]`: kiểm tra cài đặt; `ping` gọi thử Gemini 1 request. Không bao giờ in giá trị key.
- `/skills`, `/tools`, `/tool <name> <JSON>`, `/history`, `/memory`, `/remember`, `/reset`, `exit`.

Trong lúc chờ, CLI hiện một dòng `⠋ Đang trả lời… <bước> · 12s` (ví dụ "Tìm: tin AI (vòng 1)", "chờ Gemini (gemini-2.5-flash)", "Chạy kiểm tra: pytest"). Dòng này được xoá trước khi in câu hỏi hoặc câu trả lời. Tắt bằng `HUB_SPINNER=false`.

Phiên làm việc được lưu bền trong `<HUB_DATA_DIR>/checkpoints.sqlite3`. Nếu bạn thoát khi Code Agent đang chờ duyệt patch hoặc đang hỏi chọn project, lần mở `hub` sau sẽ hỏi lại đúng câu đó (Enter để bỏ qua). `HUB_CHECKPOINT=memory` quay về cách cũ (mất khi thoát).

Chạy độc lập Context Agent (không dùng LLM):

```powershell
repo-context <project-path>
```
