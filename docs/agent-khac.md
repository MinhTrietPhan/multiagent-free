[← Mục lục tài liệu](README.md)

# Các agent khác

## Git Agent

`/git` làm việc với git của project đang chọn (hoặc project nêu trong câu). **Mọi lệnh ghi đều được hiển thị trước và chỉ chạy khi bạn trả lời `y`** (nút Cho phép / Bỏ qua trên Telegram và VS Code). Câu như "commit và push", "tạo nhánh feature/x", "mở pull request" cũng tự vào agent này.

| Lệnh | Làm gì | Gemini |
|---|---|---|
| `/git` | Nhánh, đồng bộ với remote, file thay đổi, commit gần nhất | 0 |
| `/git diff [file]` | Diff so với commit gần nhất (file bí mật/riêng tư không hiển thị) | 0 |
| `/git log` | 15 commit gần nhất | 0 |
| `/git branch [tên]` | Không có tên: liệt kê nhánh. Có tên: tạo và chuyển sang (nhánh đã có thì chuyển sang) | 0 |
| `/git commit ["message"]` | Stage mọi thay đổi **trừ file bí mật/riêng tư**, rồi commit. Còn dấu xung đột `<<<<<<<` của một lần gộp dở thì không commit. Không ghi message thì Gemini viết theo diff và phong cách các commit gần đây | 0–1 |
| `/git commit push` | Commit rồi push trong một lần duyệt | 0–1 |
| `/git push` | Push nhánh hiện tại (lần đầu: `push -u origin <nhánh>`) | 0 |
| `/git pr ["tiêu đề"]` | Push nếu cần, rồi `gh pr create` vào nhánh mặc định. Không ghi tiêu đề thì Gemini viết tiêu đề và mô tả từ các commit | 0–1 |
| `/git merge [nhánh]` | Gộp `<nhánh>` vào nhánh hiện tại (`git merge --no-edit`). Không ghi tên khi đang ở nhánh `hub/…` của `/code plan`: chuyển về nhánh mặc định rồi gộp nhánh đó vào. Từ chối khi còn thay đổi chưa commit; không bao giờ xoá nhánh | 0 |

