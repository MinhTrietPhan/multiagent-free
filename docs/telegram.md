[← Mục lục tài liệu](README.md)

# Telegram Bot

Bot chạy trên chính máy bạn bằng long polling: không cần IP public, webhook hay VPS, nhưng máy phải bật, có mạng và
đang chạy `hub-telegram`. Việc chạy lâu có một tin nhắn báo từng bước rồi hiện dần câu trả lời, kèm nút **Dừng** (chỉ dừng
đúng việc đó; `/stop` dừng tất cả). Gặp lỗi thì có nút **Thử lại**. Lịch sử Telegram dùng thread riêng (không lẫn với CLI) trong cùng `HUB_DATA_DIR`.

**Tạo bot** (một lần):

1. Trong Telegram, nhắn cho `@BotFather`, gõ `/newbot`, làm theo hướng dẫn rồi chép **token** của bot.
2. Lấy **user id dạng số** của bạn, ví dụ bằng `@userinfobot`.
3. Không gửi token cho ai. Lỡ lộ thì thu hồi trong BotFather và tạo token mới.

Cài extra `telegram`, rồi cấu hình trong `.env` (không commit `.env`):

```dotenv
HUB_TELEGRAM_BOT_TOKEN=<token từ @BotFather>
HUB_TELEGRAM_ALLOWED_USER_ID=<user id số của bạn>   # chỉ tài khoản này dùng được bot
```

```powershell
conda activate agent-hub
hub-telegram
```

`HUB_TELEGRAM_ALLOWED_USER_ID` là bắt buộc: thiếu thì bot không chạy, và mọi tài khoản khác đều bị từ chối. Chạy kiểu này thì giữ terminal mở, dừng bằng `Ctrl+C`.

## Mã PIN và khoá bot

Ai cầm được điện thoại (hoặc tài khoản Telegram) của bạn thì cũng ra lệnh được cho máy tính. Đặt mã PIN để việc quan
trọng phải nhập mã ([guard.py](../src/hub/guard.py)):

```powershell
hub pin set        # hoặc gõ /pin set trong cửa sổ Agent Hub; 4-12 chữ số
```

- **Hỏi mã:** agent `/code`, `/run`, `/git`, `/web`, `/pc`, `/manager` (kể cả khi bạn nói tự nhiên, và khi trả lời `y` cho một patch đang chờ),
  `/screen`, `/look`, `/find`, `/file`, `/clip`, `/key`, `/record`, `/task`, `/save`, `/docs`, `/backup`, `/auto`, `/skill`, `/plugin`, `/undo`, `/allow`, `/schedule`,
  gửi góp ý lên GitHub. **Không hỏi:** trò chuyện, research, YouTube, nhắc việc, thời tiết… và mọi thứ gõ ngay trên máy tính.
- Nhập bằng bàn phím nút trong Telegram, nên mã không nằm trong lịch sử chat. Đúng mã thì yêu cầu vừa rồi tự chạy tiếp, và
  dùng được 8 giờ (`HUB_PIN_HOURS`). Lỡ gõ `/pin 4821` vào chat thì bot xoá tin nhắn đó.
- Sai 5 lần liên tiếp thì bot tự khoá, chỉ mở lại được trên máy tính: `/pin unlock` (hoặc `hub pin unlock`).
- **`/lock`** (hoặc nhắn "khoá bot"): dừng việc đang chạy và khoá bot ngay. Bot không trả lời gì ngoài bàn phím PIN; lịch chạy và lời
  nhắc đợi tới khi mở khoá. Chưa đặt PIN thì chỉ mở lại được trên máy tính.
- Chỉ lưu mã băm trong `<HUB_DATA_DIR>/guard.json`; file này không nằm trong bản sao lưu. Quên mã: đặt mã mới trên máy tính.

## Chạy nền, tự bật khi mở máy

Không muốn giữ terminal? Cho bot chạy nền ([service.py](../src/hub/interfaces/telegram/service.py)). Bot chạy ẩn, không
cần mở terminal hay VS Code, bị lỗi thì tự chạy lại (chờ 5 giây, 10 giây… tối đa 5 phút):

