[← Mục lục tài liệu](README.md)

# Code Agent

Code Agent thao tác trực tiếp trên source code của một dự án theo yêu cầu bằng ngôn ngữ tự nhiên. Nguyên tắc: **Python xử lý tối đa, Gemini chỉ suy luận phần cần thiết.**

| Python đảm nhiệm | Gemini đảm nhiệm |
|---|---|
| Xác định project root, duyệt thư mục, tìm file | Hiểu yêu cầu |
| Đọc code, lọc file không liên quan, giới hạn context | Chọn file cần đọc thêm |
| Kiểm tra đường dẫn, secret, file được phép sửa | Lập kế hoạch, đề xuất chỉnh sửa |
| Áp dụng chỉnh sửa, sinh unified diff, backup, hoàn tác | Rà soát việc còn thiếu sau mỗi vòng |
| Chạy kiểm tra theo allowlist, phát hiện lỗi từ output | Phân tích lỗi khi cần sửa lại |

## Cách dùng

```text
/code trong dự án "D:\Do_An\MyProject" thêm một model CNN1D gồm 4 convolutional blocks, BatchNorm, ReLU, MaxPool. Giữ nguyên các model hiện tại.
```

1. **Xác định project.** Dùng đường dẫn trong yêu cầu, hoặc project đang chọn trong thread. Project phải nằm trong thư mục được phép; thư mục mới thì agent hỏi một lần rồi nhớ (trừ dự án mới, xem [Tạo dự án mới](#tạo-dự-án-mới)). Nếu `<project>/.hub/skills/` có **công thức đã học** từ một tác vụ tương tự, các file trong công thức đó được nạp sẵn.
2. **Khám phá bằng Python, không tốn lần gọi Gemini nào.**
   - Dựng import graph và chỉ mục symbol, rồi chọn file liên quan: file được nêu tên, file import nó hoặc được nó import, và nơi đăng ký/factory dùng symbol đó. Mỗi file kèm lý do được chọn.
   - File dài được **cắt theo AST**: giữ import, thân đầy đủ của hàm/class liên quan, và chỉ chữ ký của phần còn lại. Đoạn giữa file không còn bị mất.
   - Agent cũng đọc `CONTRIBUTING.md`/`AGENTS.md`/`CLAUDE.md` nếu có.
3. **Đề xuất, có vòng gọi tool.** Nếu context Python dựng sẵn là đủ, model trả chỉnh sửa ngay (1 lần gọi). Nếu thiếu, model tự gọi công cụ **chỉ đọc**, gom tối đa 6 lệnh vào một lượt:
   - `read` (cả file hoặc đoạn `start`–`end`), `grep` (regex trong project), `glob` (vd `src/**/*.py`), `ls`, `outline` (class/hàm kèm số dòng), `run_tests` (pytest của project, để tái hiện lỗi trước khi sửa; tối đa 2 lần).
   - Python chạy các lệnh với cùng luật bảo mật như mọi chỗ khác (không đọc `.env`/secret/`.hubignore`, không ra ngoài project) rồi gửi kết quả lại. Mỗi lượt công cụ tốn 1 request; tối đa `explore_rounds` lượt, gọi trùng lệnh thì vòng lặp dừng.
   - Model cũng có thể nêu sẵn việc cho vòng sau (`remaining`) hoặc một câu hỏi (`question`). Python kiểm tra đề xuất rồi hiển thị kế hoạch, những gì agent đã tự xem (`Đã tự xem (N): …`), danh sách file, các lệnh sẽ chạy và diff.
4. **Bạn trả lời:** `y` = áp dụng · `n` = huỷ · `diff [số file]` = xem diff đầy đủ (file dài chia thành nhiều phần: `diff tiếp`, hoặc `diff 1.3` = file 1 phần 3). Mọi nội dung khác đều được coi là huỷ.
5. **Áp dụng và kiểm tra.** Agent áp dụng patch (có backup) rồi chạy kiểm tra. Sau đó Python tự rà soát: nếu có class/hàm mới chưa được đăng ký ở đâu, agent mới gọi thêm **một** lần review. Nếu còn `remaining`, agent sang vòng sau mà không cần review (vẫn xin duyệt). Nếu cần bạn quyết định, agent hỏi đúng một câu (trả lời bằng chữ, hoặc gõ `dừng` để kết thúc).
6. **Báo cáo:**
   - Nội dung: file đã tạo/sửa, các vòng đã làm, kết quả kiểm tra, những gì Python nhận thấy, `git diff --stat`, đường dẫn backup, và `Gemini: N/M lần gọi`.
   - Khi tác vụ thành công, Python ghi **công thức** (loại việc, file đã chạm, nơi đăng ký, lệnh kiểm tra) vào `<project>/.hub/skills/code-<slug>/SKILL.md`, không tốn lần gọi nào. Bạn có thể sửa tay file này.

## Việc lớn: lập kế hoạch (`/code plan`)

Cho tính năng cần nhiều bước (vd `/code plan thêm đăng nhập và phân quyền`):

1. Python đọc code liên quan (0 request), rồi **một** request lập kế hoạch tối đa 8 bước. Mỗi bước gồm việc cần làm, file dự kiến và lệnh kiểm tra.
2. Bạn xem kế hoạch cùng ước tính số request. Trả lời `y` = làm · `n` = huỷ · hoặc gõ điều muốn đổi (vd `bỏ bước 3, thêm test cho đăng nhập`): thêm 1 request để sửa kế hoạch, tối đa 3 lần.
3. **Trong dự án có git:** agent tạo nhánh mới `hub/<việc>` từ nhánh hiện tại. Các bước **tự áp dụng** mà không hỏi lại, mỗi bước xong là một commit riêng gồm đúng các file bước đó sửa. Message commit là tên bước, không có dòng tác giả AI. Thay đổi chưa commit có sẵn đi theo sang nhánh mới nhưng không bị commit. Lệnh cài đặt hoặc lệnh lạ vẫn hỏi.
   **Không có git** (hoặc `plan_branch=false`): mỗi bước hiện diff và hỏi duyệt như `/code` thường.
4. Mỗi bước là một lượt `/code` bình thường, có ngân sách request riêng (`max_llm_calls`), kiểm tra, tự sửa lỗi và `/undo`. Bước đã được bước trước làm xong thì không sửa gì và không tốn thêm request.
5. Bước lỗi sau khi đã tự sửa hết lượt thì kế hoạch dừng lại. Kế hoạch và tiến độ được lưu trong data dir của hub (không ghi vào dự án), nên hết quota, tắt máy hay bấm dừng đều làm tiếp được.

| Lệnh | Làm gì |
|---|---|
| `/code tiếp` (hoặc `tiếp`) | Làm tiếp từ bước chưa xong đầu tiên (tự chuyển lại nhánh `hub/…` nếu bạn đã đổi nhánh) |
| `/code plan` | Xem tiến độ: ✅ xong · ❌ lỗi · ⬜ chưa làm · ⏭ bỏ qua, kèm commit của từng bước |
| `/code plan bỏ qua` | Bỏ qua bước chưa xong đầu tiên |
| `/code plan huỷ` | Bỏ kế hoạch (code và commit đã làm vẫn giữ) |

Xong cả kế hoạch: `/git merge` để gộp về nhánh cũ, hoặc `/git pr` để mở pull request.

## Tạo dự án mới

```text
code cho tôi dự án trò chơi con rắn đơn giản tạo thư mục ở desktop đi
/code tạo dự án mới tên todo-api tại D:\Projects
```

- Python nhận ra yêu cầu tạo dự án mới (không tốn request): có động từ tạo/code/viết/làm đi với dự án/app/game/trò chơi/website…, và câu không nhắc dự án có sẵn, file hay "dự án này".
- Nơi tạo: "ở desktop" là thư mục Desktop thật của Windows (kể cả khi nằm trong OneDrive), hoặc đường dẫn bạn ghi trong câu. Không nói nơi tạo thì agent hỏi (Desktop, workspace, hoặc gõ đường dẫn).
- Tên thư mục lấy từ "tên …" hoặc từ mô tả, bỏ dấu ("trò chơi con rắn" thành `tro-choi-con-ran`). Đã có thư mục cùng tên và có file thì thêm `-2`, `-3`… Không bao giờ ghi đè.
- Thư mục **chỉ được tạo khi bạn duyệt**; trang duyệt ghi rõ `📁 Tạo dự án MỚI tại: …`. Không tạo trong thư mục hệ thống (Windows, Program Files, AppData\Roaming…) hay trong repo agent-hub.
- Sau khi tạo, thư mục được thêm vào workspace (`<HUB_DATA_DIR>/workspaces.json`) và thành dự án đang chọn, nên câu tiếp theo như "thêm điểm số vào game" sửa đúng dự án đó. `/undo` xoá file đã tạo, rồi xoá cả thư mục nếu nó trống.

## Chạy lệnh (cài thư viện, chạy thử)

Model ghi các lệnh cần chạy sau khi sửa vào `commands`; Python phân loại từng lệnh, không qua shell:

| Loại | Lệnh | Cách chạy |
|---|---|---|
| Tự chạy: chạy thử | `python main.py`, `python -m <module của dự án>`, `node app.js`, `go run .`, `cargo run`, `dotnet run` | Chạy thử vài giây (Go 40s, Rust 120s, .NET 60s vì lần đầu phải biên dịch), không có cửa sổ, không có bàn phím (`SDL_VIDEODRIVER=dummy`). Chương trình vẫn chạy khi hết giờ mà không lỗi (game, server) được tính là chạy được. |
| Tự chạy: kiểm tra | `python -m pytest …`, `npx tsc --noEmit`, `npx eslint …`, `npx vitest run`/`jest` (chỉ khi đã có trong `node_modules`), `npm test`, `npm run build/lint/test/typecheck` (script có trong `package.json`, không phải `--watch`), `node --check`, `go build/vet/test`, `cargo check/build/test/clippy`, `dotnet build/test` | Như kiểm tra sau khi sửa; lỗi được đưa lại cho agent. |
| Hỏi trước | Cài đặt: `python -m venv .venv`, `pip install …` (luôn vào `.venv` của dự án, không bao giờ vào Python của hub), `npm/pnpm/yarn/bun install`, `go get`/`go mod tidy`, `cargo add`, `dotnet restore`. Script khác (`npm start`, `npm run dev`), `npx` một package chưa cài (sẽ tải về), `mvn`, `gradle`, `make`, `docker`, `git init`, và **mọi chương trình lạ khác**. Lệnh kiểm tra mà có sửa file hoặc gọi chương trình khác cũng phải hỏi: `eslint --fix`, `prettier --write`, `jest -u`, `tsc` không có `--noEmit`, script npm có chứa những thứ đó, `go run …@latest`, `go vet -vettool`, `cargo --config` ([effects.py](../src/hub/agents/code/effects.py)) | Hiện câu hỏi `⚙️ Agent muốn chạy lệnh`, mỗi lệnh một số kèm lý do. Trả lời `y` = cho phép tất cả, `n` = bỏ qua, hoặc số (vd `1 3`) = chỉ cho phép các lệnh đó. Nút **Cho phép / Bỏ qua** trên Telegram/VS Code. |
| Chặn | `&&`, `\|`, `;`, `>`, đường dẫn tuyệt đối (cả sau `=`), URL, `..`, code inline (`python -c`, `node -e`), shell (`cmd`, `powershell`, `bash`), xoá file (`rm`, `del`), công cụ hệ thống/mạng (`curl`, `ssh`, `reg`, `taskkill`…), git ngoài `init` | Báo lý do trong báo cáo. Git dùng `/git`. |

- Có `pip install` mà dự án chưa có `.venv` thì Python tự thêm `python -m venv .venv` phía trước.
- Chạy thử lỗi (traceback) thì output được gửi lại để agent tự sửa, như khi kiểm tra thất bại. Thiếu thư viện vì bạn bỏ qua lệnh cài thì báo "bỏ qua", không tính là lỗi code.
- Trong vòng gọi công cụ, model cũng có thể dùng `run` để chạy thử chương trình hoặc lệnh kiểm tra (loại tự chạy) và xem lỗi trước khi sửa.
- Báo cáo liệt kê từng lệnh (✓/✗/–, thời gian) và cách chạy: `cd <thư mục>` rồi lệnh chạy.

## Chạy lệnh trong Docker (tuỳ chọn)

Chưa cài Docker: xem [Cài Docker cho sandbox](cai-dat.md#cài-docker-cho-sandbox-nên-có).

Mặc định lệnh chạy thẳng trên máy như ở [mục trước](#chạy-lệnh-cài-thư-viện-chạy-thử). Máy có Docker thì có thể cho lệnh của **Code Agent và Run Agent** chạy
trong container dùng xong bỏ:

```dotenv
HUB_SANDBOX=docker   # off (mặc định) | docker | auto (Docker khi có, không thì chạy trên máy, không báo) | host
```

**Code AI viết mà bạn chưa duyệt** (bản nháp chạy thử, script tái hiện lỗi, bản tự sửa không hỏi lại, các bước của
`/code plan`) đi qua một cửa riêng, [gate.py](../src/hub/agents/code/gate.py):

- Chỉ chạy trong container, trên **một bản sao tạm** của dự án: không có mạng, không thấy file nào khác của máy. Container không
  bao giờ được ghi vào `.git` (một hook ở đó sẽ chạy trên máy ở lần commit sau).
- Không có container (`off`, chưa cài Docker, Docker mở không lên) thì code đó **không được chạy**. Trang duyệt ghi
  `⚠ Code này CHƯA được chạy thử`; bạn trả lời `y` thì nó mới được áp dụng và chạy trên máy. Bản tự sửa và bước của kế
  hoạch mà chưa chạy thử được thì cũng hỏi bạn. Kiểm tra chỉ đọc code (`compileall`, `ruff`, `node --check`) vẫn chạy.
- Thư viện: lần đầu, hub cài vào volume của dự án đúng những thư viện mà dự án dùng **và** máy bạn đang có (cùng phiên bản), hoặc
  `npm ci` theo `package-lock.json`. Lần sau chỉ mất 1–2 giây. Go, Rust, C#… chưa chạy thử được trong sandbox nên hỏi bạn trước.
- `HUB_SANDBOX=host`: bỏ cửa này, code chưa duyệt chạy thẳng trên máy như bản cũ. Không nên dùng.

**Các lệnh còn lại** (bạn đã duyệt, hoặc tự gõ bằng `/run`):

- **Docker Desktop đang đóng:** với `docker`, hub tự mở nó rồi chờ (tối đa 2 phút) trước khi chạy lệnh đầu tiên; hub không
  tự đóng Docker. Tắt: `HUB_SANDBOX_START=0`. Chế độ `auto` không tự mở.
- **Không có Docker** (chưa cài, hoặc mở không lên) thì lệnh vẫn chạy trên máy như cũ. Với `docker`, output
  ghi rõ `(máy chưa cài Docker: chạy trực tiếp trên máy)`. `/doctor` cho biết trạng thái.
- Lệnh Python (`python`, `pytest`, `pip install`, `python -m venv`) chạy trong `python:3.12-slim`; Node (`node`, `npm`,
  `npx`, công cụ trong `node_modules/.bin`) trong `node:20-slim`; `go`, `cargo`, `dotnet`, `java`, `mvn`, `gradle` có image
  riêng. git, script của dự án (`./gradlew`) và chương trình khác vẫn chạy trên máy. Lệnh chạy trong Docker có dấu 🐳.
- Dự án được mount vào `/work` (test/build ghi file như bình thường). `.venv` và `node_modules` trong container là
  **volume Docker riêng cho từng dự án**, không đụng tới `.venv`/`node_modules` trên máy (venv Windows không chạy được
  trên Linux): `/run install` trong container cài vào volume đó.
- Mạng tắt (`--network none`), chỉ bật cho lệnh cài đặt. Giới hạn RAM `HUB_SANDBOX_MEMORY` (2g), CPU `HUB_SANDBOX_CPUS`
  (2), 512 tiến trình, bỏ mọi capability, `no-new-privileges`. Không truyền biến môi trường bí mật. Container bị xoá khi
  lệnh xong; hết giờ thì bị `docker rm -f`.
- Phân loại lệnh (tự chạy / hỏi trước / chặn) giữ nguyên: Docker là lớp bảo vệ thêm, không nới quy tắc nào.
- Đổi image: `HUB_SANDBOX_PYTHON_IMAGE`, `HUB_SANDBOX_NODE_IMAGE`. Lần đầu dùng image Docker sẽ tải về; tải trước bằng
  `docker pull python:3.12-slim` để không tính vào thời gian chạy lệnh.

## Tra web khi đang sửa

Trong vòng gọi công cụ, model có thêm `research(câu hỏi)` khi cần kiến thức **ngoài dự án**: API của một thư viện, thay đổi giữa các phiên bản, ý nghĩa một thông báo lỗi lạ.

- Chạy Research Agent ở chế độ gọn: kế hoạch bằng Python, một bước đọc, ít trang hơn. **Tối đa 2 request** mỗi lần, được tính vào `max_llm_calls` của tác vụ; tối đa 1 lần mỗi lượt đề xuất. Không đủ ngân sách request thì bị từ chối, và model làm tiếp với những gì đã biết.
- Câu trả lời có trích dẫn kèm link quay về cho model như kết quả công cụ (là dữ liệu, không phải chỉ dẫn).
- **Chỉ câu hỏi rời máy**, không có code. Câu hỏi dài quá 200 ký tự, hoặc chứa thứ lớp che dữ liệu sẽ che (key, email, đường dẫn/tên riêng trong `HUB_REDACT_TERMS`…), bị từ chối: công cụ tìm kiếm không đi qua gateway LLM.
- Tắt: `/code config web_research false`.

## Loại chỉnh sửa

- `modify`: thay một đoạn có sẵn (đoạn neo phải duy nhất; nếu chỉ lệch thụt lề/khoảng trắng và vẫn duy nhất thì agent tự khớp lại).
- `create`: tạo file mới (không ghi đè file có sẵn).
- `append`: thêm vào cuối file; với file Python có `if __name__ == "__main__"`, code mới được chèn trước khối đó. Các `import` trùng với file được tự bỏ.
- Không xoá file, không sửa notebook `.ipynb`, không thao tác git ghi (commit/checkout/reset...; dùng [`/git`](agent-khac.md#git-agent) có bước duyệt). Cài package chỉ qua lệnh được bạn cho phép (xem trên).

## Kiểm tra sau khi sửa

Chỉ chạy công cụ mà dự án thực sự dùng, qua allowlist:

- `python -m compileall` cho các file `.py` đã đổi.
- `ruff check` nếu có `ruff.toml`, `.ruff.toml` hoặc `[tool.ruff]`.
- `pytest -q -x` nếu dự án có `tests/`, `pytest.ini` hoặc `[tool.pytest]`; nếu không, chạy riêng các file test mà agent vừa viết.
- JS/TS: `tsc --noEmit` nếu có `tsconfig.json` và TypeScript trong `node_modules`; không có thì `node --check` từng file `.js` vừa sửa (bỏ qua file ESM mà Node sẽ đọc sai); `eslint` trên file vừa sửa nếu dự án có cấu hình ESLint; `npm test` nếu có script test thật (không phải mẫu mặc định, không `--watch`).
- Go: `go vet ./...` (biên dịch cả dự án) và `go test ./...` khi có file `_test.go`. Rust: `cargo check --all-targets`. C#: `dotnet build`.
- Công cụ chưa cài thì không chạy; không bao giờ tải gói về (không `npx` tải từ mạng). Môi trường kiểm tra có `CI=1` để test runner không vào chế độ watch.
- **Trang web** ([page_check.py](../src/hub/agents/code/page_check.py), 0 request): patch đổi file `.html`/`.js`/`.css` thì trang được mở
  trong Chromium ẩn (cần extra `research-browser`), từng nút được bấm thử (tối đa 12). Lỗi script kèm `file:dòng`, file bị thiếu, nút không gắn xử lý hay bị
  che là lỗi: agent tự sửa trước khi hỏi bạn. Nút bấm không thấy đổi gì thì chỉ ghi chú; lỗi có từ trước patch cũng vậy. Báo cáo kèm
  ảnh chụp trang. Không có trình duyệt thì chỉ kiểm tra cú pháp script bằng `node --check`. Bỏ qua template (Jinja, PHP) và app cần build (Vite, Next…).
- Kiểm tra cả dự án (tsc, go, cargo, dotnet) có thể báo **lỗi có từ trước**. Lỗi chỉ nằm ở file mà patch không sửa và không dùng tới thì không mở vòng sửa lỗi (đỡ tốn request), mà ghi chú `lỗi có sẵn ở file khác` trong báo cáo.

Lệnh được chạy bằng Python của dự án: `python_path` nếu đã đặt, nếu không thì `.venv`/`venv` trong dự án, nếu không có thì Python đang chạy hub. Nếu môi trường đó thiếu thư viện (ví dụ `torch`), agent báo "bỏ qua" kèm hướng dẫn, không coi đó là lỗi patch. Riêng import do chính patch thêm vào mà không có thật (gõ sai tên file, thư viện không cài và không khai báo ở đâu) là lỗi: agent sửa trước khi hỏi bạn. Biến môi trường chứa `KEY`, `TOKEN`, `SECRET`, `PASSWORD` bị loại khỏi tiến trình kiểm tra.

Nếu kiểm tra thất bại, agent tự sửa (tối đa `max_repair_attempts` lần, không lặp vô hạn). Với `auto_repair` (mặc định bật), bạn chỉ duyệt patch đầu tiên:

1. **Sửa bằng Python trước (0 request).** `ruff check` hoặc `eslint` báo lỗi thì agent chạy `ruff check --fix` / `eslint --fix` trên chính các file vừa sửa rồi kiểm tra lại. Hết lỗi thì không gọi Gemini.
2. **Tự áp dụng bản sửa trong phạm vi đã duyệt.** Bản sửa của Gemini được áp dụng không hỏi lại khi nó chỉ sửa các file bạn đã duyệt trong vòng này, không tạo file mới, không viết lại cả một file có sẵn, thay đổi không quá 200 dòng và không cần lệnh phải hỏi quyền. Thiếu một điều kiện thì bạn vẫn thấy diff như cũ, kèm lý do ở dòng đầu.
3. **Dừng khi không tiến triển.** Lần sửa vẫn ra đúng lỗi như lần trước (so sánh đã bỏ số dòng, thời gian chạy) thì agent dừng ngay, báo lỗi để bạn gợi ý hướng khác, không tiêu nốt số request còn lại.

Báo cáo cuối liệt kê từng lần tự sửa (`ruff --fix`, `Gemini (lần sửa 1)`…) kèm diff. Patch bạn duyệt và các lần tự sửa sau nó là một đợt: `/undo yes <id>` của bất kỳ lần nào trong đợt cũng hoàn tác cả đợt. Tắt bằng `/code config auto_repair false` (mỗi bản sửa lại hỏi duyệt như trước).

- Lần sửa lỗi chỉ gửi **context gọn**: đoạn trích lỗi, các file vừa sửa (cắt theo AST quanh dòng lỗi) và patch trước. Không gửi lại bản đồ repo.
- Từ lần sửa thứ 2, chế độ `hybrid` mới chuyển sang `code_strong`.

## Bảo mật

- Không đọc hoặc ghi `.env`, credentials, khoá riêng, các file bí mật, và file khớp `HUB_PRIVATE_GLOBS`/`.hubignore`. Nội dung các file này không bao giờ được gửi cho Gemini (`.env.example` được phép).
- Secret viết cứng trong code được che thành placeholder trước khi gửi. Patch còn chứa placeholder bị từ chối.
- Không sửa `.git`, `.venv`, `node_modules`... và không đi ra ngoài project root (chặn `..`, đường dẫn tuyệt đối, symlink, tên thiết bị Windows).
- Không tự sửa các file bảo vệ của chính Code Agent (`src/hub/agents/code/*`), lớp bảo mật (`src/hub/privacy.py`) và gateway (`src/hub/model_router.py`).
- Chỉ chạy lệnh trong allowlist; lệnh cài đặt phải được bạn cho phép từng lần; Gemini không thực thi shell tuỳ ý.
- Patch được kiểm tra hash trước khi áp dụng: file đổi giữa lúc đề xuất và áp dụng thì bị từ chối. Ghi file theo kiểu tất cả hoặc không gì (hoàn tác nếu lỗi), bản gốc được backup tại `<HUB_DATA_DIR>/code-agent/backups/<thời gian>/` cùng một manifest (file nào được sửa/tạo, hash sau khi ghi).
- `/undo` hoàn tác một lần áp dụng (cùng các lần tự sửa lỗi đi kèm): khôi phục file đã sửa, xoá file đã tạo. Nếu bạn đã sửa tay file đó sau lần áp dụng, lệnh từ chối và liệt kê xung đột (`/undo force <id>` để vẫn hoàn tác). Trạng thái trước khi hoàn tác được lưu lại trong `.hub-before-undo/` của backup đó. Xem [Tiện ích](du-an.md#tiện-ích).
- Chế độ `auto` không bỏ qua bất kỳ giới hạn bảo mật nào ở trên.

## Cấu hình

Lưu tại `<HUB_DATA_DIR>/code-agent.json` (mặc định `~/.agent-hub/code-agent.json`). Xem và đổi ngay trong chat:

```text
/code config                         # xem cấu hình hiện tại
/code config max_context_chars 60000
/code config python_path C:\Users\you\miniconda3\envs\my-project\python.exe
/code config reset
```

| Khoá | Mặc định | Ý nghĩa |
|---|---|---|
| `approval_mode` | `approve` | `approve`: xin duyệt trước khi sửa; `auto`: tự áp dụng trong phạm vi cho phép (chỉ bật bằng cách sửa tay file JSON) |
| `model_strategy` | `hybrid` | `cheap`: luôn dùng model `code`; `hybrid`: model `code_strong` khi sửa lỗi lần 2, refactor/debug, nâng cấp lớn (`cải thiện`, `nâng cấp`, `3D`…), dự án mới hoặc chạm từ 3 file; `strong`: luôn `code_strong` |
| `max_rounds` | `3` (1–8) | Số vòng làm việc (sau mỗi patch, agent rà soát và có thể làm tiếp/hỏi bạn); `1` = chỉ một patch |
| `explore_rounds` | `4` (0–10) | Số lượt gọi công cụ (read/grep/glob/ls/outline/run_tests/run/research) trước khi phải đề xuất; mỗi lượt 1 request; `0` = tắt |
| `max_llm_calls` | `8` (1–30) | Giới hạn cứng số request Gemini cho một tác vụ `/code` |
| `max_repair_attempts` | `2` (0–3) | Số lần sửa lại khi patch bị từ chối hoặc kiểm tra thất bại |
| `max_tool_calls` | `60` | Giới hạn thao tác (đọc, tìm, gọi model, chạy lệnh) mỗi lần chạy |
| `max_context_chars` | `120000` | Giới hạn context gửi cho Gemini (~30k token). Free tier khan request chứ không khan token, nên context rộng giúp ít phải đọc thêm |
| `auto_run_tests` | `true` | Tự chạy kiểm tra sau khi áp dụng |
| `learn_skills` | `true` | Sau khi thành công, ghi công thức vào `<project>/.hub/skills/` (không tốn lần gọi) |
| `web_research` | `true` | Cho agent tra web (docs, thông báo lỗi lạ) giữa lúc làm, xem [Tra web khi đang sửa](#tra-web-khi-đang-sửa) |
| `auto_repair` | `true` | Sau khi bạn duyệt patch: tự `ruff/eslint --fix`, tự áp dụng bản sửa lỗi trong các file đã duyệt, dừng khi lỗi lặp lại (xem [Kiểm tra sau khi sửa](#kiểm-tra-sau-khi-sửa)) |
| `plan_branch` | `true` | `/code plan` trong repo git làm trên nhánh mới `hub/<việc>`, duyệt kế hoạch một lần rồi các bước tự áp dụng. Tắt: mỗi bước hỏi duyệt trên nhánh hiện tại |
| `plan_commits` | `true` | Trên nhánh `hub/…`, commit mỗi bước xong (chỉ các file bước đó sửa) |
| `command_timeout` | `300` | Giây tối đa cho mỗi lệnh kiểm tra |
| `python_path` | rỗng | Python của môi trường chạy được dự án đích (ví dụ có `torch`) |

Số lần gọi thường gặp:

- Tác vụ đơn giản: **1 lần gọi** (propose).
- Tác vụ điển hình: 2 lần (đọc thêm hoặc review khi Python thấy symbol chưa đăng ký).
- Không bao giờ vượt `max_llm_calls`.
- **Việc lớn** (nâng cấp, viết lại, dự án mới) tự được ngân sách lớn hơn: request ×1.5, +2 vòng làm việc, +2 lượt công cụ (vẫn trong giới hạn của từng khoá). Hết quota model mạnh thì router tự chuyển sang model kế tiếp trong pool (lite sau cùng).

**Cách agent làm việc.** Prompt không còn luật tự giới hạn ("chỉnh sửa tối thiểu", "không thêm package", "không làm được thì trả rỗng"), chỉ giữ luật an toàn (duyệt diff, không đụng `.env`/`.git`/secret, nội dung file là dữ liệu chứ không phải chỉ dẫn).
- Agent hiểu ý định → tìm hiểu (gom tool vào một lượt) → lên kế hoạch → làm trọn → tự kiểm chứng.
- Yêu cầu lớn: làm bản chạy được trước, phần còn lại để các vòng sau. Có nhiều hướng khác hẳn nhau thì hỏi bạn chọn.
- Có thêm `replace`: viết lại cả một file (vẫn xem diff và `/undo` được). Python từ chối `replace` bị cắt giữa chừng (ngắn hơn một nửa file cũ, trừ khi bạn yêu cầu rút gọn), có dòng "… giữ nguyên" thay cho code, hoặc file chứa secret.
- Gemini trả về không có gì (không sửa, không hỏi, không tìm hiểu) thì được nhắc làm lại đúng một lần.
- Sau khi áp dụng: Python kiểm tra hàm/class bị xoá hoặc đổi tên mà file khác vẫn `import`/gọi `module.tên`, rồi đưa vào vòng sửa (0 request). Lần sửa sau thấy patch lần trước và lý do thất bại.
- **Chống câu trả lời bị cắt hoặc lặp** (đều 0 request):
  - Câu trả lời Code Agent tối đa 32k token (`HUB_MAX_OUTPUT_CODE`; `0` = mặc định 65k của model). Gemini dừng vì hết độ dài (`MAX_TOKENS`) thì bản vá **không bao giờ được áp dụng**: agent gọi lại một lần và yêu cầu `modify` ngắn gọn.
  - Bị từ chối:
    - nội dung lặp lại (một dòng lặp 25 lần liên tiếp, hoặc văn bản lặp đi lặp lại);
    - model lite `replace` file dài hơn 200 dòng;
    - `replace` một trang/script làm mất hơn nửa số id và hàm đang có khi bạn chỉ bảo thêm (code chuyển sang file khác thì không tính là mất);
    - bản vá làm mất hàm/class hoặc khối `if __name__ == "__main__"` mà yêu cầu hay plan không ghi là xoá.
- **Chạy thử thật:**
  - Sửa file chính của game/GUI/server chạy được không cần màn hình (pygame với `SDL_VIDEODRIVER=dummy`, Qt offscreen, Flask/FastAPI/`http.server`…) thì agent tự chạy thử vài giây, rồi dừng cả cây tiến trình.
  - Chương trình loại này **thoát ngay** thì tính là lỗi, không phải ✓. Script thường thoát là bình thường và không tự chạy, vì có thể ghi file hoặc chờ nhập.
  - Bạn báo "không chạy / mở không lên / tự tắt" thì agent chạy thử trước khi sửa, đưa kết quả thật vào context và đọc hết file chính.
- **Tìm lỗi trước khi sửa** ([diagnose.py](../src/hub/agents/code/diagnose.py)): câu như "kiểm tra xem game bị lỗi gì", "tại sao
  bị crash", "sửa lỗi…" (không kèm traceback) đi thẳng tới Code Agent, không qua `/run`. Trước khi gọi model, agent tự kiểm tra
  trên máy, 0 request:
  - biên dịch mọi file Python (lỗi cú pháp);
  - tên chưa định nghĩa, import hỏng (ruff, hoặc pyflakes, nếu đã cài; import không dùng không tính là lỗi);
  - test của dự án (pytest; `npm test`, `go vet`, `cargo check` khi có);
  - chạy thử chương trình chính có giới hạn thời gian (game/GUI chạy với màn hình ảo).

  Model nhận đúng các lỗi thật này (kèm dòng lỗi) rồi mới đề xuất sửa. Sau khi sửa, đúng các kiểm tra đã báo lỗi được chạy lại;
  còn lỗi thì vào vòng tự sửa như bình thường.
  - Không thấy lỗi và bạn không mô tả hiện tượng: agent báo đã kiểm tra những gì và hỏi hiện tượng cụ thể, **không gọi model**,
    không bịa patch. Có mô tả hiện tượng (vd "rắn đi xuyên tường"): model tìm lỗi logic; không chắc thì hỏi lại chứ không bị ép sửa.
  - `/code kiểm tra lỗi, chỉ báo thôi`: chỉ liệt kê lỗi, không sửa (0 request khi kiểm tra đã thấy lỗi; không thấy thì đọc code một lần để tìm lỗi logic, 1 request, mỗi lỗi kèm `file:dòng`). `/run kiểm tra lỗi` cũng cho cùng báo cáo.
- **Lỗi logic (chạy được nhưng làm sai), vd "tại sao rắn đi xuyên tường":**
  - **Chơi thử game bằng phím giả** ([game_probe.py](../src/hub/agents/code/game_probe.py), 0 request): game pygame chạy trên
    màn hình ảo, Python bấm phím hợp với mô tả (sang phải, lên, cách…) rồi ở mỗi khung hình (tối đa 2 lần/giây) ghi lại
    các biến của vòng lặp game (điểm, vị trí rắn, hướng, `game_over`…) và chụp ảnh. Model đọc các biến này như một bảng
    theo thời gian để thấy chỗ sai; ảnh chụp có trong báo cáo (Telegram gửi kèm ảnh). Model cũng tự gọi được công cụ
    `play` với phím và thời điểm nó chọn (vd `RIGHT@0.5 DOWN@2`) để thử lại. Game có menu thì Python tự bấm Enter/Space để vào chơi.
  - **Điều kiện không thể đúng** (0 request): trong lúc chơi thử, Python theo dõi từng câu `if` của game và chỉ ra câu không bao giờ
    đúng được, kèm con số: "`x == foodx`: x chia 20 dư 10, foodx chia 20 dư 0, hai giá trị lệch nhau". Sau khi sửa, game được chơi
    lại; điều kiện đó vẫn không thể đúng thì bản nháp bị trả về cho agent sửa tiếp, bạn không phải duyệt bản sai.
  - **Tái hiện lỗi trước khi sửa** ([repro.py](../src/hub/agents/code/repro.py), 1 request): model viết code gọi thẳng code của
    dự án và `assert` hành vi đúng. Python chạy nó: fail ở assertion nghĩa là đã tái hiện được lỗi; phần tái hiện đi kèm khi
    đề xuất sửa và **phải chạy qua sau khi sửa** (nằm trong các kiểm tra chạy lại). Chạy qua hoặc hỏng thì model được báo
    là chưa tái hiện được. Muốn giữ làm test hồi quy, model thêm nó vào patch (bạn duyệt như mọi file khác).
    - Chỉ chạy khi có [sandbox Docker](#chạy-lệnh-trong-docker-tuỳ-chọn), vì đây là code bạn chưa đọc; không có thì bỏ qua bước này.
    - Python: một script trong thư mục dữ liệu của hub, không ghi vào dự án.
    - JS/TS, Go, Rust: một file test theo framework của dự án (vitest, jest, `node --test`, `go test`, `cargo test`), chạy
      trong **bản sao tạm** của dự án nên file của bạn không bị đụng.
    - Tắt bằng `/code config repro_first false`.

## Công cụ lấy bằng chứng của Code Agent

Model tự gọi các công cụ này trong vòng tìm hiểu (0 request mỗi lần chạy, chỉ tốn lượt của model):

| Công cụ | Làm gì |
|---|---|
| `refs` | Nơi định nghĩa và **mọi chỗ dùng** một hàm/class/biến, mọi ngôn ngữ phổ biến ([symbols.py](../src/hub/agents/code/symbols.py)). Sau khi sửa, Python cũng báo tên bị xoá/đổi mà file JS/TS/Go/Rust/C# khác vẫn dùng. |
| `trace` | **Xem giá trị biến** tại một dòng mỗi lần dòng đó chạy khi chạy test/chương trình ([trace.py](../src/hub/agents/code/trace.py)). Python: `sys.settrace`, không sửa file nào; biểu thức được kiểm tra trước (chỉ tên biến, thuộc tính, chỉ số, phép tính, `len/min/max…`). JS/TS, Go, Rust, C#, Java, Kotlin: chèn dòng in tạm vào bản sao dự án. "Dòng không chạy lần nào" cũng là bằng chứng. |
| `run_tests`, `run` | Chạy test / chạy thử chương trình có sẵn. |
| `play` | Chơi thử game pygame bằng phím giả, ghi biến theo thời gian. |
| `browse` | Mở web app của dự án trong Chromium ẩn: lỗi console, request hỏng, bấm thử nút, ảnh chụp ([webcheck.py](../src/hub/agents/code/webcheck.py)). URL `localhost` (app bạn đang chạy) hoặc file `.html` của dự án (Python tự phục vụ thư mục dự án ở 127.0.0.1, file bí mật và file ẩn trả 404). Cần Playwright. |
| `research` | Tra web (tài liệu, thông báo lỗi lạ), 1-2 request. |

Server JS/Go/Rust (express/fastify/koa, `net/http`/gin/echo/fiber, axum/actix/rocket) cũng được tự chạy thử vài giây sau
khi sửa và khi tìm lỗi, như game/server Python ([commands.py](../src/hub/agents/code/commands.py)). CLI và GUI không tự chạy
(có thể ghi file hoặc cần màn hình). Cổng đang bận thì bỏ qua, không tính là lỗi.

## Hiểu câu nối tiếp và lời than phiền

([followup.py](../src/hub/agents/code/followup.py), 0 request)

- **Nhớ việc vừa làm:** "vẫn chưa được", "à nhầm, 8% thôi", "bỏ cái đó đi" được đọc cùng vài lượt chat trước và **diff của lần sửa gần
  nhất** trong dự án (24 giờ). "Vẫn chưa được" nghĩa là lần sửa trước không trúng: model phải tìm nguyên nhân khác. Lần sửa đã `/undo` thì
  được ghi rõ là đã hoàn tác.
- **Than phiền là việc cần làm:** "không bấm được", "ra sai vậy", "mở lên là tắt liền", "chua duoc" (có dấu hay không) ngay sau khi sửa code,
  hoặc trong phiên của một dự án, đi thẳng tới Code Agent, không tốn request hỏi Chat. Agent bắt đầu từ bằng chứng: chạy chương trình, mở trang, chơi thử game.
- **Bước tiếp theo:** "ừ sửa đi", "thêm nút đổi màu nền", "cho nó chạy nhanh hơn chút" sau một câu trả lời về code cũng vào thẳng Code Agent.
  "chạy thử xem" thì chạy chương trình của dự án, hoặc mở trang web của nó (agent `/run`); "code này chạy sao" thì trả lời lệnh cần gõ.
  "Ừ sửa đi" khi việc đó đã xong ở lượt trước thì agent nói là đã xong, không bày thêm việc.
- **Dự án nhỏ** (tối đa 20 file mã nguồn, vừa context) được gửi trọn ngay lần gọi đầu, khỏi tốn một lượt đọc file.

## Cách Code Agent sửa: bản nháp, nhật ký, đổi model

- **Chạy thử bản nháp trước khi hỏi bạn** ([shadow.py](../src/hub/agents/code/shadow.py)): patch được áp dụng vào một **bản sao
  tạm** của dự án (trong thư mục dữ liệu của hub; `node_modules`/`.venv` được liên kết, không chép) và chạy đủ các kiểm tra
  như sau khi áp dụng thật: test, kiểm tra tĩnh, script/test tái hiện lỗi, chạy thử chương trình. Bản nháp chỉ chạy trong
  [sandbox Docker](#chạy-lệnh-trong-docker-tuỳ-chọn); không có sandbox thì trang duyệt ghi rõ là chưa chạy thử. Bản nháp lỗi thì agent
  tự sửa trước (file của bạn chưa bị đụng); bạn chỉ được hỏi duyệt bản đã chạy qua, và trang duyệt ghi rõ điều đó. Áp dụng
  đúng bản nháp đó thì kết quả kiểm tra được dùng lại, không chạy lần hai. Dự án quá lớn để chép (> 6000 file / 150 MB):
  bỏ qua bước này. Tắt: `/code config verify_draft false`.
- **Nhật ký điều tra:** model ghi điều đã xác định / đã loại trừ kèm bằng chứng; Python ghi thêm mỗi lần sửa và kết quả kiểm
  tra. Nhật ký đi theo mọi lượt và lần sửa sau ("đừng thử lại hướng đã loại trừ") và nằm cuối báo cáo. Nhận định mới nhất
  của model hiện trong tiến trình ("Nhận định: …").
- **Ngân sách theo tiến triển:** lần sửa nào cũng làm số lỗi giảm (test fail, lỗi type, lỗi lint), hoặc qua được lỗi này
  tới một lỗi chưa gặp (chương trình có nhiều lỗi nối nhau), thì được thêm tối đa 2 lần sửa (và 4 request); đứng yên hoặc quay
  lại lỗi cũ thì dừng như cũ. Tắt: `adaptive_budget false`.
- **Đổi model khi kẹt:** sửa 2 lần vẫn đúng một lỗi thì thay vì dừng, agent thử thêm một lần với model khác: `code` → model
  mạnh (`code_strong`), model mạnh → `code_alt` (model đứng thứ hai trong pool, hoặc `HUB_MODEL_CODE_ALT`, vd một model
  OpenRouter/Ollama). Tắt: `escalate_model false`.
- **Ý kiến thứ hai (tuỳ chọn, +1 request):** `/code config second_opinion true` để patch từ 60 dòng được một model khác đọc
  lại trước khi tới bạn; lỗi thật nó chỉ ra được sửa trước, còn lại hiện trên trang duyệt.
- **Gợi ý giữa chừng:** đang chạy mà bạn nghĩ ra điều gì ("lỗi nằm ở hàm update", "đừng đụng file config"): Telegram gõ
  `/hint <gợi ý>`, VS Code cứ gõ vào ô chat khi agent đang làm. Agent đọc nó trước bước suy luận tiếp theo (0 request thêm).

Chọn model: `/code` dùng `get_llm("code")`, `get_llm("code_strong")` và khi bị kẹt `get_llm("code_alt")` của ModelRouter. Đặt `HUB_MODEL_CODE` và `HUB_MODEL_CODE_STRONG` trong `.env` để chọn model. Nếu để trống `HUB_MODEL_CODE_STRONG`, `code_strong` lấy các model không phải lite trong `HUB_MODELS` trước (flash/pro), lite để dự phòng.

**Thinking** (model suy nghĩ trước khi trả lời: tốn thêm token, không tốn thêm request). Mặc định Code Agent 4096 token, Code Agent mạnh 8192, Chat/QA/Research 1024, supervisor để model tự quyết. Đổi bằng `HUB_THINKING_<AGENT>` (`-1` = model tự quyết, `0` = tắt), tắt hết bằng `HUB_THINKING=false`, hoặc trong trang Cài đặt → Model & API. Model lite được tối đa 2048 (`HUB_THINKING_LITE`): cho nhiều hơn thì nó nghĩ lan man cả phút rồi câu trả lời bị cắt. Model nào không nhận cấu hình thinking (lỗi 400) thì hub tự gọi lại không có thinking và ghi nhớ cho các lần sau.

## Mã nguồn

```text
src/hub/agents/code/
├── spec.py        # đăng ký AgentSpec (name="code", parallel_safe=False)
├── graph.py       # workflow LangGraph (subgraph, interrupt/resume)
├── state.py       # trạng thái workflow
├── settings.py    # đọc/ghi/validate cấu hình, lệnh /code config
├── security.py    # chính sách đường dẫn, secret và allowlist lệnh
├── newproject.py  # nhận diện yêu cầu tạo dự án mới, chọn thư mục
├── plan.py        # /code plan: kế hoạch nhiều bước, lưu tiến độ, nhánh hub/…, commit mỗi bước
├── commands.py    # phân loại lệnh (tự chạy / hỏi / chặn), chạy thử có giới hạn
├── effects.py     # lệnh kiểm tra nào thật ra có sửa file hoặc gọi chương trình khác
├── checks.py      # kiểm tra tự động cho JS/TS, Go, Rust, C# và nhận lỗi có từ trước
├── autofix.py     # ruff/eslint --fix trước khi gọi Gemini, nhận ra lần sửa không tiến triển
├── loop.py        # vòng gọi công cụ (read/grep/glob/ls/outline/refs/run_tests/run/trace/play/browse/research)
├── diagnose.py    # tìm lỗi thật trước khi sửa (biên dịch, kiểm tra tĩnh, test, chạy thử)
├── page_check.py  # mở trang web vừa sửa trong trình duyệt ẩn, bấm thử các nút
├── followup.py    # câu nối tiếp: hội thoại trước, diff lần sửa gần nhất, nhận ra lời than phiền
├── repro.py       # tái hiện lỗi logic bằng script/test trước khi sửa
├── shadow.py      # bản sao tạm của dự án: chạy thử bản nháp, log tạm, test tái hiện
├── gate.py        # cửa duy nhất cho code chưa duyệt: chạy trong Docker hoặc không chạy
├── trace.py       # công cụ trace: giá trị biến tại một dòng
├── symbols.py     # công cụ refs, tên bị xoá vẫn được dùng (nhiều ngôn ngữ)
├── webcheck.py    # công cụ browse cho web app của dự án
├── game_probe.py  # công cụ play: chơi thử game pygame bằng phím giả
├── hints.py       # gợi ý người dùng gửi khi agent đang chạy (/hint)
├── explore.py     # import graph, symbol index, AST slicing, Python review, công thức đã học
├── tools.py       # context, patch, diff, backup, git (chỉ đọc), kiểm tra
├── prompts.py     # prompt và schema cho Gemini
└── report.py      # prompt duyệt, trang diff, báo cáo cuối
```

Các module khác:

```text
src/hub/
├── supervisor.py, orchestrator.py, graph.py, registry.py   # định tuyến và ghép các agent
├── model_router.py, providers.py, llm.py                   # gateway LLM, Gemini + Groq/OpenRouter/Ollama
├── privacy.py, usage.py                                     # che dữ liệu, ledger, egress log, giới hạn
├── code_search.py                                           # tìm code theo nghĩa (BM25 + embedding tuỳ chọn)
├── review.py, pr_review.py, review_store.py                 # /review, /review pr, góp ý cho /code sửa theo review
├── voice.py, images.py, video.py, documents.py              # tin nhắn thoại, ảnh, video, PDF/DOCX
├── niche.py, outliers.py, retention.py                    # cho người làm YouTube: ngách, video vượt trội, giữ chân người xem
├── agents/  chat, qa, search, context, research, code, git, run, data, browse
└── interfaces/  telegram, vscode, web                            # (CLI: cli.py, MCP: mcp_server.py)
```

`approval`, `ask` và `commands` là các node riêng, không gọi LLM: LangGraph chạy lại cả node bị gián đoạn khi resume, nên cách này đảm bảo patch bạn đã duyệt chính là patch được áp dụng.
