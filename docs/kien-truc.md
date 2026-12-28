[← Mục lục tài liệu](README.md)

# Kiến trúc

## Sơ đồ tổng thể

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

## Các thành phần

- **Supervisor:** chọn agent phù hợp và chỉ delegate nhiều agent `parallel_safe`.
  - Python định tuyến trước theo luật từ khoá tiếng Việt/Anh, kể cả "tiếp tục" quay về agent vừa trả lời.
  - LLM chỉ được gọi khi câu mơ hồ hoặc trộn nhiều loại việc; LLM thấy 3 lượt gần nhất để hiểu câu nối tiếp. Phần "file đang mở"/tệp đính kèm mà giao diện gửi kèm không được dùng để định tuyến.
  - Chào hỏi, hỏi hub làm được gì, kiến thức lập trình chung và nhờ viết code mẫu (không nhắc dự án, file hay tên hàm cụ thể) đi tới **Chat Agent**; câu không rõ loại cũng mặc định về Chat.
- **Chat Agent:** trợ lý chung, 1 request, không đọc dự án và không sửa file. Dùng lịch sử hội thoại đã nén (chung với QA) và file/đoạn đang chọn nếu giao diện gửi kèm; khi cần đọc dự án, tra web hay ghi file thì gợi ý `/qa`, `/research`, `/code`.
- **Orchestrator:** chạy các subagent độc lập song song và tổng hợp kết quả.
- **ModelRouter (LLM Gateway):** preferred model theo agent, pool dự phòng nhiều nhà cung cấp (Gemini, Groq, OpenRouter, Ollama; ảnh và âm thanh chỉ tới model đọc được), che dữ liệu, cache, rate limit, usage ledger và egress log.
- **Code search:** chỉ mục trong RAM theo từng project, chỉ đọc lại file đã đổi; xem [tìm code theo nghĩa](du-an.md#qa--search--code-chọn-project).
- **Checkpoint:** `SqliteSaver` trong `<HUB_DATA_DIR>/checkpoints.sqlite3` (`HUB_CHECKPOINT=sqlite|memory`). Mỗi thread chỉ giữ checkpoint mới nhất sau mỗi lượt; `/reset` xoá checkpoint của thread cũ (giữ dự án đang chọn), lịch sử đọc được vẫn nằm trong MemoryStore.
- **Progress:** `hub.progress.report()` từ agent và `detail()` từ gateway; CLI hiện spinner, Telegram sửa tin nhắn trạng thái.
- **MemoryStore:** SQLite conversation history có chỉ mục FTS5 (không dấu; dùng LIKE nếu SQLite không có FTS5), cùng user/project Markdown memory.
- **SkillRegistry:** nạp `SKILL.md` từ `./skills`, `~/.agent-hub/skills` và `<data dir>/skills` (skill lưu bằng `/skill`), cộng skill của các plugin đang bật (`plugins.py`, lệnh `/plugin` ở `plugin_command.py`). `skills/use.py` chọn skill cho một yêu cầu, cắt cho vừa chỗ và đọc file phụ.
- **ToolRegistry:** shared tools; tool có side effect yêu cầu xác nhận.
- **MCP:** client tùy chọn (`<HUB_DATA_DIR>/mcp.json`, sửa ở trang Cài đặt của cửa sổ chat hoặc VS Code; danh sách dịch vụ ở `connectors.py`, đăng nhập OAuth ở `tools/mcp_oauth.py`; vẫn đọc `HUB_MCP_SERVERS`) và server `hub-mcp` (xem [MCP server](mcp.md)).

## Test

```powershell
conda activate agent-hub
pytest -q
```

Test không cần Internet, không cần Gemini và không cần model local (dùng fake). `tests/conftest.py` cô lập test khỏi `.env` thật của bạn (ví dụ `HUB_WORKSPACE_ROOTS`, `HUB_DATA_DIR`). Riêng `tests/test_gateway_privacy.py` kiểm tra rằng secret trong prompt không bao giờ lọt ra ngoài: không vào model, không vào ledger hay egress log, và không qua công cụ QA. MCP server được test với agent giả; phần đăng ký tool FastMCP chỉ chạy khi đã cài extra `mcp`. CI (`.github/workflows/tests.yml`) chạy toàn bộ test trên Ubuntu và Windows (Python 3.11/3.12) mỗi lần push/PR. Không commit `.env`, API keys hoặc dữ liệu memory cá nhân.