```powershell
hub telegram start            # bật chạy nền; báo ✅ khi Telegram đã nhận token
hub telegram status           # đang chạy không, tên bot, có tự bật khi đăng nhập không
hub telegram stop             # dừng · hub telegram restart sau khi đổi .env
hub telegram log              # 40 dòng log cuối (log ở <HUB_DATA_DIR>/logs/telegram.log, giữ thêm 5 lần chạy trước)
hub telegram autostart on     # tự bật mỗi khi đăng nhập máy · autostart off để thôi
```

Hoặc trong VS Code: **Agent Hub: Cài đặt → Telegram → Chạy nền**, có công tắc **Tự bật khi mở máy** và các nút
Bật / Dừng / Khởi động lại / Xem log.

- Tự bật khi đăng nhập chỉ áp dụng cho tài khoản của bạn, không cần quyền admin. Windows: khoá `Run` của người dùng
  (thấy và tắt được trong Task Manager → Startup apps, tên `AgentHubTelegram`). Linux: systemd user unit (không có
  systemd thì `~/.config/autostart`). macOS: LaunchAgent.
- Mỗi lúc chỉ chạy một bot: hai bot cùng token sẽ tranh tin nhắn (Telegram báo 409 Conflict). Mở `hub-telegram`
  trong terminal khi bot đang chạy nền thì nó báo đã có bot và thoát.
- Khi rảnh bot tốn khoảng 100 MB RAM, CPU gần như 0, và không tốn request Gemini khi không có tin nhắn.
- Tin bạn gửi khi bot đang tắt mà đã quá 5 phút thì bot hỏi **Làm đi / Bỏ qua**, không tự làm. Sửa một tin đã gửi không làm nó chạy lại.
- Log không chứa token. Token sai hoặc đã bị thu hồi thì bot dừng hẳn và log ghi cách sửa, không chạy lại mãi.
- `hub update` tự khởi động lại bot đang chạy nền.

Gõ `/` để thấy 12 lệnh hay dùng: `/code`, `/research`, `/project`, `/new`, `/sessions`, `/undo`, `/youtube`, `/screen`, `/status`, `/stop`, `/lock`, `/help`. Các lệnh khác vẫn gõ được; `/help tất cả` liệt kê hết.

Bot có `/start`, `/help`, `/agents`, `/reset`, `/usage`, `/privacy`, `/recall <từ khoá>`, `/compress`, `/model`, `/open`, `/youtube`, `/review`, `/undo`, `/doctor`, `/doc` và một lệnh cho mỗi agent (`/qa`, `/search`, `/context`, `/research`, `/code`, `/git`, `/run`, `/data`, `/browse`).

