[← Mục lục tài liệu](README.md)

# Việc hằng ngày

Các lệnh dưới đây chạy bằng code nên đa số **không tốn request**. Dùng được ở Telegram, VS Code và CLI; hầu hết nói tự nhiên cũng được (ví dụ trong ngoặc kép). Trong nhóm Telegram, các lệnh đọc dữ liệu riêng (file, màn hình…) bị từ chối.

| Lệnh | Làm gì | Request |
|---|---|---|
| `/stop` | Dừng việc đang chạy, kể cả lúc đang chờ model, chạy lệnh, chạy test hoặc commit/push | 0 |
| `/remind` · "30 phút nữa nhắc tôi cho bé uống sữa" | Nhắc một lần hoặc lặp lại; tin nhắc có nút Xong / nhắc lại sau | 0 |
| `/timer` · "45 phút nữa tắt video" | Hẹn giờ tắt video, tắt tiếng, khoá máy, cho máy ngủ, tắt máy (chừa 60 giây để huỷ) | 0 |
| "mở youtube hoạt hình" · "mở chrome bật youtube" · "tìm video …" rồi "chọn 2" | Phát YouTube trong Chrome của bạn, lên trước và toàn màn hình; chọn video khác vẫn dùng tab đó | 0 |
| `/loa` · "chuyển loa sang main" · "đang dùng loa nào" | Xem các loa của máy, chuyển sang loa khác (bấm nút để quay lại loa cũ) | 0 |
| `/set` · "độ sáng 40%" · "tắt mic" · "giảm tiếng chrome" · "chuyển sang chế độ tối" · "bật bluetooth" · "đừng cho máy ngủ" | Chỉnh máy tính: độ sáng (cả màn hình rời hỗ trợ DDC/CI), micro, tiếng của riêng một ứng dụng, giao diện, Bluetooth, giữ máy thức, mở trang cài đặt, dọn thùng rác (hỏi lại) | 0 |
| `/info` · "đang nối wifi nào" · "kiểm tra tốc độ mạng" · "cái gì đang ăn cpu" | Mạng và IP, tốc độ tải (đo tới Cloudflare), chương trình tốn CPU, RAM nhất | 0 |
| `/win` · "thu nhỏ hết cửa sổ" · "chia đôi màn hình chrome và word" · "đưa chrome sang màn hình kia" | Xếp cửa sổ | 0 |
| `/clip` · "copy vào máy: …" · "clipboard đang có gì" | Đọc và ghi clipboard của máy; không gửi cho model | 0 |
| `/viet notepad \| <chữ>` · "mở notepad rồi điền «mua sữa»" · "mở word rồi viết một bài thơ" | Ghi chữ vào **trang mới** của Notepad hoặc Word rồi đọc lại để kiểm tra. Không đụng file đang mở, chưa lưu thành file | 0 (nhờ soạn bài: 1) |
| `/tab` · "mở tab mới" · "bật full màn netflix" · "thoát full màn netflix" | Trình duyệt trên máy: mở tab mới, gõ chữ vào thanh địa chỉ (không tự bấm tìm), phóng một trang ra toàn màn hình | 0 |
| `/key` · "nhấn phím enter" · "gõ vào máy: …" | Nhấn phím, gõ chữ vào cửa sổ đang ở trước. Chỉ từ Telegram; không gõ vào cửa sổ dòng lệnh | 0 |
| `/record` · "quay màn hình 10 giây" | Quay video màn hình rồi gửi về | 0 |
| `/kill` · "tắt hẳn word đang bị treo" | Tắt hẳn một ứng dụng, hỏi lại trước | 0 |
| `/file` · "gộp 2 file pdf trong downloads" · "tách trang 1-3 của hợp đồng.pdf" · "đổi ảnh bìa sang jpg" · "nén thư mục báo cáo" · "cắt video buổi học từ 1:00 đến 2:30" · "file nào nặng nhất trong ổ D" | Việc với file. Luôn tạo file mới, không ghi đè, không xoá. Gửi ảnh hay file kèm câu nhờ thì làm luôn trên file đó | 0 |
| `/media` · "toàn màn hình" · "video tiếp theo" · "tua tới 2 phút" · "đóng youtube" | Điều khiển video đang phát | 0 |
| "tua tới phút 2" · "lặp lại bài này" · "tốc độ 1.5" · "bật phụ đề" · "hết bài này mở bài …" | Video YouTube: tới đúng chỗ, lặp lại, tốc độ, phụ đề, xếp bài kế tiếp | 0 |
| `/app` · `/show` · `/close` · "đóng chrome" · "tắt cái đang mở trên màn hình" | Mở ứng dụng, đưa cửa sổ lên trước, đóng cửa sổ (như bấm nút X, không ép tắt) | 0 |
| `/status` · "máy còn bao nhiêu pin" · "zalo có đang chạy không" | CPU, RAM, pin, ổ đĩa, cửa sổ đang mở, một ứng dụng có đang chạy không | 0 |
| `/screen` | Chụp màn hình gửi về | 0 |
| `/look` · "màn hình đang báo lỗi gì" | Nhìn màn hình rồi trả lời. Ảnh màn hình được gửi lên Gemini; tắt bằng `HUB_IMAGES=false` | 1 |
| `/video` · "tóm tắt video <link YouTube>" · "video buổi học trong downloads nói gì" | Xem video (hình và tiếng) rồi trả lời kèm mốc thời gian ([Xem video](#xem-video)) | 1 |
| `/viral` · "kênh @tenkenh video nào vượt trội" · "tìm video vượt trội ngách nấu ăn" | Video được xem gấp mấy lần mức thường của chính kênh đó; «vì sao video số 1 nhiều người xem» thì Gemini xem và phân tích ([Cho người làm YouTube](#cho-người-làm-youtube)) | 0 (phân tích: 1) |
| `/niche` · dán link kênh kèm "ngách này còn làm tốt không" · "ngách nấu ăn cho bé còn làm được không" | So các kênh cùng ngách rồi trả lời ([Cho người làm YouTube](#cho-người-làm-youtube)) | 2 |
| `/retention` · gửi file giữ chân của YouTube Studio · "phân tích giữ chân" | Người xem bỏ đi ở đâu; dán link video thì biết lúc đó video nói gì | 0 (xem video: 1) |
| `/find` · "gửi tôi file hợp đồng trong Downloads" | Tìm file theo tên rồi gửi (tối đa 49 MB; không bao giờ gửi `.env`, khoá, kho mật khẩu) | 0 |
| `/folder` · "tạo thư mục ảnh tết ngoài desktop" · "đổi tên nó thành …" · "xoá file đó" | Xem, tạo, đổi tên, chuyển, chép, bỏ vào thùng rác (hỏi trước), đọc file chữ; "nó" là file vừa nói tới | 0 |
| `/fact` · "250 đô là nhiêu" · "hôm nay âm lịch ngày mấy" · "còn mấy ngày nữa tới tết" | Tỷ giá Vietcombank, giá coin, âm lịch, đếm ngày, số request đã dùng hôm nay | 0 |
| `/canh` · "render xong thì báo tôi" · "tải xong thì tắt máy" · "bitcoin dưới 60k thì báo tôi" | Canh ứng dụng, file đang tải, video, giá; xong thì báo hoặc tắt máy, một lần | 0 |
| `/canh` · "theo dõi server.py, lỗi thì báo tôi" · "theo dõi repo langchain-ai/langgraph, có bản mới thì báo tôi" | Canh chương trình chạy nền và repo GitHub ([chi tiết](#script-theo-lịch-canh-github-canh-chương-trình-chạy-nền)) | 0 |
| `/script` · "mỗi ngày 8h sáng chạy sao_luu.py ngoài desktop" · "mỗi 30 phút chạy D:\viec\kiem_tra.ps1" | Chạy file của bạn đúng giờ rồi nhắn kết quả | 0 |
| `/lich` · "mỗi sáng 7h gửi tôi tin công nghệ với thời tiết" · "có lịch gì đang chạy không" | Đặt lịch bằng câu thường; xem và bỏ mọi thứ tự chạy | 0 để đặt |
| `/docs hợp đồng \| câu hỏi` · "trong thư mục Hợp đồng, cái nào hết hạn năm nay?" | Hỏi trên mọi file PDF, Word, văn bản trong một thư mục (cả thư mục con) | 1 (xem danh sách file: 0) |
| `/brief` · "bản tin sáng" · `/weather` | Thời tiết, việc hôm nay, tin tức. Hằng ngày: `/schedule mỗi sáng 7h /brief` | 0 (`ai`: 1) |
| `/say` · `/voice on\|auto\|off` | Đọc thành tiếng; trả lời bằng tin nhắn thoại trong Telegram | 0 |
| `/auto <việc nhiều bước>` | Lập kế hoạch, bạn duyệt rồi máy tự làm từng bước | 1 + số bước `ai` |
| `/skill` | Skill của bạn: chạy, lưu từ cuộc trò chuyện, xem, xoá | kế hoạch đã lưu: 0 để lập lại |
| `/plugin <link>` · "cài plugin https://github.com/…" | Cài thêm skill từ GitHub hoặc thư mục: xem trước, cài, bật tắt, gỡ | 0 |
| `/alerts` · "tắt báo pin" | Chủ động báo: pin yếu, ổ đĩa sắp đầy | 0 |
| `/backup` · "sao lưu dữ liệu hub" | Sao lưu và khôi phục dữ liệu hub; tự làm mỗi tuần | 0 |

### Script theo lịch, canh GitHub, canh chương trình chạy nền

- **Script theo lịch:** nói tên file (hub tìm trong Desktop, Documents, Downloads) hoặc đường dẫn đầy đủ. Nhận `.py` (dùng `.venv` cạnh file nếu có), `.ps1`, `.bat`, `.cmd`, `.js`, `.exe`, `.sh`. Chạy xong hub nhắn những dòng nó in ra; lỗi thì kèm nguyên nhân và cách sửa. Lịch dày hơn 4 tiếng một lần chỉ nhắn lần đầu và khi có thay đổi. Máy tắt đúng giờ đó thì chạy bù trong 6 tiếng. Mỗi lần chạy tối đa `HUB_SCRIPT_MINUTES` phút (30). Script không thấy API key trong `.env` của hub. Chỉ bạn đặt được lịch: AI không tự chọn file để chạy.
- **GitHub:** 30 phút hỏi API công khai một lần, không cần key, không tốn request model. Mặc định canh bản phát hành; nói "commit", "issue" hoặc "pull request" để canh thứ đó. Ban đêm không nhắn, sáng mới nhắn. Không xem được repo riêng tư.
- **Chương trình chạy nền** (python, node, java…): 20 giây xem một lần. Nó tắt, bị lỗi hoặc cổng không trả lời thì hub nhắn mã thoát, lỗi cuối trong file log và cách sửa. Chương trình chỉ in ra cửa sổ của nó thì hub không đọc được lỗi: bấm "Chạy lại" để hub chạy đúng lệnh cũ và giữ log. Lỗi quen được giải thích bằng code (0 request), lỗi lạ tốn 1 request. Chưa canh được container Docker và máy chủ khác.

Nhắc việc, hẹn giờ, `/alerts` và sao lưu hằng tuần chỉ báo về khi bot Telegram đang chạy hoặc khung chat VS Code đang mở (xem [chạy nền](telegram.md#chạy-nền-tự-bật-khi-mở-máy)). Các lệnh điều khiển máy tắt bằng `HUB_PC=0`.

**Nói tự do cũng được.** Câu nào không khớp sẵn một lệnh thì chat tự chọn lệnh, chạy rồi trả lời theo kết quả thật (thường 1 request; thêm 1 khi cần đọc kết quả hoặc thử cách khác). Các giới hạn là code, model không đổi được ([act.py](../src/hub/act.py)):

- Chỉ chạy được các lệnh có sẵn của hub; link phải do chính bạn đưa.
- Tắt máy, cho máy ngủ, xoá, hoặc đóng cửa sổ khi bạn không nhắc tới: phải bấm đồng ý.
- Nội dung file chỉ gửi cho bạn, không đưa lại cho model.
- Câu trả lời nói "đã mở" mà chưa chạy lệnh nào thì bị trả lại để làm thật.

**YouTube** phát trong một tab của Chrome bạn đang dùng (Windows), với tài khoản của bạn. Video sau dùng lại đúng tab mà hub đã mở; tab YouTube bạn tự mở thì không bị thay. `HUB_CHROME_PROFILE=<tên hồ sơ>`: luôn mở bằng hồ sơ Chrome đó (ví dụ hồ sơ có cài adblock); trống thì dùng hồ sơ gần nhất. Hub gõ địa chỉ và phím tắt thay bạn, và chỉ gõ khi cửa sổ Chrome đó đang ở trước, nên đừng gõ phím trong vài giây lúc video đang mở. `HUB_YOUTUBE_WINDOW=1`: phát trong một cửa sổ tách riêng, hồ sơ riêng ở `<data dir>/player-profile`.

**`/alerts`.** Mỗi việc báo một lần: pin khi còn 20% mà chưa cắm sạc, ổ đĩa khi còn dưới 10 GB; đổi bằng `/alerts pin 15`, `/alerts ổ đĩa 20`. Từ 22h đến 7h im lặng (`/alerts im 23h-6h`, `/alerts im tắt`), và tối đa 12 tin một ngày.

**`/backup`.** Mỗi tuần hub tự nén lịch nhắc, lịch chạy, bộ nhớ, skill và lịch sử chat vào `HUB_BACKUP_DIR`; không tự xoá bản cũ. File nén không có mật khẩu bảo vệ. `.env`, `mcp.json` và hồ sơ trình duyệt không nằm trong bản sao lưu vì chứa khoá và phiên đăng nhập: hãy tự giữ riêng. Để trống `HUB_BACKUP_DIR` thì lưu ở một ổ khác trong máy, thường vẫn là cùng một ổ cứng vật lý, nên hãy chọn thư mục OneDrive, Google Drive hay USB, hoặc thỉnh thoảng gõ `/backup gửi` để lấy file về Telegram. `/backup khôi phục <số>` hỏi lại trước khi ghi đè và tự sao lưu dữ liệu hiện tại trước.

**`/docs`.** Tìm thư mục theo tên trong Desktop, Documents, Downloads… và `HUB_FILE_ROOTS`. Code đọc file, chọn các đoạn liên quan nhất (tối đa `HUB_DOCS_CHARS` ký tự, file nào cũng có phần nếu còn chỗ) rồi gửi lên model sau khi che khoá, email, số điện thoại; **tên riêng, địa chỉ, số tiền trong tài liệu vẫn được gửi**. File không đọc được (bản scan, có mật khẩu) hoặc không đủ chỗ được nêu tên trong câu trả lời. Chữ đã đọc được giữ trong `docs_index.sqlite3` trên máy để lần sau nhanh hơn. Tối đa 200 file mới nhất.

**Cần cài đặt thêm** (trang Cài đặt → Việc hằng ngày trong VS Code, hoặc `.env`; đừng gửi các giá trị này qua chat):

- **`/say`, `/voice`:** `pip install -e ".[speech]"`. Chữ cần đọc được gửi tới dịch vụ giọng nói của Microsoft (đã che khoá, email, số điện thoại). `/voice` mặc định tắt; `HUB_TTS=off` để tắt hẳn.

**`/auto` và `/skill`.** Kế hoạch là một danh sách bước, không phải chương trình: chỉ chạy được các bước có sẵn (đọc trang, tìm web, model xử lý chữ, thời tiết, lưu file, nhắc việc, mở trang, đọc thành tiếng). Không có bước nào gửi tin, lấy file hay tắt máy. Nội dung trang web chỉ được chảy vào chữ, không bao giờ thành link hay lệnh, nên một trang web không đổi được kế hoạch. Chạy xong bấm **Lưu thành skill**; lần sau `/skill <tên>`, hoặc tự chạy: `/schedule mỗi sáng 8h /skill <tên>`. Skill lưu ở `<data dir>/skills/<tên>/SKILL.md`.

## Xem video

Gemini xem cả hình lẫn tiếng rồi tóm tắt hoặc trả lời, kèm mốc thời gian như `[2:05]` ([video.py](../src/hub/video.py)). Mỗi lần hỏi tốn 1 request.

| Nguồn | Ví dụ |
|---|---|
| Link YouTube công khai | dán link; "video này nói gì về giá https://youtu.be/…" |
| Video gửi cho bot Telegram (tới 20 MB) | gửi video, chú thích là câu hỏi |
| File trên máy | `tóm tắt video "D:\Quay\buổi 3.mp4"`; "video buổi học trong downloads nói gì" |
| Kéo vào cửa sổ chat (tới 200 MB) | kéo file vào, gõ câu hỏi |

- Hỏi tiếp trong cùng cuộc trò chuyện: "video đó có nói về giao hàng không", "phút mấy nói về giá".
- Mỗi lần xem tối đa 60 phút (`HUB_VIDEO_MAX_MINUTES`); video dài hơn thì xem từng đoạn: "tóm tắt video đó từ phút 60 đến 120".
- Gemini xem tối đa 1 hình mỗi giây, video dài thì thưa hơn, nên có thể sót cảnh quá nhanh.
- File nặng hơn 20 MB hoặc loại Gemini không đọc (mkv, avi…) được thu nhỏ trên máy trước khi gửi (cần `ffmpeg`); file gốc giữ nguyên.
- Video được gửi lên Google, hình và tiếng không che được. Tắt hẳn: `HUB_VIDEO=false`. File trên máy hỏi từ Telegram thì cần mã PIN (nếu đã đặt).

## Cho người làm YouTube

**Ngách còn làm được không** ([niche.py](../src/hub/niche.py)): dán link kênh rồi hỏi "ngách kênh này còn làm tốt không", hoặc "ngách nấu ăn cho bé cạnh tranh không". Model đặt tên ngách và từ khoá; code tìm trên YouTube, mở tối đa 20 kênh, đếm mức lượt xem thường, đang lên hay xuống, bao lâu ra một video; model bỏ kênh khác loại rồi trả lời từ các số đó (2 request, 10-20 giây). Chỉ dán link kênh, không hỏi gì: xem kênh đó đang ra sao (0 request). Các kênh cùng ngách đã tìm được giữ 30 ngày, lần sau so lại cùng với kênh mới. Hub không biết thu nhập và lượng tìm kiếm.

**Kênh của bạn**: gửi link một lần kèm "đây là kênh của tôi", hub nhớ cho mọi cuộc trò chuyện (nằm trong `/memory`, bỏ được bằng một nút; nhóm Telegram không dùng). Sau đó cứ hỏi "kênh tôi sao ít view", "ngách của tôi thế nào", "xem kênh tôi". Code tự đếm xem kênh nhỏ cùng ngách có được xem không và kênh bạn đứng thứ mấy; model góp ý đề tài, tiêu đề.

**Video vượt trội** ([outliers.py](../src/hub/outliers.py)): lượt xem của mỗi video được so với trung vị các video mới nhất của chính kênh đó, nên kênh nhỏ có một video nổ cũng được tìm thấy. Đọc trang công khai của YouTube, không cần key, 0 request.

- Một kênh: "kênh @tenkenh video nào vượt trội", "kênh chíp siêu năng video nào viral", hoặc `/viral <link kênh>`. Nhiều kênh: `/viral @kenh1 @kenh2`. Thêm chữ `shorts` để xem Shorts.
- Một chủ đề: "tìm video vượt trội ngách nấu ăn". Hub lấy tối đa 8 kênh từ kết quả tìm của YouTube, nên có thể lẫn kênh ngoài chủ đề; chỉ hiện video trong 1 năm gần đây.
- "vì sao video số 1 nhiều người xem": Gemini xem video đó rồi phân tích (1 request).
- Chỉ tính các video trên trang đầu của kênh (khoảng 30 video mới nhất); kênh dưới 6 video thì bỏ qua.

**Giữ chân người xem** ([retention.py](../src/hub/retention.py)): YouTube Studio trên máy tính → chọn video → Số liệu phân tích → Mức độ tương tác → biểu đồ giữ chân người xem → nút tải xuống.

1. Gửi file đó (csv, xlsx hoặc zip) cho bot, kéo vào cửa sổ chat, hoặc để trong Downloads rồi nói "phân tích giữ chân" (0 request).
2. Dán link video công khai: Gemini xem các đoạn người xem bỏ đi và nói lúc đó video có gì (1 request). Video chưa công khai thì gửi file phụ đề `.srt`, hub ghép lời nói vào từng đoạn (0 request).

Studio ghi vị trí theo phần trăm, nên cần link, file `.srt` hoặc câu "dài 10:32" để đổi ra phút giây.

## Plugin và skill tự dùng

```
/plugin https://github.com/chủ/repo      xem bên trong, chưa cài gì; ưng thì bấm Cài hoặc gõ /plugin cài
/plugin 12 · /plugin tìm thiết kế         repo là một danh sách plugin: chọn theo số, lọc theo từ
/plugin                                   những gì đã cài
/plugin tắt <tên> · /plugin bật <tên>     cả plugin, hoặc một skill
/plugin cập nhật <tên> · /plugin gỡ <tên> gỡ thì hỏi lại trước
```

- **Tự dùng:** chat, `/code` và `/qa` tự chọn skill hợp với yêu cầu, tối đa 2. Python chọn bằng tên và mô tả của skill (hiểu cả yêu cầu tiếng Việt với mô tả tiếng Anh), không tốn thêm request, chỉ thêm chữ gửi đi. Phải khớp ít nhất hai ý nên câu thường ngày không kéo theo skill nào. Câu trả lời ghi rõ `Dùng skill: …`.
- **Gọi đúng tên:** `/code dùng skill ui-ux-pro-max sửa trang đăng nhập`, hoặc `/skill <tên> <yêu cầu>` để hỏi trong chat. Skill có `disable-model-invocation: true` chỉ chạy khi được gọi tên.
- **File phụ:** file hướng dẫn mà skill nhắc tới được gửi kèm khi liên quan tới yêu cầu. `/code` còn tự mở thêm bằng công cụ `skill`. Chỉ đọc được file chữ nằm trong thư mục của chính skill đó.
- **Không chạy:** script, hook, lệnh và agent phụ của plugin. Skill chỉ là chữ hướng dẫn, và quy tắc xin phép của hub luôn thắng. Dù vậy, chỉ cài từ nguồn bạn tin.
- Trong Telegram `/plugin` hỏi mã PIN và không dùng được trong nhóm. Model không tự cài được, lịch hẹn cũng không.
