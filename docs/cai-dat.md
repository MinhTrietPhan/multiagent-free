[← Mục lục tài liệu](README.md)

# Cài đặt

Hướng dẫn từ lúc clone về tới lúc chạy được CLI, Telegram và extension VS Code. Các lệnh dưới đây viết cho
PowerShell trên Windows; macOS/Linux ghi chú ở từng bước.

## Cài nhanh bằng một lệnh

Cần có sẵn **Git** và **Python 3.11+** (thêm **Node.js** nếu muốn extension VS Code, **Docker** nếu
muốn hub chạy thử code trong sandbox: script không cài Docker, xem [Cài Docker cho sandbox](#cài-docker-cho-sandbox-nên-có)). Script làm hết Bước 1–3 và 5:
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
| `-Dir D:\agent-hub` | `--dir ~/tools/agent-hub` | Thư mục cài |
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

## Bước 0. Phần mềm cần có

| Phần mềm | Dùng cho | Bắt buộc? |
|---|---|---|
| [Git](https://git-scm.com) | Clone mã nguồn; Git Agent, `/undo`, `/code plan` (nhánh riêng) | Có |
| Python 3.11+ (khuyến nghị 3.12): [Miniconda](https://docs.conda.io/en/latest/miniconda.html) hoặc [python.org](https://www.python.org/downloads/) | Chạy hub | Có |
| Gemini API key (miễn phí) ở [Google AI Studio](https://aistudio.google.com/apikey) | Mọi agent dùng LLM | Có (trừ khi chỉ dùng Ollama) |
| [Node.js](https://nodejs.org) 18+ (khuyến nghị bản LTS) | Build extension VS Code; agent chạy/kiểm tra dự án JS/TS | Khi dùng VS Code hoặc làm dự án JS |
| [VS Code](https://code.visualstudio.com) 1.90+ | Extension Agent Hub | Khi dùng VS Code |
| [Docker Desktop](https://www.docker.com/products/docker-desktop/) (Linux: Docker Engine) | Sandbox: `/code` chạy thử code AI viết trong container trước khi bạn duyệt. Cách cài: [Cài Docker cho sandbox](#cài-docker-cho-sandbox-nên-có) | Nên có khi dùng `/code`; phần khác của hub không cần |
| [GitHub CLI](https://cli.github.com) (`gh auth login`) | `/git pr`, `/review pr` | Tuỳ chọn |
| Go, Rust (cargo), .NET SDK | Agent kiểm tra/chạy dự án viết bằng các ngôn ngữ đó | Tuỳ chọn |
| [Ollama](https://ollama.com) | Model chạy trên máy, không gửi gì ra internet | Tuỳ chọn |

Kiểm tra nhanh:

```powershell
git --version
python --version      # hoặc: conda --version
node --version        # chỉ cần khi dùng VS Code / dự án JS
docker --version      # chỉ cần khi dùng sandbox
```

## Bước 1. Lấy mã nguồn

```powershell
git clone https://github.com/MinhTrietPhan/multiagent-free.git agent-hub
cd agent-hub
```

Các bước sau đều chạy trong thư mục `agent-hub` này.

## Bước 2. Tạo môi trường Python và cài hub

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

## Bước 3. Tạo file `.env`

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
| `HUB_SANDBOX` | `docker`: chạy code trong sandbox Docker. Mặc định `off`, xem [Cài Docker cho sandbox](#cài-docker-cho-sandbox-nên-có) |
| `HUB_DATA_DIR` | Nơi lưu lịch sử, memory, cache, backup (mặc định `~/.agent-hub`) |

`.env` chứa key nên đã nằm trong `.gitignore`: đừng commit nó. Sửa `.env` bằng giao diện cũng được: trang Cài đặt
của extension VS Code.

## Bước 4. Chạy thử và kiểm tra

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

## Cài Docker cho sandbox (nên có)

Không có Docker, hub vẫn chạy bình thường, nhưng `/code` không chạy thử được code trước khi bạn duyệt, và lệnh đã duyệt
chạy thẳng trên máy, không có lớp cách ly.

1. Cài Docker:
   - **Windows / macOS:** tải và cài [Docker Desktop](https://www.docker.com/products/docker-desktop/). Trên Windows nó
     cần WSL 2: nếu Docker báo thiếu, mở PowerShell bằng quyền quản trị, chạy `wsl --install` rồi khởi động lại máy.
   - **Linux:** cài [Docker Engine](https://docs.docker.com/engine/install/) và cho user của bạn
     [chạy `docker` không cần `sudo`](https://docs.docker.com/engine/install/linux-postinstall/).
2. Mở Docker Desktop một lần để xem điều khoản và chờ nó chạy xong.
3. Bật sandbox trong `.env` (cài Docker thôi chưa đủ, mặc định sandbox **tắt**):

   ```dotenv
   HUB_SANDBOX=docker
   ```

4. Tải sẵn image để lần chạy đầu không phải chờ (tuỳ chọn):

   ```powershell
   docker pull python:3.12-slim
   docker pull node:20-slim      # chỉ khi làm dự án JS
   ```

5. Khởi động lại hub (bot Telegram: `hub telegram restart`), gõ `/doctor`: dòng `Docker sandbox: bật` là xong.

Từ đó trên Windows và macOS, hub tự mở Docker Desktop khi cần. Chi tiết và các giới hạn:
[Chạy lệnh trong Docker](code-agent.md#chạy-lệnh-trong-docker-tuỳ-chọn).

## Bước 5. Cài extension VS Code (build cả extension lẫn webview)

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

## Cập nhật: `hub update`

```powershell
hub update --check    # chỉ xem có gì mới
hub update            # cập nhật
```

`hub update` ([updater.py](../src/hub/updater.py), không gọi LLM):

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

## Lỗi thường gặp

| Hiện tượng | Cách xử lý |
|---|---|
| `hub` / `hub-telegram`: "not recognized" | Chưa kích hoạt môi trường: `conda activate agent-hub` (hoặc `.venv`) |
| VS Code: "Không chạy được python" / "Backend dừng ngay khi khởi động" | `agentHub.pythonPath` chưa trỏ tới Python đã `pip install -e .`; xem chi tiết bằng **Agent Hub: Mở log** |
| VS Code: giao diện chat không đổi sau khi cập nhật | Chưa build lại webview (`npm run package`), chưa cài lại `.vsix` (`--force`) hoặc chưa **Reload Window** |
| VS Code: khung chat trắng | Thiếu `media/chat.js`: chạy `npm run build` (hoặc `npm run package`) trong `vscode-extension` |
| `npm run package` lỗi cú pháp / esbuild | Node.js quá cũ: cài bản LTS mới |
| Agent không đọc được `.env` / báo thiếu `GOOGLE_API_KEY` | CLI: chạy `hub` từ thư mục có `.env`; VS Code: kiểm tra `agentHub.hubDir`. Mục "Bí mật trong git" của `/doctor` ghi đường dẫn file `.env` đang dùng |
| Trang duyệt ghi `⚠ Code này CHƯA được chạy thử`, hoặc output ghi `máy chưa cài Docker` | Cài Docker và đặt `HUB_SANDBOX=docker`: [Cài Docker cho sandbox](#cài-docker-cho-sandbox-nên-có) |
| `Chưa cài Playwright` khi `/browse` | `pip install -e ".[research-browser]"` rồi `playwright install chromium` |
| 429 / hết quota | Thêm model vào `HUB_MODELS` (vd bản `-lite`, Groq, Ollama), xem `/models` và `/usage` |
| Agent "chưa cho phép" thư mục dự án | Trả lời `y` khi được hỏi, hoặc `/allow D:\duong-dan\du-an` |
