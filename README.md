<div align="center">

<img src="docs/images/logo.svg" width="88" alt="Logo Agent Hub">

# Agent Hub

**Trợ lý AI chạy trên máy của bạn: viết code, tra cứu có nguồn và điều khiển máy tính bằng tiếng Việt.**

[![tests](https://github.com/MinhTrietPhan/multiagent-free/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/MinhTrietPhan/multiagent-free/actions/workflows/tests.yml)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776ab?logo=python&logoColor=white)
![LangGraph](https://img.shields.io/badge/LangGraph-1.x-0b7a69)
![Windows, macOS, Linux](https://img.shields.io/badge/Windows%20%7C%20macOS%20%7C%20Linux-555)

[Cài đặt](#cài-đặt) · [Dùng thử](#dùng-thử) · [Tính năng](#tính-năng) · [Tài liệu](docs/README.md) · [Đóng góp](CONTRIBUTING.md)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/code-dark.png">
  <img src="docs/images/code-light.png" width="860" alt="Cửa sổ chat của Agent Hub: một bản sửa hai file đang chờ duyệt, có nút Duyệt và ghi vào file, và nút Huỷ">
</picture>

<sub>Hub hiện diff và chờ bạn duyệt trước khi ghi vào file. Ảnh dùng dữ liệu minh hoạ.</sub>

</div>

Agent Hub nhận một câu nói bình thường, tự chọn agent phù hợp rồi làm việc. Bạn nhắn từ cửa sổ chat, Telegram, VS Code
hay dòng lệnh đều được. Hub được làm để dùng tốt với **Gemini API miễn phí**: việc nào code làm được thì không gọi model.

## Tính năng

| Việc | Hub làm gì |
|---|---|
| **Viết và sửa code** | Đọc dự án, đề xuất diff, chờ duyệt, chạy test, tự sửa lỗi. Việc lớn chia thành nhiều bước trên nhánh git riêng. [Chi tiết](docs/code-agent.md) |
| **Tra cứu có nguồn** | Tìm, đọc nhiều trang rồi trả lời có trích dẫn. So sánh, kiểm chứng tin, tổng hợp tin tức. [Chi tiết](docs/research-agent.md) |
| **Điều khiển máy tính** | Mở ứng dụng, bấm nút, điền ô trong chương trình Windows; làm việc trên trang web. [Chi tiết](docs/pc-agent.md) |
| **Việc hằng ngày** | Nhắc việc, hẹn giờ, tìm và gửi file, chụp màn hình, bản tin sáng. Đa số không tốn request nào. [Chi tiết](docs/viec-hang-ngay.md) |
| **Xem video** | Tóm tắt và hỏi đáp video YouTube hoặc file trên máy, kèm mốc thời gian. Có công cụ cho người làm YouTube. [Chi tiết](docs/viec-hang-ngay.md#xem-video) |
| **Tự học** | Rút kinh nghiệm từ lần bạn sửa cách làm, lưu thành kỹ năng dùng lại. [Chi tiết](docs/tu-hoc.md) |

<div align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/research-dark.png">
  <img src="docs/images/research-light.png" width="860" alt="Câu trả lời so sánh FastAPI và Flask dạng bảng, cuối câu có danh sách nguồn">
</picture>
</div>

## Cài đặt

Cần có **Git**, **Python 3.11+** và một [Gemini API key miễn phí](https://aistudio.google.com/apikey).

**Windows (PowerShell)**

```powershell
irm https://raw.githubusercontent.com/MinhTrietPhan/multiagent-free/main/install.ps1 | iex
```

**macOS, Linux**

```bash
curl -fsSL https://raw.githubusercontent.com/MinhTrietPhan/multiagent-free/main/install.sh | bash
```

Hub được cài vào `~/agent-hub`. Mở file `.env` trong đó, điền key:

```dotenv
GOOGLE_API_KEY=<key của bạn>
```

Rồi mở terminal mới:

```bash
hub web      # cửa sổ chat
hub          # dòng lệnh; gõ /doctor để kiểm tra cài đặt
```

> [!TIP]
> Nên cài thêm **Docker** nếu bạn dùng hub để viết code: hub sẽ chạy thử code trong sandbox trước khi bạn duyệt.
> Xem [Cài Docker cho sandbox](docs/cai-dat.md#cài-docker-cho-sandbox-nên-có).

Cài tay, chọn thư mục khác, extension VS Code, lỗi thường gặp: [docs/cai-dat.md](docs/cai-dat.md). Cập nhật: `hub update`.

## Dùng thử

Cứ nói bình thường, hoặc gọi thẳng agent bằng `/tên`:

```text
giải thích file src/main.py làm gì
/code thêm nút lưu game vào main.py
/code plan thêm đăng nhập và phân quyền
so sánh FastAPI và Flask cho một API nhỏ
tóm tắt video https://www.youtube.com/watch?v=...
30 phút nữa nhắc tôi gọi khách
mỗi sáng 7h gửi tôi tin công nghệ với thời tiết
/undo
```

### Dùng ở đâu

| Giao diện | Mở bằng | Hợp với |
|---|---|---|
| [Cửa sổ chat](docs/cua-so-chat.md) | `hub web` hoặc bấm đúp `Agent Hub.bat` | Dùng hằng ngày trên máy tính |
| [Telegram](docs/telegram.md) | `hub-telegram` | Ra lệnh cho máy ở nhà từ điện thoại, nhắn thoại được |
| [VS Code](docs/vscode.md) | Extension Agent Hub | Duyệt diff ngay trong trình soạn thảo |
| [Dòng lệnh](docs/cli.md) | `hub` | Làm việc trong terminal |
| [MCP server](docs/mcp.md) | `hub-mcp` | Cho Claude Code, Claude Desktop, Cursor gọi agent của hub |

## Các agent

Bạn không cần nhớ bảng này: hub tự chọn. Cột cuối là số lần gọi model thường tốn cho một việc.

| Agent | Làm gì | Request |
|---|---|---|
| `chat` | Trò chuyện, kiến thức chung, code mẫu | 1 |
| `code` | Đọc, sửa, tạo code; duyệt diff trước khi ghi | 1–2 mỗi bước |
| `qa` | Hỏi đáp về kiến trúc và source code của dự án | 1+ |
| `search` | Tìm trong code theo chữ và theo nghĩa, hiểu tiếng Việt | 0 |
| `research` | Trả lời từ web, có trích dẫn | 1–6 |
| `run` | Chạy test, build, chương trình | 0 |
| `git` | Commit, nhánh, push, pull request; lệnh ghi đều hỏi trước | 0–1 |
| `data` | Phân tích CSV, JSON, Excel; vẽ biểu đồ | 0–1 |
| `browse` | Kiểm tra trang web: lỗi console, request hỏng, ảnh chụp | 0–1 |
| `web` | Bấm nút, điền form trên trang web | 1 mỗi lượt đọc trang |
| `pc` | Dùng ứng dụng Windows thay bạn | thường 2–6 |
| `context` | Tạo bản đồ dự án | 0 |

Ngoài ra còn [`/task`](docs/agent-khac.md) cho việc khác trên máy và [`/manager`](docs/agent-khac.md) cho việc nhiều bước cần
nhiều agent phối hợp.

## Cách hoạt động

```mermaid
flowchart LR
    U["Cửa sổ chat · Telegram<br>VS Code · CLI"] --> S{"Supervisor<br>chọn agent"}
    S --> A["Code · QA · Research<br>Git · Run · Data · Web · PC…"]
    S --> M["Manager<br>việc nhiều bước"]
    M --> A
    A <--> H["Bạn duyệt"]
    A --> G["LLM Gateway<br>che dữ liệu · cache · giới hạn"]
    G --> L["Gemini<br>Groq · OpenRouter · Ollama"]
```

- **Code trước, model sau.** Chọn agent, tìm file, chạy test, xếp hạng nguồn đều làm bằng Python khi có thể.
- **Một cửa ra duy nhất.** Mọi lời gọi model đi qua gateway: che dữ liệu, cache, giới hạn tốc độ, tự đổi model khi hết quota.
- **Dừng giữa chừng vẫn làm tiếp được.** Bản sửa đang chờ duyệt không mất khi bạn đóng hub.

Sơ đồ đầy đủ: [docs/kien-truc.md](docs/kien-truc.md).

## An toàn và riêng tư

- **Bạn giữ quyền quyết định.** Sửa code, commit, push, gửi, xoá đều hỏi trước. Riêng `/code plan` trong dự án có git thì bạn duyệt kế hoạch một lần, các bước chạy trên nhánh riêng. `/undo` hoàn tác lần sửa code gần nhất.
- **Che dữ liệu nhạy cảm** trước khi gửi lên model: API key, mật khẩu, email, số điện thoại, tên người dùng trong đường dẫn. Agent không đọc file `.env` và khoá riêng trong dự án của bạn.
- **Không tự nhập** mật khẩu hay thông tin thanh toán trên web và trong ứng dụng.
- **Xem lại được** những gì đã gửi đi bằng `/privacy`.

> [!IMPORTANT]
> Theo điều khoản gói Gemini miễn phí, Google có thể dùng nội dung bạn gửi để cải thiện sản phẩm. Chữ trong **ảnh và video**
> không che được. Muốn không gửi gì ra internet thì dùng model chạy trên máy qua Ollama.
> Xem [Model, quota và quyền riêng tư](docs/model-va-rieng-tu.md).

## Chất lượng

- **Test tự động:** hơn 3.800 test chạy trên Windows và Linux mỗi lần push, không cần Internet hay API key.
- **Đo bằng model thật:** 88,2/100 điểm trên bộ 44 bài của dự án (26/12/2026, commit `73147e3`). Đây là bộ đề do dự án tự soạn, chấm bằng code trên kết quả thật, nên dùng để so các phiên bản của hub với nhau chứ không so với công cụ khác. Cách đo: [docs/danh-gia.md](docs/danh-gia.md).

**Giới hạn hiện tại:** chưa đọc được email; `pc` chỉ chạy trên Windows; chưa chơi được game cần phản xạ nhanh; gói Gemini
miễn phí có giới hạn số lượt mỗi ngày.

## Tài liệu

| Bắt đầu | Dùng hằng ngày | Tìm hiểu sâu |
|---|---|---|
| [Cài đặt](docs/cai-dat.md) | [Việc hằng ngày](docs/viec-hang-ngay.md) | [Kiến trúc](docs/kien-truc.md) |
| [Bắt đầu sử dụng](docs/bat-dau.md) | [Code Agent](docs/code-agent.md) | [Model và quyền riêng tư](docs/model-va-rieng-tu.md) |
| [Lỗi thường gặp](docs/cai-dat.md#lỗi-thường-gặp) | [Research Agent](docs/research-agent.md) | [Đánh giá chất lượng](docs/danh-gia.md) |

Danh sách đầy đủ: [docs/README.md](docs/README.md).

## Đóng góp

Báo lỗi và góp ý ở [Issues](https://github.com/MinhTrietPhan/multiagent-free/issues). Muốn sửa code, đọc [CONTRIBUTING.md](CONTRIBUTING.md) trước.

## Ghi nhận

Xây trên [LangGraph](https://github.com/langchain-ai/langgraph). Ý tưởng tự học và agent phụ lấy từ
[Hermes Agent](https://github.com/NousResearch/hermes-agent) của Nous Research; code là của Agent Hub.
