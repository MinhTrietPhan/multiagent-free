[← Mục lục tài liệu](README.md)

# Model, quota và quyền riêng tư

## Gemini free tier: tiết kiệm và bảo mật

Theo điều khoản của bản miễn phí, Google có thể dùng nội dung bạn gửi để cải thiện sản phẩm. Vì vậy mọi byte gửi lên Gemini đều đi qua **một cửa duy nhất** là `ModelRouter` trong [src/hub/model_router.py](../src/hub/model_router.py). Không agent nào gọi Gemini mà bỏ qua được cửa này.

**Che dữ liệu** ([src/hub/privacy.py](../src/hub/privacy.py)), bật mặc định:

- Thay bằng placeholder `⟦KIND_N⟧` trước khi gửi:
  - API key (Google `AIza…`, `sk-…`, `ghp_…`, `AKIA…`, Slack, token Telegram), JWT, private key.
  - Phép gán `password=/token=/api_key=` có hay không có dấu nháy, `password: …` trong YAML, `Password=…;` trong connection string, «mật khẩu: …», và `user:pass@` trong địa chỉ.
  - Chuỗi ngẫu nhiên dài, email, số điện thoại VN.
  - Đường dẫn `C:\Users\<tên>` hoặc `/home/<tên>`, và các từ bạn tự khai trong `HUB_REDACT_TERMS`.
- Placeholder trong câu trả lời được **khôi phục cục bộ**. Code Agent **từ chối** mọi patch còn chứa placeholder, nên không bao giờ ghi `⟦SECRET⟧` xuống đĩa.
- **File riêng tư** không bao giờ được đọc, tìm kiếm hay gửi đi: `.env`, credentials, khoá riêng, `HUB_PRIVATE_GLOBS`, và file `.hubignore` trong từng project (cú pháp glob như `.gitignore`, ví dụ `data/**`). Dự án là một thư mục con của repo lớn hơn thì `/git` và `/review` theo cả `.hubignore` ở thư mục gốc của repo và ở các thư mục trên đường tới file.
- **Nhật ký gửi đi** lưu ở `<HUB_DATA_DIR>/egress.jsonl`, mỗi dòng gồm thời gian, agent, model, số ký tự/token, số mục đã che theo loại và hash. Không lưu nội dung, trừ khi bật `HUB_EGRESS_LOG_FULL=true`, khi đó lưu bản đã che để bạn tự kiểm tra. Xem bằng `/privacy`.
- QA chỉ gửi **đường dẫn tương đối** và chỉ gửi những dòng memory liên quan tới câu hỏi.

**Model khác ngoài Gemini (tuỳ chọn)** ([src/hub/providers.py](../src/hub/providers.py)):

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