- **Tin nhắn trạng thái:** ngay khi bạn gửi, bot trả lời `⏳ Đang xử lý… · 0s` rồi sửa tin nhắn đó theo từng bước (`⏳ Đọc trang 2/4 · 9s`), đồng thời giữ trạng thái "đang nhập…". Có câu trả lời thì tin nhắn trạng thái được xoá.
- **Gửi link:** tin nhắn có `https://…` được tóm tắt theo trang đó, hoặc trả lời câu hỏi kèm theo link (1 request). Link YouTube, GitHub, X, Reddit, Stack Overflow, bài báo PubMed/PMC được đọc qua dữ liệu công khai của trang (xem [Research Agent](research-agent.md)).
- **Gửi ảnh:** gửi ảnh thường (photo) hoặc gửi ảnh dạng file (giữ nguyên chất lượng). Caption là câu hỏi; không có caption thì bot mô tả ảnh (1 request). Caption `/code …`, `/qa …`, `/research …`: Gemini chép nội dung ảnh thành chữ rồi agent đó xử lý (+1 request), ví dụ chụp traceback rồi caption `/code sửa lỗi này`. Hỏi tiếp bằng `/doc <câu hỏi>`. Chữ trong ảnh không được che; tắt bằng `HUB_IMAGES=false`.
- **Gửi file:** PDF, DOCX hoặc file văn bản/code (cần extra `docs` cho PDF/DOCX). Caption là câu hỏi; không có caption thì bot tóm tắt. Hỏi tiếp bằng `/doc <câu hỏi>`, xoá file đã tải bằng `/doc clear`. File `.xlsx`/`.csv` đi vào [Data Agent](agent-khac.md#data-agent).
- **Gửi video:** video thường, video tròn, GIF hoặc video gửi dạng file, tới 20 MB (Telegram không cho bot tải lớn hơn). Chú thích là câu hỏi; không có chú thích thì bot tóm tắt (1 request). Hỏi tiếp: "video đó có nói về giá không". Xem [Xem video](viec-hang-ngay.md#xem-video).
- **Tin nhắn thoại:** nói thay vì gõ. Bot chuyển giọng nói thành chữ, hiện lại `🎤 «…»` để bạn thấy nó nghe đúng không, rồi xử lý như tin nhắn gõ (kể cả trả lời "có" cho câu hỏi đang chờ). File âm thanh bị xoá ngay sau khi chuyển.
  - `HUB_VOICE=auto` (mặc định): dùng Whisper trên máy nếu đã `pip install -e ".[voice]"` (0 request, âm thanh không rời máy), nếu chưa thì Gemini (1 request; âm thanh không che được thông tin nhạy cảm). `local`, `gemini`, `off` để chọn hẳn.
  - `HUB_WHISPER_MODEL` (mặc định `small`; `medium` nghe tiếng Việt tốt hơn nhưng chậm hơn), `HUB_VOICE_MAX_SECONDS` (mặc định 180).
- **Ảnh chụp và biểu đồ:** ảnh chụp của `/browse` được gửi thành ảnh, biểu đồ của `/data` thành file `.svg`. Bot chỉ gửi file do chính hub tạo trong data dir.
  - File được lưu ở `<HUB_DATA_DIR>/uploads/<chat>/`; bot chỉ giữ 5 file gần nhất mỗi chat.
  - Tên file giống file bí mật (`.env`, `id_rsa`, `credentials.json`…) bị từ chối **trước khi tải về**. File lớn hơn `HUB_DOC_MAX_MB` (mặc định 10, tối đa 20 MB) cũng bị từ chối.

**Lịch chạy bằng câu tự nhiên** (`/schedule`, có ở Telegram, VS Code và CLI; đọc thời gian bằng luật, 0 request):

```text
/schedule 07:30 /research tin AI hôm nay              # mỗi ngày 07:30 (giờ máy); cũng hiểu 8h, 8h30, 9 giờ tối, 8pm
/schedule mỗi thứ 2 lúc 8h /research tin AI tuần này  # thứ 2, t2, thứ 2 đến thứ 6, t2-t6, chủ nhật, monday…
/schedule ngày thường 17h30: tóm tắt việc hôm nay      # ngày thường / cuối tuần
/schedule ngày 1 hằng tháng 9h /git status             # ngày / mùng N mỗi tháng
/schedule mỗi 2 tiếng /run test                        # mỗi N phút / tiếng (tối thiểu 5 phút), mỗi giờ; mỗi 2 ngày, cách ngày
/schedule ngày mai 7h nhắc tôi nộp báo cáo             # một lần: hôm nay, ngày mai, 25/12, ngày 5 tháng 3, thứ 2 tuần sau
/schedule 0 8 * * 1-5 | /research tin công nghệ        # cron 5 trường
/schedule list
/schedule del <id>
```

- Viết tiếng Việt có dấu, không dấu hoặc tiếng Anh. Lệnh cần chạy là phần sau: từ chữ `/agent` đầu tiên, sau `:` / `|` /
  `->`, hoặc đơn giản là phần chữ không thuộc thời gian ("mỗi sáng 7h tóm tắt tin AI"). Không hiểu thì hub nói rõ chữ nào
  và cho ví dụ; tạo xong thì báo **lần chạy tới**.
- **Ai chạy lịch:** bot Telegram (`hub-telegram`) hoặc backend của khung chat VS Code, cái nào đang mở. Mở cả hai thì
  một file khoá đảm bảo mỗi lần chỉ chạy một lần. Không cái nào mở thì lịch chờ; lần lỡ chỉ chạy bù trong
  `HUB_SCHEDULE_CATCHUP_MINUTES` phút (mặc định 30), lịch lặp không dồn lại nhiều lần. Lịch chạy một lần, hằng tuần hay hằng
  tháng mà lỡ quá lâu thì hub báo để bạn gửi lại; lời nhắc lỡ thì vẫn được báo, kèm giờ gốc (trừ loại lặp trong ngày như "mỗi 30 phút"). Bot đang khoá thì lịch đợi mở khoá.
- **File lịch hoặc lời nhắc bị hỏng:** hub giữ bản cũ thành `….hong-<ngày>.json`, báo cho bạn rồi bắt đầu file mới.
- **Rớt mạng:** bot thử gửi lại; vẫn không được thì giữ câu trả lời, kết quả và lời nhắc (kể cả khi bot khởi động lại), có mạng lại thì gửi theo thứ tự, kèm giờ gốc.
- **Kết quả gửi về cả hai nơi:** Telegram (qua bot, hoặc Bot API khi lịch chạy trong VS Code; cần
  `HUB_TELEGRAM_BOT_TOKEN` + `HUB_TELEGRAM_ALLOWED_USER_ID`) và VS Code (hiện trong khung chat kèm thông báo, lưu vào lịch
  sử; VS Code đang đóng thì hiện lần mở sau, giữ tối đa 7 ngày).
- Lịch lưu trong `<HUB_DATA_DIR>/schedules.json` (tối đa 10 lịch; lịch `HH:MM` cũ vẫn chạy). Telegram chỉ chạy lịch của
  user được phép và lịch tạo trên máy này (CLI/VS Code).
- Mỗi lịch chạy trong một thread riêng, nên không bị hiểu nhầm là câu trả lời cho câu hỏi đang chờ. Agent cần hỏi lại
  (duyệt patch…) thì lịch dừng ở đó và ghi chú trong kết quả. Trong VS Code, lịch chạy xen giữa các yêu cầu của bạn (yêu
  cầu mới chờ lịch đang chạy xong). Tắt việc chạy lịch trong VS Code: `HUB_VSCODE_SCHEDULES=0`.

Khi agent cần hỏi lại (chọn project, duyệt patch, câu hỏi của Code Agent), bot gắn **nút bấm** dưới câu hỏi: `✅ Áp dụng` / `❌ Huỷ` / `📄 Diff` cho patch, số thứ tự khi chọn dự án, `1 · map`… cho menu context, `⏹ Dừng` cho câu hỏi của Code Agent. Nút chỉ gửi đúng chữ bạn có thể gõ (`y`, `n`, `diff 2`, `1`…). Mỗi nút gắn với đúng câu hỏi đã hiện: bấm nút của một câu hỏi cũ (patch trước, trang diff đã qua) bị từ chối, nên không thể duyệt nhầm patch khác. Vẫn có thể **trả lời bằng tin nhắn tiếp theo**; tin nhắn đó được dùng làm câu trả lời. Câu hỏi đang chờ được lưu trong checkpoint SQLite, nên restart bot vẫn trả lời tiếp được. Gửi một lệnh agent (`/qa …`, `/code …`) thay vì trả lời thì yêu cầu đang chờ bị bỏ (không có file nào bị ghi trước khi bạn duyệt).

Bản sửa đang chờ duyệt **không mất** khi bạn hỏi chuyện khác: câu hỏi được trả lời riêng, nút duyệt vẫn dùng được. Một việc sửa code mới thì xếp hàng sau nó, kèm nút `↪ Huỷ bản sửa cũ, làm việc này luôn`.