- Trang duyệt ghi rõ nhánh, danh sách file, message/tiêu đề/mô tả và từng lệnh sẽ chạy. Lệnh lỗi thì dừng, các lệnh sau không chạy.
- Chỉ commit đúng các file ghi trên trang duyệt: file xuất hiện sau đó không được thêm vào; đã đổi nhánh hoặc có file khác được stage thì dừng và báo.
- **Không bao giờ:** force push, reset, rebase, xoá nhánh, commit file bí mật (file bí mật đã lỡ stage thì từ chối và hướng dẫn bỏ stage), hay thêm dòng `Co-Authored-By`/"Generated with" vào message và mô tả PR.
- Dự án nằm trong một repo lớn hơn: `/git` làm việc với cả repo, và trang xin phép ghi rõ điều đó. Hook của repo (lint, test lúc commit) có tối đa 10 phút.
- Message do Gemini viết dùng cùng diff đã lọc như `/review` và đi qua gateway (che key/email…). Mô tả PR chỉ dùng tiêu đề commit và `diff --stat`, không gửi code.
- PR cần [GitHub CLI](https://cli.github.com) đã đăng nhập (`gh auth login`, bạn tự chạy trong terminal) và một nhánh khác nhánh mặc định. Nhánh đã có PR thì agent báo link thay vì tạo cái thứ hai.
- Đăng nhập git/gh dùng cấu hình sẵn có trên máy bạn; hub không đọc hay lưu token. Lệnh không bao giờ chờ nhập mật khẩu trong terminal (`GIT_TERMINAL_PROMPT=0`).

## Run Agent

`/run` chạy lệnh trong thư mục của project đang chọn và cho xem output. **Không gọi Gemini** (0 request). Tin nhắn chỉ gồm một dòng lệnh (`pytest -x`, `npm run build`, `pip install -e .`, `python main.py`, `$ npm test` dán từ README) hoặc "chạy test giúp tôi" cũng tự vào agent này.

| Lệnh | Làm gì |
|---|---|
| `/run` hoặc `/run test` | Test của project: `python -m pytest` (có file test), `npm test` (script thật), `go test ./...`, `cargo test`, `dotnet test` |
| "code này chạy sao", "chạy cái này bằng lệnh gì" | Không chạy gì: trả lời lệnh cần gõ (có `.venv` thì dùng Python của `.venv`), hoặc file trang web cần mở |
| "chạy thử xem", "chạy lại đi" | Chương trình của project: `python main.py`, server Node; trang web thì mở trong trình duyệt ẩn và bấm thử các nút |
| `/run build` | `npm run build` (hoặc `npx tsc --noEmit`), `go build ./...`, `cargo build`, `dotnet build` |
| `/run install` | `pip install -r requirements.txt` (hoặc `-e .`) vào `.venv` của project, `npm/pnpm/yarn install`, `go mod download`, `cargo fetch` |
| `/run <lệnh>` | Đúng lệnh đó; nhiều dòng = nhiều lệnh (tối đa 6). `pytest …` được hiểu là `python -m pytest …`, nhận `-k`, `-m`, `-v`, `-s`, `--maxfail`, `--tb`, thư mục và `file.py::test` |
| `… trong <project>` / `… @ <đường dẫn>` | Chạy ở project khác, vd `/run npm test trong shop` |

- Phân loại giống [lệnh của Code Agent](code-agent.md#chạy-lệnh-cài-thư-viện-chạy-thử): kiểm tra/test/chạy file trong project chạy ngay; cài đặt, `npm start`, `npx` gói chưa cài, `make`/`mvn`/`gradle` và lệnh lạ chờ bạn trả lời `y` (hoặc số thứ tự từng lệnh); shell, xoá file, công cụ hệ thống/mạng, `&& | ; >`, đường dẫn tuyệt đối và git ngoài `init` bị chặn. Cài Python luôn vào `.venv` của project (chưa có thì hỏi tạo trước), không cài vào môi trường của hub.
- Chương trình thường được chạy tới hết thời gian `command_timeout` (cấu hình Code Agent, mặc định 300 giây). Chương trình có cửa sổ (pygame, tkinter…) hoặc server chỉ được khởi động thử vài giây không màn hình, vì hub không hiển thị được cửa sổ: tự mở trong terminal để dùng.
- Không có bàn phím: chương trình hỏi `input()` được báo là "chờ nhập từ bàn phím". Biến môi trường chứa KEY/TOKEN/SECRET/PASSWORD không được truyền cho lệnh.
- Báo cáo hiển thị 40 dòng cuối output của từng lệnh. Một bước cài đặt lỗi thì các lệnh sau không chạy.
- Có Docker: đặt `HUB_SANDBOX=docker` để lệnh chạy trong container (xem [Chạy lệnh trong Docker](code-agent.md#chạy-lệnh-trong-docker-tuỳ-chọn)); không có Docker thì chạy trên máy như cũ.

## Data Agent

`/data <file> [| câu hỏi]` phân tích file CSV, TSV, JSON/JSONL hoặc Excel `.xlsx`. Agent đọc file bằng thư viện chuẩn của Python, không cần pandas hay openpyxl.

| Ví dụ | Request |
|---|---|
| `/data D:\so-lieu\ban-hang.xlsx` | 0: tổng quan từng cột (kiểu, ô trống, min/TB/max, giá trị hay gặp, dòng trùng) và 5 dòng đầu |
| `/data tổng doanh thu theo khu vực` · `top 5 sản phẩm theo số lượng` · `đếm theo tháng` | 0: Python hiểu câu hỏi |
| `/data doanh thu trung bình theo tháng, vẽ biểu đồ` | 0, và lưu biểu đồ `.svg` trong `<data dir>/charts` |
| `/data doanh thu năm 2024 của khu vực Nam theo sản phẩm` | 1: câu có điều kiện lọc, hoặc có từ mà luật của Python không hiểu |

- **Gemini không thấy dữ liệu.** Với câu cần Gemini, nó chỉ nhận tên cột, kiểu, khoảng giá trị và tối đa 3 giá trị mẫu mỗi cột (`HUB_DATA_SAMPLES`). Nó trả về một truy vấn có cấu trúc (lọc, nhóm, tính, sắp xếp), không phải code. Python kiểm tra tên cột và giá trị rồi tự tính trên toàn bộ file. Đặt `HUB_DATA_LLM=false` để không bao giờ gửi gì.
- **Nhớ file trong cuộc trò chuyện.** Sau `/data <file>`, chỉ cần hỏi `/data <câu hỏi>`. Câu như "tổng doanh thu theo tháng" gõ ngay sau đó cũng tự vào Data Agent. Gõ "phân tích ban-hang.xlsx" cũng vào Data Agent mà không cần `/data`.
- **Gọi file bằng tên.** "trong documents có file ban hang, tính tổng doanh thu theo khu vực" tự tìm file trong Documents, Downloads, Desktop. Sau đó "xuất ra excel" lưu kết quả vừa tính thành `.xlsx`.
- **Số và ngày kiểu Việt Nam** được hiểu: `1.200.000`, `1,5`, `12%`, `₫`, `dd/mm/yyyy` và ô ngày của Excel. Số kiểu Anh (`1,200.50`) cũng đọc được: hub xem cả cột để biết dấu phẩy ngăn hàng nghìn hay phần lẻ, không chắc thì ghi rõ trong câu trả lời. Nhiều sheet: thêm `sheet <tên>`.
- Gõ tên sheet không cần dấu nháy, không cần dấu (`sheet quy 2`); sheet không có thì hub liệt kê các sheet, không tự đọc sheet khác. Cột có ngày kiểu Mỹ (`01/13/2024`) thì cả cột được đọc tháng trước ngày sau, và câu trả lời ghi rõ.
- **Telegram:** gửi file `.xlsx` hoặc `.csv`, caption là câu hỏi (bỏ trống để xem tổng quan).
- Tên file giống file bí mật (`.env`, `credentials…`) bị từ chối. File đọc tối đa 500.000 dòng.

## Browser Agent

`/browse <url> [mobile] [bấm "Tên nút"] [| câu hỏi]` mở trang trong Chromium ẩn (Playwright; cài extra `research-browser` rồi `playwright install chromium`). Dùng chính để kiểm tra web app bạn đang chạy ở máy.

| Ví dụ | Request |
|---|---|
| `/browse localhost:5173` · "kiểm tra localhost:3000 có lỗi không" | 0: lỗi và cảnh báo console, exception, request hỏng (4xx/5xx), ảnh hỏng, ảnh thiếu `alt`, trang tràn ngang, thiếu `h1`, đoạn đầu nội dung và ảnh chụp cả trang |
| `/browse localhost:3000 mobile bấm "Giỏ hàng"` | 0: xem ở khổ điện thoại 390px, bấm thử theo chữ trên nút/link |
| `/browse | vì sao trang trắng?` · `/browse example.com | trang này bán gì` | 1: Gemini đọc chữ trên trang và danh sách lỗi; câu hỏi về giao diện ("bố cục", "bị vỡ", "layout") gửi kèm ảnh chụp |

- **Chỉ xem, không làm thay bạn:** không gõ, không điền form, không tải file (muốn agent thao tác thì dùng [`/web`](#web-agent)). Bấm thử chỉ được trên localhost, `127.0.0.1`, `*.localhost`, `*.test`; trang công khai chỉ được xem.
- Trang công khai đi qua cùng bộ chặn địa chỉ nội bộ như Research Agent; mọi request từ trang đó tới địa chỉ nội bộ đều bị chặn.
- Trang được nhớ trong cuộc trò chuyện: sau khi sửa code, chỉ cần `/browse` để mở lại. Ảnh chụp lưu ở `<data dir>/browser` (giữ 30 ảnh gần nhất).
- Server chưa chạy thì agent báo và gợi ý chạy, vd `/run npm run dev`.

## Web Agent

`/web <việc>` làm việc trên trang web thay bạn: bấm nút, chọn mục, điền form. Ví dụ: `/web vào https://… đăng ký học thử cho bé An, số điện thoại …`. Cần `pip install -e ".[research-browser]"` rồi `playwright install chromium`.

- Mỗi request gồm nhiều thao tác (điền cả form một lần); một việc dùng tối đa `HUB_WEB_STEPS` request (mặc định 12).
- **Hỏi trước khi gửi:** gửi form (kể cả bằng link chạy như nút), đăng bài, xoá, đồng ý điều khoản đều hiện rõ những gì sắp gửi và chờ bạn duyệt. Ô nào model tự điền mà bạn không nói tới thì được đánh dấu.
- **Không bao giờ làm:** nhập mật khẩu, mã OTP, số thẻ; thanh toán, đặt hàng; vượt CAPTCHA. Gặp những thứ này, agent dừng và để bạn làm trong cửa sổ trình duyệt rồi đi tiếp.
- Các quy tắc trên là code ([policy.py](../src/hub/agents/web/policy.py)), chữ trên trang web không thay đổi được.
- `/web lưu <tên>` giữ lại việc vừa xong; `/web chạy <tên>` làm lại mà **không tốn request** khi trang chưa đổi, vẫn hỏi trước khi gửi. Đổi thông tin: `/web chạy <tên> | tên bé là Bình`.
- Trình duyệt dùng hồ sơ riêng ở `<data dir>/web-profile`, không đụng tới Chrome của bạn. Xoá bằng `/web xoá đăng nhập`.

## Việc khác trên máy (`/task`)

Việc với file và máy tính mà chưa có lệnh riêng thì hub viết một script, cho bạn xem, bạn đồng ý mới chạy:

```
/task sắp xếp thư mục Downloads theo loại file
/task đổi tên ảnh trong Pictures thành du-lich-01, du-lich-02
/task tìm ảnh bị trùng trong Pictures rồi bỏ bớt
/task làm file Excel theo dõi chi tiêu, để ngoài desktop
/task lại                      chạy lại việc vừa rồi (0 request)
```

Nói tự nhiên cũng được: "sắp xếp lại thư mục downloads", "đổi file word điểm lớp sang pdf".

- **Trước khi chạy** bạn thấy: các bước bằng lời, script sẽ làm gì với máy (do code đọc script mà ra, không phải lời của model), và script đầy đủ. Trả lời `y`, `n`, `xem` (phần còn lại) hoặc gõ điều cần sửa.
- **Script lỗi** thì hub sửa rồi hỏi lại, tối đa 3 lần. Mỗi lần viết là 1 request.
- **Bị chặn từ đầu:** xoá hẳn (chỉ được bỏ vào thùng rác), dùng mạng, cài phần mềm, quyền quản trị, cài đặt bảo mật, đọc mật khẩu và khoá, chạy mã bị giấu, bám vào Word/Excel bạn đang mở. Đây là lưới chặn nhầm lẫn, không phải hộp cát: script chạy bằng quyền của bạn, nên vẫn cần đọc trước khi đồng ý.
- **Model thấy** yêu cầu của bạn, tên các file trong thư mục bạn nhắc tới, cấu trúc của file bạn nêu tên (tên cột, dạng dòng với chữ và số đã che), và khi script lỗi thì cả những gì nó in ra.
- Mỗi script chạy tối đa `HUB_TASK_SECONDS` giây (600). Tắt cùng `/pc` bằng `HUB_PC=0`.

## Agent quản lý và agent phụ (`/manager`)

Dành cho một việc gồm nhiều bước **khác loại**. Agent quản lý chọn công cụ hoặc agent, xem kết quả thật rồi mới quyết định bước sau.
Việc một agent làm trọn được thì vẫn chạy như cũ, không qua đây.

```text
tra lãi suất gửi tiết kiệm 3 ngân hàng, lưu ra file word rồi nhắc tôi 5h chiều xem lại
nhờ 2 agent cùng tra dân số Đà Nẵng rồi so, trái nhau thì phân xử
nhờ 2 agent đọc bao-cao-a.txt và bao-cao-b.txt ngoài desktop rồi so: doanh thu tháng 12 là bao nhiêu
```

- **Tối đa 12 lượt gọi AI cho cả việc**, tính cả agent phụ. Hết lượt thì trả lời với phần đã có và nói rõ phần nào chưa xong.
- **Bước cần bạn đồng ý vẫn hỏi như thường** (sửa code, chạy lệnh, gửi form, nhắn tin, script). Nếu quản lý tự viết ra yêu cầu cho Run, Web hay PC Agent
  mà bạn chưa nói câu đó thì hỏi thêm một lần trước khi giao.
- Dưới câu trả lời có danh sách ✅ / ❌ do **code** ghi theo kết quả thật, không phải do AI tự kể.
- Chỉ mở link bạn đưa hoặc link có trong kết quả tìm được. Chữ trong trang web và file là dữ liệu, không phải mệnh lệnh.
- **Agent phụ:** 2–4 agent làm song song, mỗi agent đọc website (hoặc file) riêng và không thấy bài của nhau. Sau đó một lượt trọng tài chỉ ra chỗ trái nhau,
  tin bên nào và vì sao. Không đủ căn cứ thì nói là chưa kết luận được. Hai agent một câu tốn 3 lượt gọi AI.
