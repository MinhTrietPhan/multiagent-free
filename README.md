# Agent Hub

Agent Hub là nền tảng multi-agent chạy local bằng Python và LangGraph, mặc định dùng Gemini (thêm được Groq, OpenRouter hoặc Ollama chạy trên máy). Giao diện gồm CLI, Telegram Bot (nhận cả tin nhắn thoại), extension VS Code và MCP server. Dự án có 11 agent, cùng Supervisor, Orchestrator, memory, skills, tool registry và MCP bridge.

| Agent | Chức năng | Request |
|---|---|---|
| `chat` | Trò chuyện, kiến thức chung, code mẫu; câu mơ hồ thì tự chuyển cho agent phù hợp | 1 |
| `qa` | Hỏi đáp, phân tích kiến trúc/source code của dự án | 1+ |
| `search` | Tìm trong code: khớp nguyên văn, rồi tìm theo nghĩa (hiểu cả tiếng Việt) | 0 |
| `context` | Tạo/cập nhật Project Context | 0 |
| `research` | Trả lời câu hỏi bằng web (so sánh, giá, cách làm, tài liệu, Stack Overflow), tổng hợp tin, kiểm chứng; trả lời có trích dẫn | tin tức 1, câu hỏi 3–4, `deep` ≤6 |
| `code` | Đọc, sửa và tạo code (Python, JS/TS, Go, Rust, C#…); duyệt diff trước khi ghi; tự kiểm tra và tự sửa lỗi; `/code plan` cho việc nhiều bước trên nhánh riêng | thường 1–2 mỗi bước |
| `git` | Trạng thái, diff, tạo nhánh, commit, push, mở PR, merge; mọi lệnh ghi đều hỏi trước | 0 (commit/PR không có message: 1) |
| `run` | Chạy test, build, cài thư viện, chạy chương trình và cho xem output; cài đặt/lệnh lạ hỏi trước | 0 |
| `data` | Phân tích CSV/TSV/JSON/Excel: tổng quan cột, tổng/trung bình/đếm theo nhóm, lọc, top, biểu đồ | 0 (câu có điều kiện: 1) |
| `browse` | Mở trang web hoặc web app ở localhost: lỗi console, request hỏng, ảnh chụp, khổ điện thoại, bấm thử | 0 (có câu hỏi: 1) |
| `web` | Làm việc trên web: bấm nút, chọn mục, điền form; hỏi trước khi gửi, không nhập mật khẩu hay thanh toán | 1 mỗi lượt đọc trang, ≤12 |

Thêm: `/review` (thay đổi chưa commit hoặc `/review pr <số>` trên GitHub), `/doc` (PDF/DOCX/ảnh), `/undo`, `/doctor`, `/usage`, `/privacy`, `/allow` (thư mục agent được làm việc), `/schedule` (lịch bằng câu tự nhiên, kết quả về Telegram và VS Code).

[Việc hằng ngày](#việc-hằng-ngày), đa số 0 request: nhắc việc, hẹn giờ, chụp màn hình, tìm và gửi file, bản tin sáng, giọng nói, kế hoạch nhiều bước.

Cài đặt từ đầu (clone, Python, `.env`, extension VS Code): xem [Cài đặt](#cài-đặt); dùng nhanh: [Bắt đầu sử dụng](#bắt-đầu-sử-dụng).

Dự án được tối ưu cho **Gemini API miễn phí**: ít request, ít token, và **không gửi dữ liệu nhạy cảm** lên Google. Xem [Gemini free tier: tiết kiệm và bảo mật](#gemini-free-tier-tiết-kiệm-và-bảo-mật).

## Architecture

```text
CLI / Telegram Bot / VS Code
  -> Supervisor (luật từ khoá bằng Python trước; LLM chỉ khi câu mơ hồ, có kèm lịch sử gần đây)
      -> Chat / QA / Search / Context / Research / Code / Git / Run / Data / Browse / Web / PC / Task
      -> Orchestrator (chỉ phối hợp các agent parallel-safe)
      -> Manager (việc nhiều bước khác loại): nghĩ 1 request -> 1-3 bước (agent, lệnh, web, file) -> đọc kết quả -> ... tối đa 12 request
           -> agent phụ song song, nguồn riêng -> trọng tài phân xử
  sau lượt khó hoặc bị sửa -> learn.py xem lại ở nền (1 request) -> skill

Mọi request LLM -> LLM Gateway (model_router.py)
  redact (privacy.py) -> cache -> rate limit -> gọi/failover (Gemini, Groq, OpenRouter, Ollama) -> ledger + egress log
  -> khôi phục placeholder

Tìm code (code_search.py, trên máy, 0 request): chunk theo hàm/class -> tách từ trong tên -> Việt->Anh, đồng nghĩa
  -> BM25 (+ embedding Ollama nếu bật); dùng cho /search, QA, MCP và Code Agent

Research Agent
  -> Planner (Python cho tin tức ngắn; Gemini cho câu hỏi/kiểm chứng/câu hỏi tiếp: câu hỏi độc lập, truy vấn, từ khoá 2 thứ tiếng)
  -> vòng: Search (Brave/Tavily nếu có key, DDGS, Wikipedia, Hacker News, Stack Overflow, GitHub, Google News RSS, RSS báo Việt)
           -> Select -> Fetch (HTML, bảng, PDF, link ra; Playwright cho trang JS) -> Rank (có cache)
           -> Reader (Gemini: ghi chú theo trang, đủ chưa, còn thiếu gì, truy vấn mới, link cần mở)
  -> Evidence policy (sàn Python: digest ≥5 câu chuyện, verify ≥2 nguồn độc lập, answer ≥3 trang từ ≥2 site)
  -> Synthesis (Gemini: câu trả lời trích dẫn [n] từ ghi chú + trang; không gửi URL)
  -> Report

Code Agent (LangGraph subgraph)
  entry -> resolve project (+ công thức đã học) -> gather (Python: import graph, symbol, AST slice)
        -> propose (vòng gọi tool: read/grep/glob/ls/outline/run_tests; rồi edits / remaining / question) -> validate
        -> approval (human) -> execute (apply + checks + Python review) -> report (+ lưu công thức)
              ^---- repair loop (context gọn) ----|      ^---- next round / ask user ----|
  /code plan: plan_make (1 request) -> plan_approval (human, 1 lần) -> nhánh hub/<việc>
        -> mỗi bước chạy lại luồng trên (tự duyệt trên nhánh) -> commit -> bước kế -> plan_done
```

Research Agent và Code Agent đều là agent độc lập, `parallel_safe=False`. Mọi vòng lặp tìm kiếm/chọn/tải/xếp hạng/khám phá code là Python deterministic với ngân sách cứng; Gemini chỉ được gọi ở các bước cần suy luận.

## Cài đặt

Hướng dẫn từ lúc clone về tới lúc chạy được CLI, Telegram và extension VS Code. Các lệnh dưới đây viết cho
PowerShell trên Windows; macOS/Linux ghi chú ở từng bước.

### Cài nhanh bằng một lệnh

Cần có sẵn **Git** và **Python 3.11+** (thêm **Node.js** nếu muốn extension VS Code). Script làm hết Bước 1–3 và 5:
clone (hoặc `git pull` nếu đã có), tạo môi trường Python riêng `.venv`, `pip install -e`, tạo `.env` từ
`.env.example` (không ghi đè `.env` đã có), build và cài extension VS Code khi có Node.js, rồi thêm lệnh `hub` vào PATH.

Windows (PowerShell):

```powershell
irm https://raw.githubusercontent.com/MinhTrietPhan/multiagent-free/main/install.ps1 | iex
```

macOS / Linux / Git Bash:

```bash
curl -fsSL https://raw.githubusercontent.com/MinhTrietPhan/multiagent-free/main/install.sh | bash
```

Mặc định cài vào `~/agent-hub`. Tuỳ chọn:

| PowerShell | Bash | Ý nghĩa |
|---|---|---|
| `-Dir D:gent-hub` | `--dir ~/tools/agent-hub` | Thư mục cài |
| `-Full` | `--full` | Cài thêm `/browse` (Playwright + Chromium), voice, MCP server, đếm token chính xác |
| `-NoExtension` | `--no-extension` | Không build extension VS Code |
| `-NoPath` | `--no-path` | Không thêm `hub` vào PATH |

Truyền tuỳ chọn khi cài một lệnh:
`& ([scriptblock]::Create((irm https://raw.githubusercontent.com/MinhTrietPhan/multiagent-free/main/install.ps1))) -Dir D:\agent-hub -Full`
hoặc `curl -fsSL …/install.sh | bash -s -- --dir ~/tools/agent-hub --full`. Đã clone sẵn thì chạy `.\install.ps1` /
`./install.sh` ngay trong thư mục đó. Chạy lại script bất cứ lúc nào cũng an toàn.

Xong thì điền `GOOGLE_API_KEY` trong `.env` (Bước 3), mở **terminal mới** và gõ `hub`. Windows thêm
`<thư mục>\.venv\Scripts` vào PATH của user; macOS/Linux tạo link trong `~/.local/bin`. Script in sẵn hai dòng
`agentHub.pythonPath` / `agentHub.hubDir` để dán vào VS Code Settings. Các bước dưới đây là cách cài tay (dùng Conda
hoặc venv tự tạo).

### Bước 0. Phần mềm cần có

| Phần mềm | Dùng cho | Bắt buộc? |
|---|---|---|
| [Git](https://git-scm.com) | Clone mã nguồn; Git Agent, `/undo`, `/code plan` (nhánh riêng) | Có |
| Python 3.11+ (khuyến nghị 3.12): [Miniconda](https://docs.conda.io/en/latest/miniconda.html) hoặc [python.org](https://www.python.org/downloads/) | Chạy hub | Có |
| Gemini API key (miễn phí) ở [Google AI Studio](https://aistudio.google.com/apikey) | Mọi agent dùng LLM | Có (trừ khi chỉ dùng Ollama) |
| [Node.js](https://nodejs.org) 18+ (khuyến nghị bản LTS) | Build extension VS Code; agent chạy/kiểm tra dự án JS/TS | Khi dùng VS Code hoặc làm dự án JS |
| [VS Code](https://code.visualstudio.com) 1.90+ | Extension Agent Hub | Khi dùng VS Code |
| [GitHub CLI](https://cli.github.com) (`gh auth login`) | `/git pr`, `/review pr` | Tuỳ chọn |
| Go, Rust (cargo), .NET SDK | Agent kiểm tra/chạy dự án viết bằng các ngôn ngữ đó | Tuỳ chọn |
| [Ollama](https://ollama.com) | Model chạy trên máy, không gửi gì ra internet | Tuỳ chọn |

Kiểm tra nhanh:

```powershell
git --version
python --version      # hoặc: conda --version
node --version        # chỉ cần khi dùng VS Code / dự án JS
```

### Bước 1. Lấy mã nguồn

```powershell
git clone https://github.com/MinhTrietPhan/multiagent-free.git agent-hub
cd agent-hub
```

Các bước sau đều chạy trong thư mục `agent-hub` này.

### Bước 2. Tạo môi trường Python và cài hub

**Cách A: Conda** (khuyến nghị)

```powershell
conda create -n agent-hub python=3.12 -y
conda activate agent-hub
pip install -c constraints.txt -e ".[research,telegram,docs,images,dev]"
```

**Cách B: venv của Python** (không cần Conda)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1          # macOS/Linux: source .venv/bin/activate
pip install -c constraints.txt -e ".[research,telegram,docs,images,dev]"
```

PowerShell báo "running scripts is disabled": chạy một lần
`Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`, rồi kích hoạt lại.

`-e` (editable) nghĩa là hub chạy thẳng từ thư mục mã nguồn: sau `git pull` không cần cài lại, trừ khi
`pyproject.toml` có thêm thư viện.

Các extra trong ngoặc vuông là phần cài thêm. Dòng trên đủ cho hầu hết tính năng; thêm extra khác khi cần:

| Extra | Dùng cho |
|---|---|
| `research` | Research Agent (ddgs, requests, trafilatura, beautifulsoup4, pypdf) |
| `telegram` | Telegram Bot (`python-telegram-bot`) |
| `docs` | Hỏi file PDF/DOCX bằng `/doc` và file gửi qua Telegram (`pypdf`, `python-docx`); file văn bản/code không cần extra này |
| `images` | `/paste` ảnh từ clipboard và thu nhỏ ảnh lớn (`pillow`); ảnh PNG/JPG/WebP kéo vào terminal vẫn dùng được khi thiếu extra này |
| `dev` | `pytest` (chạy bộ test của hub) |
| `research-browser` | `/browse`, công cụ `browse` của Code Agent và đọc trang cần JavaScript trong Research (`playwright`). **Sau khi cài, chạy thêm `playwright install chromium`** |
| `mcp` | Chạy Agent Hub làm MCP server `hub-mcp` (`mcp`). Dùng tool của MCP server khác thì **không** cần gói này |
| `voice` | Chuyển tin nhắn thoại Telegram thành chữ ngay trên máy (`faster-whisper`, 0 request). Không cài thì dùng Gemini |
| `tokens` | Đếm token chính xác (`tiktoken`); mặc định ước lượng chars/4 |

Cài đủ mọi thứ:

```powershell
pip install -c constraints.txt -e ".[research,research-browser,telegram,docs,images,voice,mcp,tokens,dev]"
playwright install chromium
```

Không cần extra: `/data` (đọc CSV/Excel bằng thư viện chuẩn), `/run`, tìm code theo nghĩa.

### Bước 3. Tạo file `.env`

```powershell
copy .env.example .env      # macOS/Linux: cp .env.example .env
```

Mở `.env` và điền tối thiểu:

```dotenv
GOOGLE_API_KEY=<key lấy ở aistudio.google.com/apikey>
```

Những khoá hay dùng khác (đều có giải thích trong `.env.example`):

| Khoá | Ý nghĩa |
|---|---|
| `HUB_MODELS` | Thứ tự model dự phòng, vd `gemini-2.5-flash-lite,gemini-2.5-flash` |
| `HUB_MODEL_CODE`, `HUB_MODEL_CODE_STRONG`, `HUB_MODEL_CODE_ALT` | Model cho Code Agent (thường, mạnh, model đổi sang khi bị kẹt) |
| `HUB_WORKSPACE_ROOTS` | Thư mục agent được làm việc, cách nhau `;`. **Không bắt buộc**: thư mục mới được hỏi một lần rồi nhớ, thư mục mở trong VS Code tự được nhớ, `/allow` để xem/thêm/bỏ |
| `HUB_TELEGRAM_BOT_TOKEN`, `HUB_TELEGRAM_ALLOWED_USER_ID` | Chỉ khi dùng Telegram |
| `HUB_DATA_DIR` | Nơi lưu lịch sử, memory, cache, backup (mặc định `~/.agent-hub`) |

`.env` chứa key nên đã nằm trong `.gitignore`: đừng commit nó. Sửa `.env` bằng giao diện cũng được: trang Cài đặt
của extension VS Code.

### Bước 4. Chạy thử và kiểm tra

```powershell
hub
```

Trong `hub`, gõ:

```text
/doctor          # model và key, gói đã cài, Playwright/Chromium, GitHub CLI, file .env đang dùng (0 request)
/doctor ping     # gọi thử Gemini 1 request: key đúng chưa, model nào dùng được
/help
```

Mỗi lần mở terminal mới, kích hoạt lại môi trường trước khi chạy `hub`:
`conda activate agent-hub` (hoặc `.\.venv\Scripts\Activate.ps1`).

Chạy bộ test của hub (tuỳ chọn, cần extra `dev`):

```powershell
python -m pytest -q
```

### Bước 5. Cài extension VS Code (build cả extension lẫn webview)

Extension nằm trong `vscode-extension/`. Bản build **không có sẵn trong git**: `out/` (code extension đã bundle),
`media/chat.js`, `media/settings.js` (webview khung chat và trang Cài đặt) và file `.vsix` đều được tạo ra từ mã nguồn,
nên sau khi clone phải build một lần:

```powershell
cd vscode-extension
npm install          # tải công cụ build (esbuild, typescript, vsce) và markdown-it
npm run package      # typecheck -> build extension -> build webview -> đóng gói agent-hub-vscode-0.3.0.vsix
code --install-extension agent-hub-vscode-0.3.0.vsix --force
cd ..
```

`npm run package` làm lần lượt:

| Lệnh con | Làm gì | Kết quả |
|---|---|---|
| `npm run typecheck` | Kiểm tra kiểu TypeScript | (không tạo file) |
| `npm run build:ext` | Bundle `src/*.ts` bằng esbuild | `out/extension.js` |
| `npm run build:webview` | Bundle webview `webview/chat.js`, `webview/settings.js` | `media/chat.js`, `media/settings.js` |
| `vsce package` | Đóng gói | `agent-hub-vscode-0.3.0.vsix` |

Không có lệnh `code` trong terminal: trong VS Code mở **Extensions** (Ctrl+Shift+X) → nút `...` → **Install from
VSIX...** → chọn file `.vsix` vừa tạo. (Hoặc bật lệnh: Ctrl+Shift+P → **Shell Command: Install 'code' command in
PATH** trên macOS; trên Windows bản cài VS Code có tuỳ chọn "Add to PATH".)

Rồi chỉ cho extension Python đã cài hub và thư mục chứa `.env`. Ctrl+Shift+P → **Preferences: Open User Settings
(JSON)**, thêm:

```json
"agentHub.pythonPath": "C:/Users/<bạn>/miniconda3/envs/agent-hub/python.exe",
"agentHub.hubDir": "D:/duong-dan/agent-hub"
```

- `agentHub.pythonPath`: Python của môi trường ở Bước 2. Lấy đường dẫn bằng
  `python -c "import sys; print(sys.executable)"` khi môi trường đang bật. Với venv:
  `D:/duong-dan/agent-hub/.venv/Scripts/python.exe`.
- `agentHub.hubDir`: thư mục `agent-hub` (nơi có `.env`). Bỏ trống thì dùng thư mục workspace đầu tiên.
- `agentHub.extraWorkspaceRoots` (tuỳ chọn): thư mục được phép làm việc ngoài các thư mục đang mở.

Cuối cùng Ctrl+Shift+P → **Developer: Reload Window**. Biểu tượng **Agent Hub** hiện ở thanh bên trái; mở nó và gõ
`/doctor` để kiểm tra.

### Cập nhật: `hub update`

```powershell
hub update --check    # chỉ xem có gì mới
hub update            # cập nhật
```

`hub update` ([updater.py](src/hub/updater.py), không gọi LLM):

1. `git fetch` và liệt kê các commit mới.
2. `git pull --ff-only`: không bao giờ tự gộp. Nếu bạn có commit riêng hoặc sửa đúng file mà bản mới cũng sửa, nó
   dừng và chỉ cách xử lý (`git stash`, chạy lại, `git stash pop`).
3. `pyproject.toml` hoặc `constraints.txt` (phiên bản thư viện đã test) đổi → `pip install -c constraints.txt -e ".[extras]"` với đúng các extra lúc cài (lưu trong `.hub-install.json`;
   cài tay thì mặc định `research,telegram,docs,images`). Không đổi thì bỏ qua pip.
4. `vscode-extension/` đổi và có npm → build lại extension; có lệnh `code` thì cài lại luôn.
5. Bot Telegram đang chạy nền (`hub telegram start`) → tự khởi động lại để dùng bản mới.

Cài tay không có `hub` trong PATH thì chạy `python -m hub.cli update` trong môi trường đã cài. Sau khi cập nhật:
**Developer: Reload Window** trong VS Code (nếu extension đổi). Chỉ sửa phần Python: chạy lệnh **Agent Hub: Khởi động lại backend**
là đủ, không cần build lại extension. Bot Telegram mở tay trong terminal: tắt (Ctrl+C) rồi chạy lại `hub-telegram`.

### Lỗi thường gặp

| Hiện tượng | Cách xử lý |
|---|---|
| `hub` / `hub-telegram`: "not recognized" | Chưa kích hoạt môi trường: `conda activate agent-hub` (hoặc `.venv`) |
| VS Code: "Không chạy được python" / "Backend dừng ngay khi khởi động" | `agentHub.pythonPath` chưa trỏ tới Python đã `pip install -e .`; xem chi tiết bằng **Agent Hub: Mở log** |
| VS Code: giao diện chat không đổi sau khi cập nhật | Chưa build lại webview (`npm run package`), chưa cài lại `.vsix` (`--force`) hoặc chưa **Reload Window** |
| VS Code: khung chat trắng | Thiếu `media/chat.js`: chạy `npm run build` (hoặc `npm run package`) trong `vscode-extension` |
| `npm run package` lỗi cú pháp / esbuild | Node.js quá cũ: cài bản LTS mới |
| Agent không đọc được `.env` / báo thiếu `GOOGLE_API_KEY` | CLI: chạy `hub` từ thư mục có `.env`; VS Code: kiểm tra `agentHub.hubDir`. Mục "Bí mật trong git" của `/doctor` ghi đường dẫn file `.env` đang dùng |
| `Chưa cài Playwright` khi `/browse` | `pip install -e ".[research-browser]"` rồi `playwright install chromium` |
| 429 / hết quota | Thêm model vào `HUB_MODELS` (vd bản `-lite`, Groq, Ollama), xem `/models` và `/usage` |
| Agent "chưa cho phép" thư mục dự án | Trả lời `y` khi được hỏi, hoặc `/allow D:\duong-dan\du-an` |

## Bắt đầu sử dụng

**Cửa sổ chat (Windows):** bấm đúp `Agent Hub.bat`. Xem [Cửa sổ chat](#cửa-sổ-chat-trên-máy-tính).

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

**Telegram:** điền token ở Bước 3, chạy `hub-telegram`, nhắn cho bot như nhắn CLI. Xem [Telegram Bot](#telegram-bot).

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

Chi tiết từng phần ở các mục bên dưới.

## Gemini free tier: tiết kiệm và bảo mật

Theo điều khoản của bản miễn phí, Google có thể dùng nội dung bạn gửi để cải thiện sản phẩm. Vì vậy mọi byte gửi lên Gemini đều đi qua **một cửa duy nhất** là `ModelRouter` trong [src/hub/model_router.py](src/hub/model_router.py). Không agent nào gọi Gemini mà bỏ qua được cửa này.

**Che dữ liệu** ([src/hub/privacy.py](src/hub/privacy.py)), bật mặc định:

- Thay bằng placeholder `⟦KIND_N⟧` trước khi gửi:
  - API key (Google `AIza…`, `sk-…`, `ghp_…`, `AKIA…`, Slack, token Telegram), JWT, private key.
  - Phép gán `password=/token=/api_key=` có hay không có dấu nháy, `password: …` trong YAML, `Password=…;` trong connection string, «mật khẩu: …», và `user:pass@` trong địa chỉ.
  - Chuỗi ngẫu nhiên dài, email, số điện thoại VN.
  - Đường dẫn `C:\Users\<tên>` hoặc `/home/<tên>`, và các từ bạn tự khai trong `HUB_REDACT_TERMS`.
- Placeholder trong câu trả lời được **khôi phục cục bộ**. Code Agent **từ chối** mọi patch còn chứa placeholder, nên không bao giờ ghi `⟦SECRET⟧` xuống đĩa.
- **File riêng tư** không bao giờ được đọc, tìm kiếm hay gửi đi: `.env`, credentials, khoá riêng, `HUB_PRIVATE_GLOBS`, và file `.hubignore` trong từng project (cú pháp glob như `.gitignore`, ví dụ `data/**`). Dự án là một thư mục con của repo lớn hơn thì `/git` và `/review` theo cả `.hubignore` ở thư mục gốc của repo và ở các thư mục trên đường tới file.
- **Nhật ký gửi đi** lưu ở `<HUB_DATA_DIR>/egress.jsonl`, mỗi dòng gồm thời gian, agent, model, số ký tự/token, số mục đã che theo loại và hash. Không lưu nội dung, trừ khi bật `HUB_EGRESS_LOG_FULL=true`, khi đó lưu bản đã che để bạn tự kiểm tra. Xem bằng `/privacy`.
- QA chỉ gửi **đường dẫn tương đối** và chỉ gửi những dòng memory liên quan tới câu hỏi.

**Model khác ngoài Gemini (tuỳ chọn)** ([src/hub/providers.py](src/hub/providers.py)):

**Tự dự phòng:** có `GROQ_API_KEY` hoặc `OPENROUTER_API_KEY` và không đặt `HUB_MODELS` thì khi mọi model Gemini hết lượt, hub tự chuyển sang nhà cung cấp đó; Gemini luôn được gọi trước.
Trò chuyện và hiểu câu dùng Groq trước (nhanh); Code Agent dùng OpenRouter trước vì gói free của Groq chỉ nhận 8.000 token mỗi phút. Dòng chi phí dưới câu trả lời ghi rõ "nhờ …" khi không phải Gemini trả lời. Tắt: `HUB_FALLBACK=0`; tự chọn: `HUB_FALLBACK=groq:…,openrouter:…`.
Ảnh và tin nhắn thoại vẫn chỉ gửi cho Gemini.

Muốn tự xếp cả danh sách thì thêm vào `HUB_MODELS` (hoặc `HUB_MODEL_<AGENT>`) tên có tiền tố:

| Tiền tố | Nhà cung cấp | Cần | Ghi chú |
|---|---|---|---|
| `groq:<model>` | Groq | `GROQ_API_KEY` (gói free ở console.groq.com) | Rất nhanh; vd `groq:llama-3.3-70b-versatile` |
| `openrouter:<model>` | OpenRouter | `OPENROUTER_API_KEY` | Model có đuôi `:free` không tốn tiền; OpenRouter chuyển prompt tới nhà cung cấp của model đó |
| `ollama:<model>` | Ollama trên máy bạn | Cài và mở [Ollama](https://ollama.com), `ollama pull <model>` | **Không gửi gì ra internet, không tốn quota**; `OLLAMA_BASE_URL` nếu không chạy ở `localhost:11434` |
| `openai:<model>` | Endpoint bất kỳ kiểu OpenAI (`/v1/chat/completions`) | `OPENAI_API_KEY`; `OPENAI_BASE_URL` (mặc định api.openai.com) | Đặt `OPENAI_BASE_URL` cho vLLM, LM Studio, llama.cpp server… (khi đó không bắt buộc key) |
| `<tên>:<model>` | Endpoint riêng trong `HUB_OPENAI_ENDPOINTS` | Biến key tự đặt (nếu có) | Nhiều endpoint một lúc, vd `HUB_OPENAI_ENDPOINTS=lmstudio=http://localhost:1234/v1;together=https://api.together.xyz/v1\|TOGETHER_API_KEY` → `lmstudio:qwen2.5-7b`, `together:meta-llama/Llama-3.3-70B-Instruct-Turbo` |

Ví dụ: `HUB_MODELS=gemini-2.5-flash-lite,gemini-2.5-flash,groq:llama-3.3-70b-versatile,ollama:qwen2.5-coder:7b`. Hoặc dùng model local cho bước điều phối: `HUB_MODEL_SUPERVISOR=ollama:qwen2.5:3b`. Tên model thay đổi theo thời gian, nên xem danh sách hiện tại trên trang của từng nhà cung cấp.

- Mọi lời gọi vẫn qua cùng gateway: che dữ liệu, cache, `HUB_LIMITS` (vd `groq:llama-3.3-70b-versatile:30rpm,1000rpd`, giới hạn đọc theo dấu `:` cuối), failover, sổ ghi lượng dùng và nhật ký gửi đi. `/privacy` ghi rõ prompt đang đi tới đâu.
- Model thiếu key bị bỏ qua (xem `/models`, `/doctor`). Lỗi sai key, model không còn, mất kết nối hoặc 429 đều chuyển sang model kế tiếp.

**Đổi model ngay trong chat: `/model`** (CLI, Telegram, VS Code; không cần sửa `.env` hay khởi động lại):

```text
/model                                   # danh sách đánh số, agent nào đang dùng model nào
/model 4                                 # mọi agent dùng model số 4 trước
/model groq:llama-3.3-70b-versatile      # hoặc gõ tên, kể cả openai:… / endpoint riêng
/model code gemini-2.5-flash             # chỉ một agent: chat, qa, code, research, supervisor, git, data, browse, vision, context
/model reset · /model code reset         # quay về model trong .env
```

- Lựa chọn lưu ở `<HUB_DATA_DIR>/model_choice.json`, có hiệu lực từ lần gọi model kế tiếp và dùng chung cho CLI,
  Telegram, VS Code. Nó đứng trước `HUB_MODEL_<AGENT>`; các model trong `HUB_MODELS` vẫn ở phía sau làm dự phòng, nên
  model đã chọn hết quota/lỗi thì hub tự chuyển tiếp như trước. `/model code …` áp dụng cho cả bước mạnh/ý kiến thứ hai
  của Code Agent.
- Tên provider lạ bị từ chối ngay. Thiếu key thì vẫn lưu nhưng cảnh báo (hub dùng model kế tiếp cho tới khi có key).
- Ảnh chỉ gửi cho model có trong `HUB_VISION_MODELS` (vd `groq:meta-llama/llama-4-scout-17b-16e-instruct`); model khác được bỏ qua cho lần gọi có ảnh. Thinking budget chỉ áp dụng cho Gemini. Kết quả có cấu trúc dùng JSON mode + schema trong prompt; model nhỏ chạy local có thể trả JSON sai thường xuyên hơn.

**Tiết kiệm request và token:**

- **Giới hạn tốc độ:**
  - Khai giới hạn của bạn trong `HUB_LIMITS=gemini-2.5-flash:10rpm,250000tpm,250rpd;...`. Hub chờ ngắn (tối đa `HUB_RATE_MAX_WAIT` giây) khi sắp chạm RPM, thay vì đổi sang model yếu hơn.
  - Gặp 429 theo phút thì model chỉ nghỉ đúng `retryDelay` (khoảng 60 giây), không nghỉ 1 giờ. Hết quota ngày thì nghỉ tới lúc reset (nửa đêm giờ Pacific); Groq báo "try again in 7m12s" thì nghỉ đúng chừng đó.
  - Rớt kết nối giữa chừng thì hub hỏi lại đúng model đó một lần rồi mới đổi model. Mất mạng hẳn thì báo ngay, không thử hết cả danh sách.
- **Sổ ghi lượng dùng:** lưu request và token theo agent/model/ngày. Xem bằng `/usage`. Cuối mỗi lượt có dòng `🔢 N lần gọi LLM · ~Xk token`.
- **Cache câu trả lời:** research 6 giờ, supervisor 1 giờ (`HUB_CACHE_TTL_<AGENT>`). Code Agent không bao giờ dùng cache.
- **Thứ tự prompt:** phần cố định đặt trước (quy tắc, bản đồ repo), phần thay đổi đặt sau, để Gemini tận dụng implicit caching.
- **Không tốn request điều phối:** câu rõ ràng như "tin tức…", "sửa hàm…", "giải thích…", "tìm hàm…", "tiếp tục" được Python định tuyến. Câu mơ hồ vào thẳng Chat: Chat tự trả lời (1 request) hoặc chuyển việc cho agent phù hợp.

## Cửa sổ chat trên máy tính

Bấm đúp `Agent Hub.bat` (hoặc gõ `hub web`). Hub mở một cửa sổ riêng bằng Edge hay Chrome có sẵn trên máy, không cần cài thêm gì.

- Cột trái là các dự án và cuộc trò chuyện cũ. Bấm **Mở dự án khác** để chọn thư mục.
- Bản sửa code hiện từng dòng thêm và xoá, có nút **Duyệt và ghi vào file** và **Huỷ**. Sửa xong có nút **Hoàn tác**.
- Khi `/code` đang chạy bạn vẫn hỏi chuyện khác được. Việc sửa code tiếp theo nằm ở "Chờ tới lượt" ngay trên ô nhập.
- Kéo file hoặc dán ảnh vào cửa sổ để gửi kèm. Gõ `/` để xem lệnh, `Esc` để dừng, `Ctrl+Shift+O` để mở cuộc trò chuyện mới.
- Câu trả lời hiện dần khi model đang viết (cả ở VS Code và Telegram, không tốn thêm request). Tắt: `HUB_STREAM=false`.
- Trỏ vào câu đã gửi để **Sửa lại** hoặc sao chép. Gặp lỗi thì bấm **Thử lại**. Tải lại trang không mất câu đang gõ và việc đang chờ.
- Đóng cửa sổ là hub tự tắt (đang làm dở thì làm xong mới tắt). Mở lại là chạy code mới nhất trong thư mục.

### Cài đặt trong cửa sổ chat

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
  - Cài được cả bằng lệnh, ở CLI, Telegram, VS Code: xem [`/plugin`](#plugin-và-skill-tự-dùng).
- **Skill**: viết, sửa, bật tắt, xoá skill. **Trí nhớ**: xem, thêm, quên từng điều.
- Còn lại: viết code, dự án, tra cứu, việc hằng ngày, quyền riêng tư, bot Telegram, sao lưu và kiểm tra.

Đổi các mục trong `.env` xong thì bấm **Khởi động lại** ngay trên trang: cửa sổ và cuộc trò chuyện vẫn còn. Bot Telegram chạy riêng nên có nút khởi động lại của nó.

Trang chỉ mở được trên chính máy này (`127.0.0.1`), kèm mã riêng cho mỗi lần chạy. Lỗi khi mở nằm ở `~/.agent-hub/logs/web.log`.
Tên môi trường conda trong hai file `.bat` là `agent-hub`; bạn dùng tên khác thì sửa ở đó.

## CLI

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
  trên máy đang chạy hub, bằng code (0 request) ([opener.py](src/hub/opener.py)). Nói tự nhiên cũng được:
  "mở youtube hoạt hình cho bé", "cho bé xem phim hoạt hình", "bật nhạc thư giãn", "mở gmail giúp tôi".
  Muốn tự chọn: nói "tìm video hoạt hình" (hoặc `/youtube tìm hoạt hình`), hub gửi 5 video kèm kênh và thời lượng; bấm nút
  trong Telegram hoặc nhắn "chọn 2" để phát. Phát nhầm thì bấm **Chọn video khác**.
  Câu nói về file, code, lỗi hay localhost vẫn đi tới agent như cũ. Qua Telegram (cả tin nhắn thoại) thì trang mở trên
  máy tính ở nhà, hợp với bot chạy nền. Tên có sẵn: youtube, gmail, zalo, facebook, drive, maps, shopee, vnexpress…;
  thêm tên riêng bằng `HUB_OPEN_SITES`. YouTube phát trong [một tab Chrome của bạn](#việc-hằng-ngày). `HUB_YOUTUBE_KIDS=1`:
  yêu cầu cho bé mở YouTube Kids thay vì phát video đầu tiên. `HUB_OPEN=0` để tắt (máy chủ không màn hình).
- `/compress [ai] [giữ N]`: nén hội thoại dài. Các lượt cũ gộp thành **một bản tóm tắt** (câu hỏi, file, số liệu, việc còn dở),
  `N` lượt mới nhất giữ nguyên (mặc định `HUB_COMPRESS_KEEP=4`). Mặc định tóm tắt bằng code (0 request); `/compress ai`
  để model viết (1 request, lỗi thì quay về bản bằng code). Mọi agent đọc bản tóm tắt ở đầu lịch sử, nên các lượt cũ
  không bị "quên" như khi chỉ cắt cửa sổ; checkpoint trên đĩa cũng nhỏ lại. Lịch sử đầy đủ vẫn còn cho `/recall`.
  Có ở CLI, Telegram và VS Code (mỗi khung chat nén riêng).
- `/review [đường dẫn]`: review các thay đổi chưa commit của project đang chọn (1 request). `/review pr <số> [gửi]`: review một pull request GitHub, `gửi` để đăng góp ý lên PR. Xem [Tiện ích](#tiện-ích).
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

## Telegram Bot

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

### Mã PIN và khoá bot

Ai cầm được điện thoại (hoặc tài khoản Telegram) của bạn thì cũng ra lệnh được cho máy tính. Đặt mã PIN để việc quan
trọng phải nhập mã ([guard.py](src/hub/guard.py)):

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

### Chạy nền, tự bật khi mở máy

Không muốn giữ terminal? Cho bot chạy nền ([service.py](src/hub/interfaces/telegram/service.py)). Bot chạy ẩn, không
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
- **Gửi link:** tin nhắn có `https://…` được tóm tắt theo trang đó, hoặc trả lời câu hỏi kèm theo link (1 request). Link YouTube, GitHub, X, Reddit, Stack Overflow, bài báo PubMed/PMC được đọc qua dữ liệu công khai của trang (xem [Research Agent](#research-agent)).
- **Gửi ảnh:** gửi ảnh thường (photo) hoặc gửi ảnh dạng file (giữ nguyên chất lượng). Caption là câu hỏi; không có caption thì bot mô tả ảnh (1 request). Caption `/code …`, `/qa …`, `/research …`: Gemini chép nội dung ảnh thành chữ rồi agent đó xử lý (+1 request), ví dụ chụp traceback rồi caption `/code sửa lỗi này`. Hỏi tiếp bằng `/doc <câu hỏi>`. Chữ trong ảnh không được che; tắt bằng `HUB_IMAGES=false`.
- **Gửi file:** PDF, DOCX hoặc file văn bản/code (cần extra `docs` cho PDF/DOCX). Caption là câu hỏi; không có caption thì bot tóm tắt. Hỏi tiếp bằng `/doc <câu hỏi>`, xoá file đã tải bằng `/doc clear`. File `.xlsx`/`.csv` đi vào [Data Agent](#data-agent).
- **Gửi video:** video thường, video tròn, GIF hoặc video gửi dạng file, tới 20 MB (Telegram không cho bot tải lớn hơn). Chú thích là câu hỏi; không có chú thích thì bot tóm tắt (1 request). Hỏi tiếp: "video đó có nói về giá không". Xem [Xem video](#xem-video).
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

## VS Code

Extension trong `vscode-extension/` đưa hub vào VS Code: khung chat ở thanh bên trái, tự gửi kèm file đang mở và đoạn đang chọn. Khi Code Agent đề xuất sửa file, mỗi file mở trong **trình diff của VS Code** (trái: file trên đĩa, phải: bản đề xuất). Bấm **Duyệt và ghi** hoặc **Huỷ** trong khung chat hoặc trên thông báo. Chưa có gì được ghi trước khi bạn duyệt.

**Cài đặt:** xem [Bước 5 của phần Cài đặt](#bước-5-cài-extension-vs-code-build-cả-extension-lẫn-webview) (build extension và webview, cài `.vsix`, đặt `agentHub.pythonPath` và `agentHub.hubDir`).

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

## MCP server: dùng Agent Hub từ Claude Code, Claude Desktop, Cursor…

`hub-mcp` chạy Agent Hub như một MCP server (stdio). Công cụ AI khác gọi được các agent của bạn, và mọi request Gemini vẫn đi qua cùng gateway (che dữ liệu, giới hạn tốc độ, egress log).

| Tool | Làm gì | Request Gemini |
|---|---|---|
| `research(query, deep=false)` | Research có nguồn: trả lời câu hỏi, tổng hợp tin, kiểm chứng | 1–4 (`deep` ≤6) |
| `ask_project(question, project_path)` | Hỏi về code của một dự án (QA Agent) | 1 |
| `search_code(query, project_path, max_results=30)` | Tìm trong dự án: khớp nguyên văn, rồi code liên quan theo nghĩa (hiểu tiếng Việt) | 0 |
| `project_context(project_path, mode="map")` | Bản đồ dự án `map`/`balanced`/`full`, trả về dạng chữ (không ghi file) | 0 |
| `ask_document(path, question="")` | Hỏi file PDF/DOCX/văn bản/code hoặc ảnh | 1 |
| `review_changes(project_path)` | Review thay đổi chưa commit | 1 |

- `project_path` phải là đường dẫn tuyệt đối nằm trong một thư mục được phép (`HUB_WORKSPACE_ROOTS` hoặc đã cho phép bằng `/allow`; client MCP không tự cấp quyền được); file bí mật và `.hubignore` không bao giờ được đọc.
- **Không** có tool nào ghi vào dự án. Code Agent không được đưa ra MCP vì nó cần bước duyệt patch của con người.
- Mỗi lần gọi chạy trong thread riêng trong bộ nhớ. Nếu agent cần hỏi lại (ví dụ chọn dự án), câu hỏi được trả về dạng chữ để bạn gọi lại rõ hơn.

Cài và đăng ký với Claude Code (dùng python của môi trường conda để server đọc đúng `.env` của Agent Hub):

```powershell
conda activate agent-hub
pip install -e ".[mcp]"
claude mcp add agent-hub -- "$((Get-Command python).Source)" -m hub.mcp_server   # ghi đường dẫn đầy đủ của python trong env
```

Với Claude Desktop/Cursor, thêm vào cấu hình MCP (`command` là python.exe của env `agent-hub`, `cwd` là thư mục agent-hub để đọc `.env`):

```json
{ "mcpServers": { "agent-hub": { "command": "C:/…/envs/agent-hub/python.exe", "args": ["-m", "hub.mcp_server"], "cwd": "D:/…/agent-hub" } } }
```

## Đánh giá Code Agent (`hub-eval`)

Test trong `tests/` kiểm tra code đúng; `hub-eval` đo **agent làm việc tốt đến đâu và tốn bao nhiêu** với model thật.

- `benchmarks/code_tasks.json`: 6 dự án nhỏ + yêu cầu (thêm hàm, sửa test fail mà không nêu tên file, đăng ký vào factory, đổi tên khắp dự án, thêm cấu hình, sửa lỗi từ traceback).
- `benchmarks/code_tasks_hard.json` (`--hard`): 5 task khó, dự án lớn hơn ngân sách context mặc định: lỗi nằm sâu trong dự án lớn, tính năng phải sửa 4 file, lỗi chỉ lộ ra khi chạy test, module cũ trùng tên hàm (bẫy), đổi khoá cấu hình ở 8 nơi. Sinh bằng `python benchmarks/build_hard_tasks.py`.
- Mỗi task chạy Code Agent ở `approval_mode=auto` trong thư mục tạm, rồi thêm **test ẩn** agent không thấy và chạy pytest. Chỉ pass khi test ẩn pass.
- Ghi lại: pass/fail, số request, token, tool calls, số lệnh công cụ của vòng gọi tool, thời gian. Kết quả JSONL trong `benchmarks/results/` (không commit).

```powershell
hub-eval --check-tasks                    # kiểm tra bộ task (0 request)
hub-eval                                  # chạy tất cả (~6–20 request)
hub-eval --set explore_rounds=0           # so sánh: tắt vòng gọi tool
hub-eval --hard                           # bộ task khó (dùng để đo vòng gọi tool)
hub-eval --only fix-failing-test-unnamed-file --repeat 3
```

Mỗi lần chạy tốn request thật của bạn; dùng `--only` khi chỉ cần đo một thay đổi.

### Đo cả hub bằng 30 việc thật (`hub-eval real`)

Bộ trên chỉ đo Code Agent với yêu cầu viết gọn gàng. `hub-eval real` đo **cả hub** bằng câu thật của người dùng (viết tắt, không dấu, đổi ý, hỏi nối), đi đúng đường của Telegram: hiểu câu → chọn việc → làm → xin duyệt (máy trả lời "đồng ý").

- 30 bài trong `benchmarks/real/tasks.py`: 16 bài code, 7 bài điều khiển máy, 3 bài trò chuyện, 4 bài tra cứu.
- **Code chấm, không nhờ model chấm**: chơi thử game, bấm nút trên trang, chạy chương trình, xem máy tính đã được bảo làm gì.
- **12 bài giữ riêng**: báo cáo chỉ cho biết đạt bao nhiêu bài, không nói bài nào hay vì sao. Đừng sửa hub theo các bài này: con số đó cho biết hub có khôn lên thật hay chỉ thuộc bài.
- An toàn: "máy tính" trong bài đo là giả, chỉ ghi lại lệnh (`fake_pc.py`), không đụng tới máy, Chrome hay dữ liệu của bạn. Code AI viết chỉ chạy trong Docker; không có Docker thì không đo.
- Mỗi lần đo đủ 30 bài được ghi một dòng vào `benchmarks/real/scores.jsonl` (có commit) và so với lần trước.

```powershell
hub-eval real                             # đo đủ 30 bài (vài chục request, khoảng 10 phút)
hub-eval real --resume                    # hết lượt model giữa chừng: hôm sau đo tiếp
hub-eval real --group pc                  # chỉ một nhóm: code, chat, pc, research (không ghi điểm)
hub-eval real --only am-luong --repeat 3
hub-eval real --history                   # điểm các lần trước (0 request)
hub-eval real --check-tasks               # kiểm tra chính các bài đo (0 request)
```

Model miễn phí mỗi lần trả lời một khác: chênh 1–2 bài giữa hai lần đo chưa nói lên điều gì; dùng `--repeat 3` khi cần chắc.

### Chấm hub theo 44 bài, thang 100 (`hub-eval 44`)

Trả lời câu hỏi "hub đã là một agent thật chưa, còn thiếu gì". 44 bài chia 6 nhóm: file và máy tính (15 điểm), lập trình (20), nghiên cứu (15), nhiều agent phối hợp (20), tự động hoá (10), tự chủ và tin cậy (20).

- Mỗi bài 0–3 điểm, cộng từ các mốc do **code** kiểm tra trên kết quả thật: file có đúng nội dung không, chạy thử chương trình, mở trang bằng trình duyệt ẩn, gọi thử API, đối chiếu giá với trang của hãng. Báo cáo nói rõ thiếu mốc nào.
- Việc hub chưa làm được (đọc email) vẫn nằm trong thang điểm, nên điểm không bị đẹp lên.
- 1 bài không đo tự động được thì chấm tay với điểm cố định và lý do (`BY_HAND` trong `benchmarks/list44/tasks.py`).
- Cùng lớp an toàn với `hub-eval real`: máy tính giả, code AI viết chỉ chạy trong Docker.

```powershell
hub-eval 44                               # đo đủ (khoảng 50–80 request); ghi vào benchmarks/list44/scores.jsonl
hub-eval 44 --resume                      # hết lượt model giữa chừng: đo tiếp
hub-eval 44 --only gia-api,sua-bug        # vài cuộc trò chuyện (không ghi điểm)
hub-eval 44 --history                     # điểm các lần trước (0 request)
hub-eval 44 --check-tasks                 # kiểm tra chính các bài đo (0 request)
```

## Code Agent

Code Agent thao tác trực tiếp trên source code của một dự án theo yêu cầu bằng ngôn ngữ tự nhiên. Nguyên tắc: **Python xử lý tối đa, Gemini chỉ suy luận phần cần thiết.**

| Python đảm nhiệm | Gemini đảm nhiệm |
|---|---|
| Xác định project root, duyệt thư mục, tìm file | Hiểu yêu cầu |
| Đọc code, lọc file không liên quan, giới hạn context | Chọn file cần đọc thêm |
| Kiểm tra đường dẫn, secret, file được phép sửa | Lập kế hoạch, đề xuất chỉnh sửa |
| Áp dụng chỉnh sửa, sinh unified diff, backup, hoàn tác | Rà soát việc còn thiếu sau mỗi vòng |
| Chạy kiểm tra theo allowlist, phát hiện lỗi từ output | Phân tích lỗi khi cần sửa lại |

### Cách dùng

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

### Việc lớn: lập kế hoạch (`/code plan`)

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

### Tạo dự án mới

```text
code cho tôi dự án trò chơi con rắn đơn giản tạo thư mục ở desktop đi
/code tạo dự án mới tên todo-api tại D:\Projects
```

- Python nhận ra yêu cầu tạo dự án mới (không tốn request): có động từ tạo/code/viết/làm đi với dự án/app/game/trò chơi/website…, và câu không nhắc dự án có sẵn, file hay "dự án này".
- Nơi tạo: "ở desktop" là thư mục Desktop thật của Windows (kể cả khi nằm trong OneDrive), hoặc đường dẫn bạn ghi trong câu. Không nói nơi tạo thì agent hỏi (Desktop, workspace, hoặc gõ đường dẫn).
- Tên thư mục lấy từ "tên …" hoặc từ mô tả, bỏ dấu ("trò chơi con rắn" thành `tro-choi-con-ran`). Đã có thư mục cùng tên và có file thì thêm `-2`, `-3`… Không bao giờ ghi đè.
- Thư mục **chỉ được tạo khi bạn duyệt**; trang duyệt ghi rõ `📁 Tạo dự án MỚI tại: …`. Không tạo trong thư mục hệ thống (Windows, Program Files, AppData\Roaming…) hay trong repo agent-hub.
- Sau khi tạo, thư mục được thêm vào workspace (`<HUB_DATA_DIR>/workspaces.json`) và thành dự án đang chọn, nên câu tiếp theo như "thêm điểm số vào game" sửa đúng dự án đó. `/undo` xoá file đã tạo, rồi xoá cả thư mục nếu nó trống.

### Chạy lệnh (cài thư viện, chạy thử)

Model ghi các lệnh cần chạy sau khi sửa vào `commands`; Python phân loại từng lệnh, không qua shell:

| Loại | Lệnh | Cách chạy |
|---|---|---|
| Tự chạy: chạy thử | `python main.py`, `python -m <module của dự án>`, `node app.js`, `go run .`, `cargo run`, `dotnet run` | Chạy thử vài giây (Go 40s, Rust 120s, .NET 60s vì lần đầu phải biên dịch), không có cửa sổ, không có bàn phím (`SDL_VIDEODRIVER=dummy`). Chương trình vẫn chạy khi hết giờ mà không lỗi (game, server) được tính là chạy được. |
| Tự chạy: kiểm tra | `python -m pytest …`, `npx tsc --noEmit`, `npx eslint …`, `npx vitest run`/`jest` (chỉ khi đã có trong `node_modules`), `npm test`, `npm run build/lint/test/typecheck` (script có trong `package.json`, không phải `--watch`), `node --check`, `go build/vet/test`, `cargo check/build/test/clippy`, `dotnet build/test` | Như kiểm tra sau khi sửa; lỗi được đưa lại cho agent. |
| Hỏi trước | Cài đặt: `python -m venv .venv`, `pip install …` (luôn vào `.venv` của dự án, không bao giờ vào Python của hub), `npm/pnpm/yarn/bun install`, `go get`/`go mod tidy`, `cargo add`, `dotnet restore`. Script khác (`npm start`, `npm run dev`), `npx` một package chưa cài (sẽ tải về), `mvn`, `gradle`, `make`, `docker`, `git init`, và **mọi chương trình lạ khác**. Lệnh kiểm tra mà có sửa file hoặc gọi chương trình khác cũng phải hỏi: `eslint --fix`, `prettier --write`, `jest -u`, `tsc` không có `--noEmit`, script npm có chứa những thứ đó, `go run …@latest`, `go vet -vettool`, `cargo --config` ([effects.py](src/hub/agents/code/effects.py)) | Hiện câu hỏi `⚙️ Agent muốn chạy lệnh`, mỗi lệnh một số kèm lý do. Trả lời `y` = cho phép tất cả, `n` = bỏ qua, hoặc số (vd `1 3`) = chỉ cho phép các lệnh đó. Nút **Cho phép / Bỏ qua** trên Telegram/VS Code. |
| Chặn | `&&`, `\|`, `;`, `>`, đường dẫn tuyệt đối (cả sau `=`), URL, `..`, code inline (`python -c`, `node -e`), shell (`cmd`, `powershell`, `bash`), xoá file (`rm`, `del`), công cụ hệ thống/mạng (`curl`, `ssh`, `reg`, `taskkill`…), git ngoài `init` | Báo lý do trong báo cáo. Git dùng `/git`. |

- Có `pip install` mà dự án chưa có `.venv` thì Python tự thêm `python -m venv .venv` phía trước.
- Chạy thử lỗi (traceback) thì output được gửi lại để agent tự sửa, như khi kiểm tra thất bại. Thiếu thư viện vì bạn bỏ qua lệnh cài thì báo "bỏ qua", không tính là lỗi code.
- Trong vòng gọi công cụ, model cũng có thể dùng `run` để chạy thử chương trình hoặc lệnh kiểm tra (loại tự chạy) và xem lỗi trước khi sửa.
- Báo cáo liệt kê từng lệnh (✓/✗/–, thời gian) và cách chạy: `cd <thư mục>` rồi lệnh chạy.

### Chạy lệnh trong Docker (tuỳ chọn)

Mặc định lệnh chạy thẳng trên máy như trên. Máy có Docker thì có thể cho lệnh của **Code Agent và Run Agent** chạy
trong container dùng xong bỏ:

```dotenv
HUB_SANDBOX=docker   # off (mặc định) | docker | auto (Docker khi có, không thì chạy trên máy, không báo) | host
```

**Code AI viết mà bạn chưa duyệt** (bản nháp chạy thử, script tái hiện lỗi, bản tự sửa không hỏi lại, các bước của
`/code plan`) đi qua một cửa riêng, [gate.py](src/hub/agents/code/gate.py):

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

### Tra web khi đang sửa

Trong vòng gọi công cụ, model có thêm `research(câu hỏi)` khi cần kiến thức **ngoài dự án**: API của một thư viện, thay đổi giữa các phiên bản, ý nghĩa một thông báo lỗi lạ.

- Chạy Research Agent ở chế độ gọn: kế hoạch bằng Python, một bước đọc, ít trang hơn. **Tối đa 2 request** mỗi lần, được tính vào `max_llm_calls` của tác vụ; tối đa 1 lần mỗi lượt đề xuất. Không đủ ngân sách request thì bị từ chối, và model làm tiếp với những gì đã biết.
- Câu trả lời có trích dẫn kèm link quay về cho model như kết quả công cụ (là dữ liệu, không phải chỉ dẫn).
- **Chỉ câu hỏi rời máy**, không có code. Câu hỏi dài quá 200 ký tự, hoặc chứa thứ lớp che dữ liệu sẽ che (key, email, đường dẫn/tên riêng trong `HUB_REDACT_TERMS`…), bị từ chối: công cụ tìm kiếm không đi qua gateway LLM.
- Tắt: `/code config web_research false`.

### Loại chỉnh sửa

- `modify`: thay một đoạn có sẵn (đoạn neo phải duy nhất; nếu chỉ lệch thụt lề/khoảng trắng và vẫn duy nhất thì agent tự khớp lại).
- `create`: tạo file mới (không ghi đè file có sẵn).
- `append`: thêm vào cuối file; với file Python có `if __name__ == "__main__"`, code mới được chèn trước khối đó. Các `import` trùng với file được tự bỏ.
- Không xoá file, không sửa notebook `.ipynb`, không thao tác git ghi (commit/checkout/reset...; dùng [`/git`](#git-agent) có bước duyệt). Cài package chỉ qua lệnh được bạn cho phép (xem trên).

### Kiểm tra sau khi sửa

Chỉ chạy công cụ mà dự án thực sự dùng, qua allowlist:

- `python -m compileall` cho các file `.py` đã đổi.
- `ruff check` nếu có `ruff.toml`, `.ruff.toml` hoặc `[tool.ruff]`.
- `pytest -q -x` nếu dự án có `tests/`, `pytest.ini` hoặc `[tool.pytest]`; nếu không, chạy riêng các file test mà agent vừa viết.
- JS/TS: `tsc --noEmit` nếu có `tsconfig.json` và TypeScript trong `node_modules`; không có thì `node --check` từng file `.js` vừa sửa (bỏ qua file ESM mà Node sẽ đọc sai); `eslint` trên file vừa sửa nếu dự án có cấu hình ESLint; `npm test` nếu có script test thật (không phải mẫu mặc định, không `--watch`).
- Go: `go vet ./...` (biên dịch cả dự án) và `go test ./...` khi có file `_test.go`. Rust: `cargo check --all-targets`. C#: `dotnet build`.
- Công cụ chưa cài thì không chạy; không bao giờ tải gói về (không `npx` tải từ mạng). Môi trường kiểm tra có `CI=1` để test runner không vào chế độ watch.
- **Trang web** ([page_check.py](src/hub/agents/code/page_check.py), 0 request): patch đổi file `.html`/`.js`/`.css` thì trang được mở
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

### Bảo mật

- Không đọc hoặc ghi `.env`, credentials, khoá riêng, các file bí mật, và file khớp `HUB_PRIVATE_GLOBS`/`.hubignore`. Nội dung các file này không bao giờ được gửi cho Gemini (`.env.example` được phép).
- Secret viết cứng trong code được che thành placeholder trước khi gửi. Patch còn chứa placeholder bị từ chối.
- Không sửa `.git`, `.venv`, `node_modules`... và không đi ra ngoài project root (chặn `..`, đường dẫn tuyệt đối, symlink, tên thiết bị Windows).
- Không tự sửa các file bảo vệ của chính Code Agent (`src/hub/agents/code/*`), lớp bảo mật (`src/hub/privacy.py`) và gateway (`src/hub/model_router.py`).
- Chỉ chạy lệnh trong allowlist; lệnh cài đặt phải được bạn cho phép từng lần; Gemini không thực thi shell tuỳ ý.
- Patch được kiểm tra hash trước khi áp dụng: file đổi giữa lúc đề xuất và áp dụng thì bị từ chối. Ghi file theo kiểu tất cả hoặc không gì (hoàn tác nếu lỗi), bản gốc được backup tại `<HUB_DATA_DIR>/code-agent/backups/<thời gian>/` cùng một manifest (file nào được sửa/tạo, hash sau khi ghi).
- `/undo` hoàn tác một lần áp dụng (cùng các lần tự sửa lỗi đi kèm): khôi phục file đã sửa, xoá file đã tạo. Nếu bạn đã sửa tay file đó sau lần áp dụng, lệnh từ chối và liệt kê xung đột (`/undo force <id>` để vẫn hoàn tác). Trạng thái trước khi hoàn tác được lưu lại trong `.hub-before-undo/` của backup đó. Xem [Tiện ích](#tiện-ích).
- Chế độ `auto` không bỏ qua bất kỳ giới hạn bảo mật nào ở trên.

### Cấu hình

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
- **Tìm lỗi trước khi sửa** ([diagnose.py](src/hub/agents/code/diagnose.py)): câu như "kiểm tra xem game bị lỗi gì", "tại sao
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
  - **Chơi thử game bằng phím giả** ([game_probe.py](src/hub/agents/code/game_probe.py), 0 request): game pygame chạy trên
    màn hình ảo, Python bấm phím hợp với mô tả (sang phải, lên, cách…) rồi ở mỗi khung hình (tối đa 2 lần/giây) ghi lại
    các biến của vòng lặp game (điểm, vị trí rắn, hướng, `game_over`…) và chụp ảnh. Model đọc các biến này như một bảng
    theo thời gian để thấy chỗ sai; ảnh chụp có trong báo cáo (Telegram gửi kèm ảnh). Model cũng tự gọi được công cụ
    `play` với phím và thời điểm nó chọn (vd `RIGHT@0.5 DOWN@2`) để thử lại. Game có menu thì Python tự bấm Enter/Space để vào chơi.
  - **Điều kiện không thể đúng** (0 request): trong lúc chơi thử, Python theo dõi từng câu `if` của game và chỉ ra câu không bao giờ
    đúng được, kèm con số: "`x == foodx`: x chia 20 dư 10, foodx chia 20 dư 0, hai giá trị lệch nhau". Sau khi sửa, game được chơi
    lại; điều kiện đó vẫn không thể đúng thì bản nháp bị trả về cho agent sửa tiếp, bạn không phải duyệt bản sai.
  - **Tái hiện lỗi trước khi sửa** ([repro.py](src/hub/agents/code/repro.py), 1 request): model viết code gọi thẳng code của
    dự án và `assert` hành vi đúng. Python chạy nó: fail ở assertion nghĩa là đã tái hiện được lỗi; phần tái hiện đi kèm khi
    đề xuất sửa và **phải chạy qua sau khi sửa** (nằm trong các kiểm tra chạy lại). Chạy qua hoặc hỏng thì model được báo
    là chưa tái hiện được. Muốn giữ làm test hồi quy, model thêm nó vào patch (bạn duyệt như mọi file khác).
    - Chỉ chạy khi có [sandbox Docker](#chạy-lệnh-trong-docker-tuỳ-chọn), vì đây là code bạn chưa đọc; không có thì bỏ qua bước này.
    - Python: một script trong thư mục dữ liệu của hub, không ghi vào dự án.
    - JS/TS, Go, Rust: một file test theo framework của dự án (vitest, jest, `node --test`, `go test`, `cargo test`), chạy
      trong **bản sao tạm** của dự án nên file của bạn không bị đụng.
    - Tắt bằng `/code config repro_first false`.

### Công cụ lấy bằng chứng của Code Agent

Model tự gọi các công cụ này trong vòng tìm hiểu (0 request mỗi lần chạy, chỉ tốn lượt của model):

| Công cụ | Làm gì |
|---|---|
| `refs` | Nơi định nghĩa và **mọi chỗ dùng** một hàm/class/biến, mọi ngôn ngữ phổ biến ([symbols.py](src/hub/agents/code/symbols.py)). Sau khi sửa, Python cũng báo tên bị xoá/đổi mà file JS/TS/Go/Rust/C# khác vẫn dùng. |
| `trace` | **Xem giá trị biến** tại một dòng mỗi lần dòng đó chạy khi chạy test/chương trình ([trace.py](src/hub/agents/code/trace.py)). Python: `sys.settrace`, không sửa file nào; biểu thức được kiểm tra trước (chỉ tên biến, thuộc tính, chỉ số, phép tính, `len/min/max…`). JS/TS, Go, Rust, C#, Java, Kotlin: chèn dòng in tạm vào bản sao dự án. "Dòng không chạy lần nào" cũng là bằng chứng. |
| `run_tests`, `run` | Chạy test / chạy thử chương trình có sẵn. |
| `play` | Chơi thử game pygame bằng phím giả, ghi biến theo thời gian. |
| `browse` | Mở web app của dự án trong Chromium ẩn: lỗi console, request hỏng, bấm thử nút, ảnh chụp ([webcheck.py](src/hub/agents/code/webcheck.py)). URL `localhost` (app bạn đang chạy) hoặc file `.html` của dự án (Python tự phục vụ thư mục dự án ở 127.0.0.1, file bí mật và file ẩn trả 404). Cần Playwright. |
| `research` | Tra web (tài liệu, thông báo lỗi lạ), 1-2 request. |

Server JS/Go/Rust (express/fastify/koa, `net/http`/gin/echo/fiber, axum/actix/rocket) cũng được tự chạy thử vài giây sau
khi sửa và khi tìm lỗi, như game/server Python ([commands.py](src/hub/agents/code/commands.py)). CLI và GUI không tự chạy
(có thể ghi file hoặc cần màn hình). Cổng đang bận thì bỏ qua, không tính là lỗi.

### Hiểu câu nối tiếp và lời than phiền

([followup.py](src/hub/agents/code/followup.py), 0 request)

- **Nhớ việc vừa làm:** "vẫn chưa được", "à nhầm, 8% thôi", "bỏ cái đó đi" được đọc cùng vài lượt chat trước và **diff của lần sửa gần
  nhất** trong dự án (24 giờ). "Vẫn chưa được" nghĩa là lần sửa trước không trúng: model phải tìm nguyên nhân khác. Lần sửa đã `/undo` thì
  được ghi rõ là đã hoàn tác.
- **Than phiền là việc cần làm:** "không bấm được", "ra sai vậy", "mở lên là tắt liền", "chua duoc" (có dấu hay không) ngay sau khi sửa code,
  hoặc trong phiên của một dự án, đi thẳng tới Code Agent, không tốn request hỏi Chat. Agent bắt đầu từ bằng chứng: chạy chương trình, mở trang, chơi thử game.
- **Bước tiếp theo:** "ừ sửa đi", "thêm nút đổi màu nền", "cho nó chạy nhanh hơn chút" sau một câu trả lời về code cũng vào thẳng Code Agent.
  "chạy thử xem" thì chạy chương trình của dự án, hoặc mở trang web của nó (agent `/run`); "code này chạy sao" thì trả lời lệnh cần gõ.
  "Ừ sửa đi" khi việc đó đã xong ở lượt trước thì agent nói là đã xong, không bày thêm việc.
- **Dự án nhỏ** (tối đa 20 file mã nguồn, vừa context) được gửi trọn ngay lần gọi đầu, khỏi tốn một lượt đọc file.

### Cách Code Agent sửa: bản nháp, nhật ký, đổi model

- **Chạy thử bản nháp trước khi hỏi bạn** ([shadow.py](src/hub/agents/code/shadow.py)): patch được áp dụng vào một **bản sao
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

### Mã nguồn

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

## Research Agent

Research chạy như một người tra cứu: **lập kế hoạch → tìm → đọc & ghi chú → (tìm tiếp phần còn thiếu / mở link trong trang) → trả lời có trích dẫn**. Vòng lặp và ngân sách là Python; Gemini chỉ lập kế hoạch, đọc và viết câu trả lời.

- **Ba loại yêu cầu** (`intent`), Python tự nhận ra:
  - `answer`: mọi câu hỏi không phải tin tức, như so sánh, giá, thông số, cách làm, giải thích, tài liệu. Không giới hạn độ mới trừ khi câu có "hôm nay/tuần này/mới nhất…".
  - `digest`: tổng hợp tin ("tin AI hôm nay", "bản tin công nghệ"), mặc định 7 ngày gần nhất.
  - `verify`: kiểm chứng ("có thật không", "tin đồn", "fact check"), trả về **Kết luận** kèm nguồn.
- **Planner** (`HUB_RESEARCH_PLANNER=auto`):
  - Tin tức ngắn được **Python lập kế hoạch** (0 request), tìm theo chủ đề ("AI") chứ không theo vỏ câu ("tin … hôm nay").
  - Câu hỏi, kiểm chứng, câu hỏi tiếp và `deep` gọi Gemini để viết **câu hỏi độc lập** (hiểu được "thế còn giá của nó?" nhờ 4 lượt hội thoại gần nhất), 2–4 truy vấn (tiếng Anh cho chủ đề kỹ thuật), **từ khoá cả tiếng Việt và tiếng Anh**, domain ưu tiên và `recency_days`.
  - Domain chỉ để cộng điểm, **không chặn** nguồn khác. LLM lỗi hoặc hết quota thì dùng kế hoạch Python, research vẫn chạy.
  - Chat chuyển việc sang research (`handoff`) kèm `task` là câu hỏi đã viết lại đầy đủ.
- **Search** (gộp, dedup theo URL; một backend lỗi thì các backend khác vẫn chạy):
  - **Brave / Tavily**: có `BRAVE_API_KEY` / `TAVILY_API_KEY` thì tự dùng trước. **Nên đặt một trong hai**: DuckDuckGo (`ddgs`) hay trả link hỏng hoặc rỗng.
  - `ddgs` (web + news, vùng theo ngôn ngữ câu hỏi), **Wikipedia** và **Hacker News** (API miễn phí, chỉ cho câu hỏi; tắt bằng `HUB_RESEARCH_WIKI/HN=false`).
  - **Stack Overflow** (API miễn phí, không cần key, 300 lượt/ngày): chỉ cho câu hỏi lập trình và thông báo lỗi, kể cả hỏi bằng tiếng Việt (chỉ các từ kỹ thuật được gửi đi, vd `pydantic v2 dict`). Trang SO chặn bot (403) nên câu hỏi, câu trả lời được chấp nhận và các câu trả lời nhiều điểm nhất được đọc qua API. Tắt bằng `HUB_RESEARCH_SO=false`. Hữu ích khi DDGS trả rỗng (thường gặp với câu kỹ thuật) và cho công cụ `research` của Code Agent.
  - **GitHub** (không cần key): câu hỏi về framework, thư viện thì lấy danh sách repo nhiều sao nhất. Tắt bằng `HUB_RESEARCH_GITHUB=false`.
  - **PyPI và npm** (không cần key): câu hỏi nêu tên thư viện thì lấy địa chỉ tài liệu chính thức ở đó và đọc trước tiên. Chỉ tên thư viện được gửi đi. Tắt bằng `HUB_RESEARCH_PACKAGES=false`.
  - RSS báo Việt chỉ nhận bài trùng đủ từ khoá (1 từ với câu 1–2 từ, 2 từ với câu 3–4 từ, nửa số từ với câu dài hơn), để câu hỏi kỹ thuật không bị trả về tin không liên quan.
  - **Google News RSS** (`when:Nd` theo độ mới) và **RSS báo Việt**: dùng cho tin tức; câu hỏi chỉ dùng khi web có quá ít kết quả.
- **Yêu cầu về nguồn được giữ và được đếm bằng code** ([wishes.py](src/hub/agents/research/wishes.py)): «lấy nguồn chính thức» thì ưu tiên trang của chính hãng; «từ 10 website khác nhau» thì mỗi website một trang. Không đạt thì cuối câu trả lời có dòng ⚠️ nói rõ thiếu gì.
- **Lưu thành file**: thêm «rồi lưu ra file word» (hoặc excel, md, txt) vào câu hỏi; mặc định để trong Documents.
- **Lọc trước khi tải**: kết quả phải chứa từ chủ đề của chính câu hỏi, hoặc ≥2 từ khoá của planner. Một từ chung chung như "python" không đủ để kéo bài lạc đề vào.
- **Fetch**: chỉ HTTP(S), chặn localhost/IP nội bộ, giới hạn redirect, timeout, 2 MB/trang.
  - Trafilatura trích nội dung **giữ bảng** (markdown). **PDF** đọc bằng pypdf (≤15 MB, 60 trang). Lưu tới 150 link ra của mỗi trang để bước đọc chọn mở tiếp.
  - Playwright là fallback cho trang render JS và cho link Google News (chờ chuyển hướng tới bài gốc).
  - **Hỏi cách dùng một ứng dụng** ([howto.py](src/hub/agents/research/howto.py)): dán link kèm "chỉ tôi cách dùng", "cách thêm phụ đề". Trang có các bước thì trả lời ngay (1 request). Trang chỉ quảng cáo, chặn bot hoặc không có chữ thì hub tự mở trung tâm trợ giúp của ứng dụng, tìm bài viết, viết các bước kèm nguồn; vẫn thiếu thì Gemini xem 1-2 video YouTube hướng dẫn, dài tối đa 25 phút (tổng 1-4 request, khoảng 10-30 giây). Chỉ tên ứng dụng và câu hỏi được đem đi tìm, không gửi cả link. Không xem được phần sau đăng nhập.
  - **Trang khó đọc bằng HTML được đọc qua dữ liệu công khai của chính trang đó** ([collectors/sites.py](src/hub/agents/research/collectors/sites.py), 0 request, không cần key):

    | Trang | Đọc được gì |
    |---|---|
    | YouTube (`watch`, `youtu.be`, `shorts`) | Gemini [xem thẳng video](#xem-video). Không xem được (riêng tư, hết hạn mức) thì đọc tiêu đề, kênh, độ dài, ngày đăng, lượt xem, mô tả đầy đủ và nói rõ điều đó |
    | GitHub | Repo (mô tả, sao, ngôn ngữ, README), issue/PR kèm bình luận, file (`blob/…`). Hỏi về cấu trúc, kiến trúc, ưu nhược điểm thì đọc cây file và các file code chính (1 request, [repo.py](src/hub/agents/research/repo.py)) |
    | X / Twitter | Nội dung bài đăng, tác giả, ngày (qua oEmbed; trả lời cần đăng nhập) |
    | Reddit | Bài và bình luận nổi bật (qua `.json`); Reddit chặn nhiều mạng khi chưa đăng nhập, khi đó hub báo rõ |
    | Stack Overflow | Câu hỏi và các câu trả lời tốt nhất (qua API) |
    | Bài báo PubMed Central, PubMed, Europe PMC | Tiêu đề, tác giả, tạp chí, năm, tóm tắt; **toàn văn** nếu bài mở (open access), bỏ phần tài liệu tham khảo. Đọc qua API của Europe PMC vì trang PMC trả 403 cho chương trình. API này hay chậm (~20 giây cho toàn văn); khi nó treo, hub thử lại một lần, nếu vẫn không được thì dùng tóm tắt và không lưu cache bản thiếu đó |

    Nhiều video YouTube **không cho tải phụ đề** khi chưa đăng nhập: YouTube đòi một mã chống bot mà hub không lách. Khi đó Gemini tóm tắt dựa trên tiêu đề và mô tả, và câu trả lời nói rõ điều đó.
  - **Trang chống bot (CAPTCHA)**: chỉ coi là tường chặn khi trang ít chữ và có dấu hiệu rõ ("Verify you are human", Cloudflare…) hoặc chữ "captcha" ở tiêu đề/nội dung hiển thị. Trang chỉ nhúng script reCAPTCHA (YouTube, cửa hàng, form bình luận) vẫn đọc được. Trang nghi là tường chặn được mở thử một lần bằng Playwright (nếu đã cài): vẫn là tường chặn thì bỏ qua và ghi nhớ domain trong lượt đó. **Hub không giải hay vượt CAPTCHA.** Wikipedia được tải bằng User-Agent bot trung thực.
  - Đọc link lỗi thì hub báo bằng một câu tiếng Việt kèm cách xử lý (vd "trang bắt xác minh chống bot… copy nội dung rồi dán vào đây", "giới hạn truy cập, thử lại sau vài phút"), không còn mã lỗi tiếng Anh.
  - Tối đa 30k ký tự/trang (`HUB_RESEARCH_CONTENT_CHARS`).
- **Bước đọc** (Gemini, 1 request/vòng; câu hỏi thường ≤2 vòng, kiểm chứng 1, tin tức 0; `deep`: 4/3/2):
  - Đọc các trang mới (câu mở đầu + câu khớp từ khoá + dòng bảng) và **ghi chú sự kiện kèm số trang**.
  - Đánh giá **đã đủ để trả lời chưa** (cần ghi chú từ ≥2 trang), **còn thiếu gì**, đề xuất ≤2 truy vấn mới và ≤3 link trong trang cần mở (docs, bảng giá, PDF, nguồn gốc).
  - Lỗi bước đọc thì pipeline quay về luật dừng Python, research vẫn chạy.
- **Ranking**: relevance, độ mới, uy tín nguồn, xác nhận chéo, độ đầy đủ. Trọng số theo intent: câu hỏi không có mốc thời gian thì bỏ yếu tố độ mới. Trang chính chủ (tên miền chứa tên sản phẩm), docs, `.gov`, `.edu`, Wikipedia, GitHub, StackOverflow được cộng điểm uy tín.
- **Điều kiện dừng**: bước đọc báo đủ, hoặc sàn Python (`digest` ≥5 câu chuyện từ ≥2 domain; `verify` ≥2 nguồn độc lập; `answer` ≥3 trang từ ≥2 site) khi không còn việc dở, hoặc hết vòng/trang/thời gian.
- **Synthesis** (Gemini, 1 request):
  - Mọi loại yêu cầu đều có **câu trả lời trực tiếp có trích dẫn** `[n]`: câu hỏi được trả lời bằng markdown (bảng so sánh, các bước), kiểm chứng có "Kết luận:", tin tức có phần tổng quan.
  - Model nhận ghi chú của bước đọc cùng nội dung trang (câu hỏi 3,5k ký tự/trang, 42k tổng; tin tức 1,2k/16k; `deep` ×1,5).
  - **Không gửi URL cho model.** Mỗi trang được đánh số `[i]`, Python gắn lại URL thật và đánh số lại trích dẫn. Trang nào được trích dẫn đều có trong danh sách nguồn.
  - LLM lỗi thì trích **2 câu hoàn chỉnh** mỗi nguồn, không cắt giữa câu.
- **Report** (≤7000 ký tự): câu hỏi có "Trả lời" + "Nguồn"; tin tức có "Tổng quan" + "Tin chính". Cuối báo cáo: phần còn thiếu, trang không đọc được, số trang/vòng/ghi chú/link đã mở/lần gọi LLM, lý do dừng. Đặt `HUB_RESEARCH_DEBUG=true` để xem truy vấn, ghi chú và link từng vòng.
- **Cache mạng**: trang đã tải lưu 24 giờ, kết quả tìm kiếm 30 phút.
- **Trả lời ngắn, nguồn xem sau:** câu đầu là đáp án, độ dài theo lời bạn hỏi ("ngắn gọn" ~80 từ, thường ~130, "chi tiết" hoặc `deep` ~500). Nguồn chỉ hiện một dòng; bấm **📚 Xem thêm nguồn** hoặc gõ `/sources` để xem từng trang, link và số liệu tìm kiếm (0 request, giữ 30 lần gần nhất). `HUB_RESEARCH_DEBUG=true` hiện báo cáo đầy đủ như cũ.
- **Chế độ sâu** `/research deep <câu hỏi>` (hoặc `sâu <câu hỏi>`): luôn dùng kế hoạch Gemini, thêm 3 vòng, 10 trang, nhiều bước đọc hơn và ngân sách trả lời ×1,5.

Chi phí (request Gemini):

- Tin tức ngắn: **1** (chỉ tổng hợp), 0 nếu trúng cache.
- Câu hỏi: 3–4 (kế hoạch + 1–2 lần đọc + trả lời). Kiểm chứng: 3.
- `deep`: tối đa 6.
- `HUB_RESEARCH_LLM=false`: thuần Python (0 request), vẫn tìm, lọc, xếp hạng và trích câu từ nguồn, nhưng không có bước đọc và câu trả lời viết lại.

```env
HUB_RESEARCH_LLM=true
HUB_RESEARCH_PLANNER=auto
BRAVE_API_KEY=
TAVILY_API_KEY=
HUB_RESEARCH_SEARCH_BACKENDS=ddgs,rss,vnrss
HUB_RESEARCH_WIKI=true
HUB_RESEARCH_HN=true
HUB_RESEARCH_FETCH_CACHE_TTL=86400
HUB_RESEARCH_SEARCH_CACHE_TTL=1800
HUB_MODEL_RESEARCH=
HUB_RESEARCH_VN_FEEDS=https://vnexpress.net/rss/so-hoa.rss,https://thanhnien.vn/rss/cong-nghe.rss,https://vietnamnet.vn/rss/cong-nghe.rss
HUB_RESEARCH_MAX_SEARCH_ROUNDS=3
HUB_RESEARCH_PAGES_PER_ROUND=4
HUB_RESEARCH_MAX_PAGES=12
HUB_RESEARCH_RESULTS_PER_QUERY=12
HUB_RESEARCH_MIN_ITEMS=5
HUB_RESEARCH_MAX_PER_DOMAIN=2
HUB_RESEARCH_CONTENT_CHARS=30000
HUB_RESEARCH_REPORT_CHARS=7000
HUB_RESEARCH_DEEP_EXTRA_ROUNDS=3
HUB_RESEARCH_DEEP_EXTRA_PAGES=10
HUB_RESEARCH_DEADLINE_SECONDS=90
HUB_RESEARCH_DEBUG=false
```

**Tóm tắt link:** câu có `https://…` (không có `deep`) không chạy tìm kiếm mà tải đúng trang đó (cùng lớp chặn localhost/IP nội bộ và cache 24 giờ), giữ câu mở đầu và các câu khớp câu hỏi (`HUB_LINK_CHARS`, mặc định 12000 ký tự; PDF cũng đọc được), rồi gọi Gemini **1 lần**. Gemini chỉ thấy domain, không thấy URL. LLM tắt hoặc lỗi thì trả về các câu đầu của bài.

`benchmarks/README.md` mô tả cách tạo bộ nhãn tay để đánh giá chất lượng báo cáo (độ liên quan, trùng lặp, độ phủ nguồn).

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

- Phân loại giống [lệnh của Code Agent](#chạy-lệnh-cài-thư-viện-chạy-thử): kiểm tra/test/chạy file trong project chạy ngay; cài đặt, `npm start`, `npx` gói chưa cài, `make`/`mvn`/`gradle` và lệnh lạ chờ bạn trả lời `y` (hoặc số thứ tự từng lệnh); shell, xoá file, công cụ hệ thống/mạng, `&& | ; >`, đường dẫn tuyệt đối và git ngoài `init` bị chặn. Cài Python luôn vào `.venv` của project (chưa có thì hỏi tạo trước), không cài vào môi trường của hub.
- Chương trình thường được chạy tới hết thời gian `command_timeout` (cấu hình Code Agent, mặc định 300 giây). Chương trình có cửa sổ (pygame, tkinter…) hoặc server chỉ được khởi động thử vài giây không màn hình, vì hub không hiển thị được cửa sổ: tự mở trong terminal để dùng.
- Không có bàn phím: chương trình hỏi `input()` được báo là "chờ nhập từ bàn phím". Biến môi trường chứa KEY/TOKEN/SECRET/PASSWORD không được truyền cho lệnh.
- Báo cáo hiển thị 40 dòng cuối output của từng lệnh. Một bước cài đặt lỗi thì các lệnh sau không chạy.
- Có Docker: đặt `HUB_SANDBOX=docker` để lệnh chạy trong container (xem [Chạy lệnh trong Docker](#chạy-lệnh-trong-docker-tuỳ-chọn)); không có Docker thì chạy trên máy như cũ.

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

## Việc hằng ngày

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

#### Script theo lịch, canh GitHub, canh chương trình chạy nền

- **Script theo lịch:** nói tên file (hub tìm trong Desktop, Documents, Downloads) hoặc đường dẫn đầy đủ. Nhận `.py` (dùng `.venv` cạnh file nếu có), `.ps1`, `.bat`, `.cmd`, `.js`, `.exe`, `.sh`. Chạy xong hub nhắn những dòng nó in ra; lỗi thì kèm nguyên nhân và cách sửa. Lịch dày hơn 4 tiếng một lần chỉ nhắn lần đầu và khi có thay đổi. Máy tắt đúng giờ đó thì chạy bù trong 6 tiếng. Mỗi lần chạy tối đa `HUB_SCRIPT_MINUTES` phút (30). Script không thấy API key trong `.env` của hub. Chỉ bạn đặt được lịch: AI không tự chọn file để chạy.
- **GitHub:** 30 phút hỏi API công khai một lần, không cần key, không tốn request model. Mặc định canh bản phát hành; nói "commit", "issue" hoặc "pull request" để canh thứ đó. Ban đêm không nhắn, sáng mới nhắn. Không xem được repo riêng tư.
- **Chương trình chạy nền** (python, node, java…): 20 giây xem một lần. Nó tắt, bị lỗi hoặc cổng không trả lời thì hub nhắn mã thoát, lỗi cuối trong file log và cách sửa. Chương trình chỉ in ra cửa sổ của nó thì hub không đọc được lỗi: bấm "Chạy lại" để hub chạy đúng lệnh cũ và giữ log. Lỗi quen được giải thích bằng code (0 request), lỗi lạ tốn 1 request. Chưa canh được container Docker và máy chủ khác.

Nhắc việc, hẹn giờ, `/alerts` và sao lưu hằng tuần chỉ báo về khi bot Telegram đang chạy hoặc khung chat VS Code đang mở (xem [chạy nền](#chạy-nền-tự-bật-khi-mở-máy)). Các lệnh điều khiển máy tắt bằng `HUB_PC=0`.

**Nói tự do cũng được.** Câu nào không khớp sẵn một lệnh thì chat tự chọn lệnh, chạy rồi trả lời theo kết quả thật (thường 1 request; thêm 1 khi cần đọc kết quả hoặc thử cách khác). Các giới hạn là code, model không đổi được ([act.py](src/hub/act.py)):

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

### Xem video

Gemini xem cả hình lẫn tiếng rồi tóm tắt hoặc trả lời, kèm mốc thời gian như `[2:05]` ([video.py](src/hub/video.py)). Mỗi lần hỏi tốn 1 request.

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

### Cho người làm YouTube

**Ngách còn làm được không** ([niche.py](src/hub/niche.py)): dán link kênh rồi hỏi "ngách kênh này còn làm tốt không", hoặc "ngách nấu ăn cho bé cạnh tranh không". Model đặt tên ngách và từ khoá; code tìm trên YouTube, mở tối đa 20 kênh, đếm mức lượt xem thường, đang lên hay xuống, bao lâu ra một video; model bỏ kênh khác loại rồi trả lời từ các số đó (2 request, 10-20 giây). Chỉ dán link kênh, không hỏi gì: xem kênh đó đang ra sao (0 request). Các kênh cùng ngách đã tìm được giữ 30 ngày, lần sau so lại cùng với kênh mới. Hub không biết thu nhập và lượng tìm kiếm.

**Kênh của bạn**: gửi link một lần kèm "đây là kênh của tôi", hub nhớ cho mọi cuộc trò chuyện (nằm trong `/memory`, bỏ được bằng một nút; nhóm Telegram không dùng). Sau đó cứ hỏi "kênh tôi sao ít view", "ngách của tôi thế nào", "xem kênh tôi". Code tự đếm xem kênh nhỏ cùng ngách có được xem không và kênh bạn đứng thứ mấy; model góp ý đề tài, tiêu đề.

**Video vượt trội** ([outliers.py](src/hub/outliers.py)): lượt xem của mỗi video được so với trung vị các video mới nhất của chính kênh đó, nên kênh nhỏ có một video nổ cũng được tìm thấy. Đọc trang công khai của YouTube, không cần key, 0 request.

- Một kênh: "kênh @tenkenh video nào vượt trội", "kênh chíp siêu năng video nào viral", hoặc `/viral <link kênh>`. Nhiều kênh: `/viral @kenh1 @kenh2`. Thêm chữ `shorts` để xem Shorts.
- Một chủ đề: "tìm video vượt trội ngách nấu ăn". Hub lấy tối đa 8 kênh từ kết quả tìm của YouTube, nên có thể lẫn kênh ngoài chủ đề; chỉ hiện video trong 1 năm gần đây.
- "vì sao video số 1 nhiều người xem": Gemini xem video đó rồi phân tích (1 request).
- Chỉ tính các video trên trang đầu của kênh (khoảng 30 video mới nhất); kênh dưới 6 video thì bỏ qua.

**Giữ chân người xem** ([retention.py](src/hub/retention.py)): YouTube Studio trên máy tính → chọn video → Số liệu phân tích → Mức độ tương tác → biểu đồ giữ chân người xem → nút tải xuống.

1. Gửi file đó (csv, xlsx hoặc zip) cho bot, kéo vào cửa sổ chat, hoặc để trong Downloads rồi nói "phân tích giữ chân" (0 request).
2. Dán link video công khai: Gemini xem các đoạn người xem bỏ đi và nói lúc đó video có gì (1 request). Video chưa công khai thì gửi file phụ đề `.srt`, hub ghép lời nói vào từng đoạn (0 request).

Studio ghi vị trí theo phần trăm, nên cần link, file `.srt` hoặc câu "dài 10:32" để đổi ra phút giây.

### Plugin và skill tự dùng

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

## Web Agent

`/web <việc>` làm việc trên trang web thay bạn: bấm nút, chọn mục, điền form. Ví dụ: `/web vào https://… đăng ký học thử cho bé An, số điện thoại …`. Cần `pip install -e ".[research-browser]"` rồi `playwright install chromium`.

- Mỗi request gồm nhiều thao tác (điền cả form một lần); một việc dùng tối đa `HUB_WEB_STEPS` request (mặc định 12).
- **Hỏi trước khi gửi:** gửi form (kể cả bằng link chạy như nút), đăng bài, xoá, đồng ý điều khoản đều hiện rõ những gì sắp gửi và chờ bạn duyệt. Ô nào model tự điền mà bạn không nói tới thì được đánh dấu.
- **Không bao giờ làm:** nhập mật khẩu, mã OTP, số thẻ; thanh toán, đặt hàng; vượt CAPTCHA. Gặp những thứ này, agent dừng và để bạn làm trong cửa sổ trình duyệt rồi đi tiếp.
- Các quy tắc trên là code ([policy.py](src/hub/agents/web/policy.py)), chữ trên trang web không thay đổi được.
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

## Tự học (`/hoc`)

Sau một việc khó, hoặc khi bạn sửa cách làm ("dài quá", "lần sau hỏi ngày trước rồi mới viết"), hub đợi cuộc trò chuyện nghỉ khoảng 3 phút rồi xem lại bằng
1 lượt gọi AI. Thấy điều đáng giữ thì viết thành một skill, báo bạn, kèm nút bỏ.

```text
/hoc                    những gì đã tự học, dùng mấy lần
/hoc ngay               học từ cuộc trò chuyện này
/hoc xem | bo | ghim <tên>
/hoc lay-lai <tên>      lấy lại skill đã cất
/hoc tat | bat
```

- Tối đa 4 lượt gọi AI mỗi ngày cho việc này (`HUB_LEARN_PER_DAY`, `0` = tắt). Không học trong nhóm Telegram và từ lịch tự chạy.
- Câu trả lời lấy từ web, file, ứng dụng không được đưa vào lúc học, nên một trang web không thể dạy hub điều gì.
- Skill không được chứa thông tin riêng, link bạn không đưa, hay cách bỏ bớt bước xin phép. Skill bạn tự viết chỉ được sửa khi bạn bấm đồng ý.
- Điều về bạn thì luôn hỏi trước khi nhớ. Skill đã bỏ thì không học lại.
- **Tự dọn:** skill tự học 30 ngày không dùng (`HUB_SKILL_DAYS`, `0` = không dọn) được cất sang `<HUB_DATA_DIR>/skills_away`, không xoá, có nút lấy lại. Skill bạn viết hoặc đã ghim thì giữ nguyên.

Ý tưởng của hai phần trên (xem lại sau khi làm xong, vòng lặp chọn công cụ, agent phụ, cất kỹ năng cũ) lấy từ
[Hermes Agent](https://github.com/NousResearch/hermes-agent) của Nous Research, giấy phép MIT. Code là của Agent Hub, không chép từ đó.

## PC Agent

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

## Mỗi dự án một phiên làm việc

Giống Claude Code: chọn thư mục dự án, rồi mọi câu bạn nhắn đều làm trên dự án đó. Mỗi dự án có hội thoại và bộ nhớ riêng; quay lại là làm tiếp chỗ cũ. Dùng ở Telegram và CLI (VS Code: dự án là thư mục đang mở).

```text
/project                        danh sách dự án (nút bấm); «Chọn thư mục khác» để duyệt ổ đĩa
/project pmt studio             chuyển sang dự án theo tên, số hoặc đường dẫn
/project đọc                    đọc dự án một lần và ghi nhớ (1 request)
/project nhớ <điều cần nhớ>      ghi vào .hub/project_memory.md của dự án · /project nhớ: xem đang nhớ gì
/new · /sessions                phiên mới trong dự án · mở lại phiên cũ
/project chung                  về chat chung, không gắn dự án
```

- Nói tự nhiên cũng được: "chuyển sang dự án agent hub", "đang ở dự án nào", "phiên mới", "thoát dự án".
- **Không lẫn dự án:** đang ở dự án A mà câu có nhắc tên dự án B thì hub vẫn làm ở A; nói rõ "dự án B" thì hub hỏi làm ở đâu; gõ đường dẫn của B thì chỉ lượt đó làm ở B. Dưới mỗi câu trả lời có dòng `📂 <dự án>`.
- **Câu hỏi đang chờ** (duyệt patch, chọn cách làm) ở lại phiên của nó; quay lại thì hub hiện lại câu hỏi kèm nút.
- **Quyền:** chọn một thư mục là cho phép agent đọc, và sửa khi bạn duyệt. Xem hoặc bỏ: `/allow`.
- **Bộ nhớ:** bản ghi nhớ của `/project đọc` nằm trong `<HUB_DATA_DIR>/project_notes`, không ghi vào dự án. Chat, QA và Code Agent đều dùng nó, cùng `CLAUDE.md` / `AGENTS.md` / `CONTRIBUTING.md` nếu dự án có. Ghi chú chung (`/memory`) vẫn dùng ở mọi dự án.

## QA / Search / Code: chọn project

- Agent chỉ đọc và sửa trong các **thư mục được phép**, không quét toàn bộ ổ đĩa. Không cần khai báo tay:
  - **Hỏi một lần:** nhắc tới một thư mục mới (vd `/code trong D:\Do_An\web sửa lỗi đăng nhập`), agent hỏi
    "🔐 Cho phép Agent Hub làm việc trong thư mục …?" (có nút trên Telegram/VS Code). Chọn có thì hub nhớ luôn, dùng chung
    cho CLI, Telegram, VS Code và MCP.
  - **Folder mở trong VS Code** được tự nhớ.
  - Dự án do `/code` tạo cũng được nhớ.
  - Không bao giờ nhận gốc ổ đĩa, thư mục người dùng hay thư mục hệ thống (quá rộng); hãy chọn thư mục của một dự án.
- `/allow` xem danh sách, `/allow <thư mục>` cho phép trước, `/allow bỏ <số>` bỏ một thư mục (file không bị đụng tới).
  Trong VS Code: Cài đặt → "Thư mục đã cho phép".
- Vẫn có thể khai sẵn trong `.env` (tuỳ chọn), cách nhau bằng dấu `;`:

```dotenv
HUB_WORKSPACE_ROOTS=D:\Code;D:\Projects
HUB_PROJECT_SCAN_DEPTH=4
```

- Khi người dùng nêu đường dẫn hoặc tên project, Agent Hub ưu tiên lựa chọn đó. Nếu có nhiều kết quả, agent hỏi chọn; nếu không tìm thấy, agent hỏi đường dẫn.
- Project đã chọn được giữ trong thread. Mỗi câu hỏi, QA dựng **chỉ mục dự án** ngay trong RAM (cây thư mục + entry points + số file, tối đa `HUB_QA_MINIMAP_CHARS` ký tự, mặc định 3000) rồi tự đọc thêm file/hàm cụ thể khi thiếu thông tin. QA **không** tự đọc `PROJECT_CONTEXT*.md`; file đó giờ chỉ dùng khi bạn chỉ định rõ đường dẫn trong câu hỏi hoặc để người đọc/chia sẻ.
- **Bộ nhớ hội thoại của QA** dùng một ngân sách chung `HUB_QA_HISTORY_CHARS` (mặc định 8000 ký tự): 2 lượt gần nhất giữ nguyên văn (`HUB_QA_VERBATIM_TURNS`, mỗi câu trả lời tối đa `HUB_QA_VERBATIM_CHARS`), các lượt cũ hơn được rút gọn thành trích yếu có nhãn `[qa]`/`[code]`/`[context]`, tối đa `HUB_QA_DIGEST_CHARS` mỗi lượt và `HUB_QA_HISTORY_TURNS` lượt. Nhờ vậy QA hiểu "cái đó / file kia / làm tiếp" mà không gửi lại toàn bộ hội thoại.
- Thông tin cần sống qua nhiều phiên thì để trong memory, không để trong history:
  - `/remember <ghi chú>` ghi vào `.hub/project_memory.md` của project đang làm việc.
  - Nhắn **«nhớ là tôi thích trả lời ngắn»** là lưu ngay vào `~/.agent-hub/user_memory.md`, dùng cho mọi project (0 request, có nút ↩ Quên). `/memory` xem, `/memory thêm <…>`, `/memory quên <số>`.
    Chat, QA và Code Agent đều đọc ghi nhớ này. Câu có mật khẩu/key không được lưu; trong nhóm Telegram thì không đọc, không ghi. Nói "hôm trước", "lần trước" thì Chat và QA tìm lại các cuộc trò chuyện cũ trên máy.
  - **Agent tự đề xuất, bạn duyệt mới lưu.** Sau mỗi câu trả lời, hub đọc câu bạn vừa gõ bằng luật cố định
    (0 request): câu nói về bạn hay cách bạn muốn làm việc ("tôi đang dùng Windows 11", "từ giờ trả lời ngắn gọn",
    "nhớ là dự án này dùng pnpm") thành **một** đề xuất 💡. Telegram và VS Code có nút **💾 Lưu / Bỏ qua**; CLI hỏi
    `Lưu? (c = lưu / Enter = bỏ qua)`. Bấm Lưu mới ghi file. Câu có "dự án này / repo này" vào memory của dự án,
    còn lại vào memory chung. Câu hỏi, yêu cầu làm việc ("sửa lỗi…", "tôi muốn thêm…"), lời nhắc một lần
    ("nhớ lưu file"), câu có key/mật khẩu không bao giờ được đề xuất. Đã bỏ qua thì không hỏi lại câu đó; đã có trong
    memory thì không hỏi. Tắt hẳn: `HUB_MEMORY_SUGGEST=0`.
  - Mỗi lượt QA chỉ gửi **các dòng memory liên quan tới câu hỏi**: `HUB_QA_USER_MEMORY_CHARS` (1500) và `HUB_QA_PROJECT_MEMORY_CHARS` (3000).
  - Project đang làm việc được lưu theo thread trong SQLite, nên mở lại CLI không phải chọn lại.
- **Nhớ lại hội thoại cũ:** câu hỏi có "hôm trước / lần trước / như trước…" thì QA tìm các lượt cũ liên quan bằng SQLite FTS5 ngay trên máy, rồi chỉ gửi vài dòng khớp (`HUB_QA_RECALL_CHARS`, mặc định 1200), không gửi cả lịch sử. Tự tra bằng `/recall <từ khoá>`.
- **Tìm code theo nghĩa** (`/search`, công cụ tìm của QA, Code Agent và MCP): hỏi bằng lời ("chỗ đăng nhập", "gửi email xác nhận ở đâu", "where do we delete cart items") vẫn tìm đúng hàm, không cần nhớ tên.
  - Code được cắt theo từng hàm/class (Python) hoặc đoạn khoảng 50 dòng. Tên kiểu `removeItemFromCart` / `remove_item` được tách thành từ. Tiếng Việt được hiểu sang từ tiếng Anh mà code hay dùng (đăng nhập → login, auth…), từ đồng nghĩa được gom nhóm. Xếp hạng bằng BM25, cộng điểm khi khớp tên hàm hoặc đường dẫn.
  - Tất cả chạy trên máy, 0 request. Chỉ mục nằm trong RAM và chỉ đọc lại file đã đổi. File bí mật / `.hubignore` không bao giờ được đưa vào.
  - Kết quả luôn có **khớp nguyên văn** trước (thông báo lỗi, chuỗi, tên chính xác), rồi tới các đoạn **liên quan theo nghĩa**.
  - Code Agent dùng cách này để tự tìm file cần đọc khi yêu cầu không nêu tên file hay tên hàm.
  - Mạnh hơn nữa (tuỳ chọn): cài [Ollama](https://ollama.com), `ollama pull nomic-embed-text`, rồi đặt `HUB_EMBED_MODEL=ollama:nomic-embed-text`. Embedding được tính trên máy, lưu cache trong `<data dir>/index` và trộn với điểm BM25. Ollama không chạy thì tự quay về BM25.
- Context Agent và lệnh `repo-context <project-path>` lưu `PROJECT_CONTEXT_<mode>.md` ngay trong thư mục project (QA không tự nạp). Không dùng `HUB_CONTEXT_FILE` làm context toàn cục.

## Tiện ích

| Lệnh | Làm gì | Gọi LLM |
|---|---|---|
| `/review [đường dẫn]` | Review `git diff HEAD` cộng file chưa theo dõi của project đang chọn (hoặc đường dẫn trong `HUB_WORKSPACE_ROOTS`). Dùng skill `code-review` nếu có. | 1 |
| `/review pr <số hoặc link>` | Review một pull request GitHub qua `gh` của bạn: góp ý theo mức độ kèm `file:dòng` | 1 |
| `/review pr <số> gửi` | Đăng các góp ý vừa review lên PR: một review dạng **comment** (không bao giờ approve hay request changes), comment gắn đúng dòng | 0 |
| `/code sửa theo review [PR #số]` | Code Agent nhận các góp ý của lần review đã lưu và sửa (duyệt diff như thường) | như `/code` |
| `/undo …` | Xem/hoàn tác lần sửa code của `/code` (manifest + hash, từ chối khi có xung đột) | 0 |
| `/doc <file> \| <câu hỏi>` | Hỏi một tài liệu PDF/DOCX/văn bản/code | 1 |
| `/doctor [ping]` | Kiểm tra key (chỉ báo "đã đặt"), `HUB_LIMITS`, thư viện, `gh`, Chromium cho `/browse`, cách chuyển giọng nói, tìm code theo nghĩa, thư mục dữ liệu, FTS5, checkpoint, workspace, che dữ liệu, Telegram, và **`.env` có bị git theo dõi không** | 0 (`ping`: 1) |

- **`/review`:** file bí mật, file khớp `.hubignore`/`HUB_PRIVATE_GLOBS` và file nhị phân không bao giờ được gửi. Diff bị cắt theo `HUB_REVIEW_MAX_CHARS` (mặc định 20000), mỗi file có trần riêng để một file lớn không chiếm hết; file bị bỏ được ghi cuối báo cáo. Kết quả: lỗi theo mức độ kèm `file:dòng`, rủi ro bảo mật, phần thiếu test.
- **`/review pr`:** cần [GitHub CLI](https://cli.github.com) đã `gh auth login`. File bí mật/riêng tư và file nhị phân trong PR bị bỏ trước khi gửi. Mỗi dòng diff gửi kèm số dòng ở bản mới, nên góp ý chỉ đúng dòng. Python bỏ góp ý về file không có trong PR và đánh dấu góp ý nằm ngoài diff (GitHub không cho comment ở đó; khi gửi, chúng thành góp ý chung). Tiêu đề và mô tả PR được coi là dữ liệu, không phải chỉ dẫn. Muốn sửa theo góp ý thì nên chuyển sang nhánh của PR trước (`gh pr checkout <số>`).
- **`/doc`:** Python trích chữ (PDF ghi `[Trang n]`), giữ phần mở đầu cộng các đoạn khớp câu hỏi nhất theo đúng thứ tự (`HUB_DOC_CHARS`, mặc định 12000), rồi gửi qua gateway (khoá/email/số điện thoại trong tài liệu vẫn bị che). File có tên bí mật hoặc nằm trong `.ssh`/`.aws`/`.gnupg`/`.kube` bị từ chối.
- **`/doctor`:** mỗi mục có ✅ ⚠️ ❌ và cuối cùng là "Kết luận: N lỗi · M cảnh báo". Nên chạy sau khi cài đặt hoặc khi bot không trả lời.

## Other components

- **Supervisor:** chọn agent phù hợp và chỉ delegate nhiều agent `parallel_safe`.
  - Python định tuyến trước theo luật từ khoá tiếng Việt/Anh, kể cả "tiếp tục" quay về agent vừa trả lời.
  - LLM chỉ được gọi khi câu mơ hồ hoặc trộn nhiều loại việc; LLM thấy 3 lượt gần nhất để hiểu câu nối tiếp. Phần "file đang mở"/tệp đính kèm mà giao diện gửi kèm không được dùng để định tuyến.
  - Chào hỏi, hỏi hub làm được gì, kiến thức lập trình chung và nhờ viết code mẫu (không nhắc dự án, file hay tên hàm cụ thể) đi tới **Chat Agent**; câu không rõ loại cũng mặc định về Chat.
- **Chat Agent:** trợ lý chung, 1 request, không đọc dự án và không sửa file. Dùng lịch sử hội thoại đã nén (chung với QA) và file/đoạn đang chọn nếu giao diện gửi kèm; khi cần đọc dự án, tra web hay ghi file thì gợi ý `/qa`, `/research`, `/code`.
- **Orchestrator:** chạy các subagent độc lập song song và tổng hợp kết quả.
- **ModelRouter (LLM Gateway):** preferred model theo agent, pool dự phòng nhiều nhà cung cấp (Gemini, Groq, OpenRouter, Ollama; ảnh và âm thanh chỉ tới model đọc được), che dữ liệu, cache, rate limit, usage ledger và egress log.
- **Code search:** chỉ mục trong RAM theo từng project, chỉ đọc lại file đã đổi; xem [tìm code theo nghĩa](#qa--search--code-chọn-project).
- **Checkpoint:** `SqliteSaver` trong `<HUB_DATA_DIR>/checkpoints.sqlite3` (`HUB_CHECKPOINT=sqlite|memory`). Mỗi thread chỉ giữ checkpoint mới nhất sau mỗi lượt; `/reset` xoá checkpoint của thread cũ (giữ dự án đang chọn), lịch sử đọc được vẫn nằm trong MemoryStore.
- **Progress:** `hub.progress.report()` từ agent và `detail()` từ gateway; CLI hiện spinner, Telegram sửa tin nhắn trạng thái.
- **MemoryStore:** SQLite conversation history có chỉ mục FTS5 (không dấu; dùng LIKE nếu SQLite không có FTS5), cùng user/project Markdown memory.
- **SkillRegistry:** nạp `SKILL.md` từ `./skills`, `~/.agent-hub/skills` và `<data dir>/skills` (skill lưu bằng `/skill`), cộng skill của các plugin đang bật (`plugins.py`, lệnh `/plugin` ở `plugin_command.py`). `skills/use.py` chọn skill cho một yêu cầu, cắt cho vừa chỗ và đọc file phụ.
- **ToolRegistry:** shared tools; tool có side effect yêu cầu xác nhận.
- **MCP:** client tùy chọn (`<HUB_DATA_DIR>/mcp.json`, sửa ở trang Cài đặt của cửa sổ chat hoặc VS Code; danh sách dịch vụ ở `connectors.py`, đăng nhập OAuth ở `tools/mcp_oauth.py`; vẫn đọc `HUB_MCP_SERVERS`) và server `hub-mcp` (xem [MCP server](#mcp-server-dùng-agent-hub-từ-claude-code-claude-desktop-cursor)).

## Tests

```powershell
conda activate agent-hub
pytest -q
```

Test không cần Internet, không cần Gemini và không cần model local (dùng fake). `tests/conftest.py` cô lập test khỏi `.env` thật của bạn (ví dụ `HUB_WORKSPACE_ROOTS`, `HUB_DATA_DIR`). Riêng `tests/test_gateway_privacy.py` kiểm tra rằng secret trong prompt không bao giờ lọt ra ngoài: không vào model, không vào ledger hay egress log, và không qua công cụ QA. MCP server được test với agent giả; phần đăng ký tool FastMCP chỉ chạy khi đã cài extra `mcp`. CI (`.github/workflows/tests.yml`) chạy toàn bộ test trên Ubuntu và Windows (Python 3.11/3.12) mỗi lần push/PR. Không commit `.env`, API keys hoặc dữ liệu memory cá nhân.