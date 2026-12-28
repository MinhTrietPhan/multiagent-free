[← Mục lục tài liệu](README.md)

# MCP server: dùng Agent Hub từ Claude Code, Claude Desktop, Cursor…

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
