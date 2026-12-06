# Đề xuất: tối ưu Agent Hub cho Gemini free tier

Mục tiêu: ít lượt gọi API, ít token, không lộ dữ liệu, và mạnh dần theo kiểu Hermes Agent.

> **Trạng thái: đã triển khai P1–P4 (chưa commit).**
>
> | Giai đoạn | Mã nguồn chính | Test |
> |---|---|---|
> | P1 | `src/hub/privacy.py`, `src/hub/usage.py`, `src/hub/model_router.py`, `/usage`, `/privacy` | `tests/test_gateway_privacy.py` |
> | P2 | `src/hub/agents/code/explore.py`, `graph.py`, `prompts.py`, `tools.py` | `tests/test_code_agent.py` |
> | P3 | research `planner.py`, `pipeline.py` (cache + deep), `synthesize.py` (chỉ số `[i]`, nén câu khoá) | `tests/test_research_deep.py`, `tests/test_research_planner.py` |
> | P4 | `supervisor.py` (định tuyến bằng từ khoá), `memory/store.py` (FTS5, `/recall`), `interfaces/telegram/schedule.py` (`/schedule`) | `tests/test_hub_p4.py` |
>
> Cách dùng và biến môi trường: xem `README.md` và `.env.example`. Các con số % bên dưới vẫn là ước tính. Số đo thật xem bằng `/usage` sau khi dùng.

## Bối cảnh

- Agent Hub hướng tới một agent đa chức năng, mạnh như Hermes Agent, nhưng chạy bằng **Gemini API miễn phí**. Bản miễn phí giới hạn số request mỗi phút (RPM), số token mỗi phút (TPM) và số request mỗi ngày (RPD).
- Theo điều khoản của bản miễn phí, Google được dùng nội dung gửi lên để cải thiện sản phẩm, và người duyệt có thể đọc nội dung đó. Vì vậy **mọi thứ gửi lên phải được làm sạch trước**.
- Phương án bảo mật được chọn: **Python tự che dữ liệu và chặn file nhạy cảm**. Không dùng model local, vì máy chỉ có GPU 4GB và trước đây đã bỏ Laya.
- Các con số % và số token trong tài liệu là **ước tính từ việc đọc code**, chưa phải số đo thật. Giai đoạn P1 sẽ cung cấp số đo.

---

## 0. Các vấn đề tìm thấy trong code

| # | Vấn đề | Vị trí | Hậu quả |
|---|---|---|---|
| 1 | Mọi lỗi 429/5xx/timeout đều khoá model **1 giờ**, kể cả khi chỉ vượt RPM (giới hạn này tự hết sau khoảng 60 giây) | [model_router.py:11, 71](../src/hub/model_router.py#L71) | Một đợt gọi dồn dập có thể khoá cả pool, hub ngừng hoạt động 1 giờ dù quota trong ngày vẫn còn |
| 2 | `UsageTracker` chỉ đếm số request; không đếm token, không tách theo ngày | [model_router.py](../src/hub/model_router.py) | Không biết còn bao nhiêu RPD/TPM; không có ngân sách riêng cho từng agent |
| 3 | Mỗi vòng Code Agent gọi Gemini **tối đa 4 lần** (explore ×2, propose, review), lần nào cũng gửi lại toàn bộ context (khoảng 18–30k ký tự) | [code/graph.py](../src/hub/agents/code/graph.py): `gather`, `propose`, `review` | 3 vòng ≈ 12 lần gọi, hơn 60k token input |
| 4 | File dài bị cắt theo kiểu **giữ 40% đầu + 50% cuối**, phần giữa bị bỏ | [code/tools.py:144](../src/hub/agents/code/tools.py#L144) `_file_section` | Hàm cần sửa thường nằm ở giữa và bị mất. Model phải gọi thêm hoặc neo sai chỗ, kéo theo vòng sửa lỗi |
| 5 | Bước sửa lỗi (repair) và bước review gửi lại toàn bộ context, thay vì chỉ phần liên quan đến lỗi | graph.py: `gather` (khi repair), `review` | Tốn token mà không thêm thông tin mới |
| 6 | **Không có lớp che dữ liệu** cho nội dung gửi đi. File `.env` đã bị chặn, nhưng API key hay mật khẩu viết cứng *trong code* vẫn được gửi | Mọi prompt | Secret nằm trong source bị lộ |
| 7 | QA gửi **đường dẫn tuyệt đối** (lộ tên user và cấu trúc thư mục) và chèn tới 6000 ký tự user memory vào mỗi lượt hỏi | [qa/node.py:146, 153](../src/hub/agents/qa/node.py#L146) | Lộ thông tin cá nhân và tốn token ở mọi câu hỏi |
| 8 | Mọi câu hỏi không có lệnh `/` đều qua một lần gọi LLM để Supervisor định tuyến | [supervisor.py:59](../src/hub/supervisor.py#L59) | Thêm 1 request cho mỗi tin nhắn |
| 9 | Bước tóm tắt của research gửi **URL đầy đủ** (URL Google News dài khoảng 200 ký tự) và yêu cầu model chép lại URL | [synthesize.py:129](../src/hub/agents/research/processors/synthesize.py#L129) | Tốn token cả chiều gửi lẫn chiều nhận; model có thể chép sai URL |
| 10 | Logic chặn file bí mật bị viết lặp ở 2 nơi | `code/security.py` (`is_secret_path`) và `mini_map.py` (`_SECRET_PATTERNS`) | Hai bản dễ lệch nhau, tạo lỗ hổng |

## Nguyên tắc thiết kế

1. **Python làm mọi việc nó làm được; LLM chỉ suy luận phần còn lại.** Dự án đã theo hướng này, đề xuất này đẩy xa thêm một bước.
2. **Lần gọi LLM nào cũng nằm trong ngân sách**, đo bằng số request và số token, tách theo agent và theo ngày.
3. **Chỉ có một cửa ra.** Mọi byte gửi lên Gemini đều đi qua một gateway duy nhất: che dữ liệu, giới hạn tốc độ, cache, ghi log. Không agent nào được gọi Gemini mà bỏ qua gateway.

---

## 1. LLM Gateway: nền tảng chung (ưu tiên cao nhất)

Gateway được xây bằng cách nâng cấp `ModelRouter._invoke`. Đây vốn đã là điểm chung mà supervisor, QA, code và research cùng đi qua (đều gọi `get_llm`). Mỗi lần gọi đi qua các bước theo thứ tự:

**che dữ liệu → tra cache → kiểm tra giới hạn tốc độ → gọi Gemini → đếm token → khôi phục placeholder → ghi log**

### 1.1 Giới hạn tốc độ thông minh
- Mỗi model có bộ đếm RPM/TPM/RPD riêng, cấu hình qua `HUB_LIMITS=gemini-2.5-flash:10rpm,250000tpm,250rpd;...`. Không viết cứng giới hạn vào code, vì Google thay đổi chúng thường xuyên.
- Khi gặp lỗi 429, đọc trường `retryDelay` trong lỗi:
  - Vượt giới hạn theo phút: chỉ nghỉ đúng khoảng thời gian đó (thường khoảng 60 giây), **không** khoá 1 giờ.
  - Vượt giới hạn theo ngày: khoá model cho tới khi quota được làm mới.
  - Lỗi 5xx: nghỉ khoảng 30 giây.
- Nếu chỉ cần chờ dưới 2 giây là có lại lượt RPM thì **chờ**, không chuyển sang model yếu hơn.

### 1.2 Sổ ghi lượng dùng (usage ledger)
- Đọc `usage_metadata` (số token input/output) trong phản hồi và lưu vào SQLite trong `data_dir()`, dùng lại `MemoryStore`. Mỗi bản ghi gồm agent, model và ngày.
- Thêm lệnh `/usage`: số request và token đã dùng hôm nay, ước tính số RPD còn lại.
- Thêm ngân sách mỗi tác vụ `max_llm_calls`, ví dụ code là 5 và research là 2. Cuối mỗi báo cáo ghi rõ mức đã dùng, dạng `🔢 3 lần gọi · ~14k token`.

### 1.3 Cache câu trả lời
- Khoá cache là `sha256(schema + prompt đã che)`. Chỉ cache các lần gọi có temperature = 0.
- TTL đặt theo từng agent: research planner 6 giờ, supervisor 1 giờ. **Không cache** bước propose và review của Code Agent.

### 1.4 Lớp che dữ liệu (Redactor) trong module mới `hub/privacy.py`
- **Gộp** `is_secret_path` và `mini_map._SECRET_PATTERNS` thành một nguồn duy nhất.
- Thêm biến `HUB_PRIVATE_GLOBS` và file `.hubignore` cho từng project, để liệt kê file và thư mục **không bao giờ** được gửi đi (ví dụ `data/**`, `notebooks/private/**`).
- Thay các mẫu dưới đây bằng placeholder có thể khôi phục, dạng `⟦SECRET_3⟧`:
  - Khoá API có định dạng nhận biết được: Google `AIza…`, `sk-…`, `ghp_` hoặc `github_pat_`, `AKIA…`, `xox[bp]-`, token bot Telegram, JWT, khối `-----BEGIN … PRIVATE KEY-----`.
  - Phép gán chứa giá trị bí mật: `(password|secret|token|api_key)\s*[:=]\s*"…"`.
  - Connection string có dạng `user:pass@`.
  - Chuỗi có độ ngẫu nhiên cao (entropy lớn, dài từ 24 ký tự trở lên), trừ các hash trong lockfile.
  - Email và số điện thoại Việt Nam.
  - Đường dẫn tuyệt đối như `C:\Users\<tên>\…` hoặc `/home/<tên>`. Project root được thay bằng `<project>`.
- **Khôi phục khi nhận kết quả về.**
  - Với Code Agent, placeholder trong `old_str`/`new_str` được thay lại bằng giá trị thật trước khi chạy `build_changes`.
  - Bước `validate` **từ chối** mọi patch còn placeholder không khôi phục được. Nhờ vậy `⟦SECRET⟧` không bao giờ bị ghi xuống đĩa.
- **Memory:** chỉ gửi những dòng trong user/project memory có liên quan tới câu hỏi (lọc theo từ khoá), không gửi nguyên 6000 ký tự.
- **Nhật ký gửi đi** lưu ở `<HUB_DATA_DIR>/egress.jsonl`:
  - Mỗi dòng ghi thời gian, agent, model, số ký tự, số token, số mục đã che theo từng loại, và hash của prompt.
  - Bật `HUB_EGRESS_LOG_FULL=true` thì lưu luôn nội dung *đã che* để tự kiểm tra.
  - Lệnh `/privacy` hiển thị các lần gửi gần nhất.

### 1.5 Sắp xếp prompt để Gemini cache được
- Đặt phần ít thay đổi lên đầu (quy tắc hệ thống → quy tắc project → bản đồ repo) và phần thay đổi theo lượt xuống cuối (file, yêu cầu, feedback).
- Gemini 2.5 trở lên có *implicit caching* cho phần đầu prompt trùng nhau. Chưa rõ việc này có giúp tiết kiệm quota ở bản miễn phí hay không, nhưng chắc chắn giảm độ trễ, và chi phí thực hiện rất thấp.

---

## 2. Code Agent: giảm từ khoảng 4 xuống 1–2 lần gọi mỗi vòng

| Hiện tại (ước tính) | Mục tiêu |
|---|---|
| Mỗi vòng: explore ×2 + propose + review = 4 lần gọi, khoảng 20k token input | Tác vụ đơn giản: **1 lần gọi**. Tác vụ điển hình: **2**. Giới hạn cứng: 5 lần mỗi tác vụ |

1. **Python khám phá trước; bước explore bằng LLM được gộp vào propose.**
   - Dùng `analyze` ([context/tools/pyparse.py:44](../src/hub/agents/context/tools/pyparse.py#L44)) để dựng **đồ thị import và chỉ mục symbol** của project, cache theo hash file trong `.hub/index.json`.
   - Python tự chọn các file sau để đưa vào context:
     - file được nêu tên trong yêu cầu;
     - file import chúng và file được chúng import;
     - file chứa symbol khớp với từ khoá;
     - các "điểm đăng ký" như dict ánh xạ tên sang class, `get_model(`, `if name == "...":`, `argparse choices`.
   - Thêm trường `need_files: list[str]` vào schema `Proposal`. Model **hoặc** trả về chỉnh sửa, **hoặc** xin đọc thêm file (tối đa 1 lần). Cách này bỏ được 2 lần gọi explore riêng.
2. **Cắt file theo cấu trúc AST thay vì cắt đầu/cuối** (khắc phục vấn đề #4).
   - Giữ nguyên khối import và toàn bộ thân các hàm/class liên quan. Phần còn lại chỉ giữ chữ ký.
   - Phần giữa file không còn bị mất. Context nhỏ hơn nhưng đúng chỗ cần sửa hơn.
3. **Python rà soát trước; chỉ gọi LLM khi cần.**
   - Sau khi áp dụng patch, Python kiểm tra:
     - symbol mới định nghĩa đã được dùng ở đâu chưa (ngoài chính file đó và tests); nếu chưa thì nhiều khả năng còn thiếu bước đăng ký;
     - mỗi bước trong `proposal.plan` đã có edit tương ứng chưa;
     - các lệnh kiểm tra (checks) có pass không.
   - Thêm trường `remaining: list[str]` vào `Proposal`, để ngay trong lần gọi đầu model đã liệt kê việc cho vòng sau.
   - Chỉ gọi LLM review khi các kiểm tra trên cho kết quả mâu thuẫn. Phần lớn các vòng sẽ **không cần lần gọi review nào**.
4. **Sửa lỗi gọn hơn.**
   - Chỉ gửi đoạn trích lỗi (đã có `summarize_failures`), trạng thái hiện tại của các file vừa sửa (cắt theo AST quanh chỗ lỗi), và tóm tắt patch trước.
   - Không gửi lại bản đồ repo và cây thư mục.
   - Chỉ chuyển sang `code_strong` từ lần sửa lỗi thứ 2.
5. **Rút gọn output.** `analysis` tối đa 2 câu, `plan` tối đa 5 dòng, bỏ `risks` khi không có rủi ro.
6. **Skill tự tích luỹ kiểu Hermes, do Python ghi nên không tốn lần gọi nào.**
   - Sau mỗi tác vụ thành công, Python ghi `.hub/skills/<slug>.md` vào project, lấy dữ liệu từ state: loại yêu cầu, các file đã sửa, điểm đăng ký, lệnh kiểm tra.
   - Khi gặp yêu cầu tương tự (tìm bằng `SkillRegistry.select` trong [skills/registry.py:36](../src/hub/skills/registry.py#L36)), các file này được nạp sẵn. Thường tác vụ sẽ đi thẳng tới propose với **1 lần gọi**.
   - Người dùng có thể sửa tay file skill.

## 3. Research Agent: đã gọn ở 2 lần gọi, nay giảm token và tăng chất lượng

1. **Không gửi URL cho model.**
   - Mỗi bài gửi đi theo dạng `[i] domain | ngày | tiêu đề | nội dung`. Model trả về `{"i": 3, ...}`, còn bài bị loại ghi dạng `[[i, "dup"]]`. Python tự gắn lại URL.
   - Tiết kiệm token cả hai chiều và loại bỏ hoàn toàn khả năng model chép sai URL.
2. **Nén trích xuất trước khi gửi.**
   - Với mỗi bài, chỉ giữ các câu chứa nhiều từ khoá nhất (dùng `tokens`/`coverage` trong [ranking/engine.py](../src/hub/agents/research/ranking/engine.py)), khoảng 600–800 ký tự thay vì 1500.
   - Các bài cùng một câu chuyện được gộp thành một khối, kèm ghi chú "cũng đưa tin: a, b".
   - Với cùng ngân sách 12k ký tự, model thấy được số câu chuyện gần gấp đôi.
3. **Bỏ bước planner bằng LLM khi không cần.**
   - Câu digest ngắn (ví dụ "tin tức AI hôm nay") dùng plan mẫu do Python tạo. Chỉ gọi LLM khi câu hỏi dài, cần kiểm chứng, hoặc viết bằng ngôn ngữ khác.
   - Kết hợp cache plan 6 giờ. Nhiều lượt chạy sẽ chỉ còn **1 lần gọi**.
4. **Cache mạng.** Lưu trang đã tải theo canonical URL (24 giờ) và kết quả tìm kiếm (30 phút) trong SQLite. Cache này không giảm token, nhưng giúp chạy nhanh hơn và ít bị nguồn chặn hơn.
5. **Chế độ `/research deep` (tuỳ chọn, để mạnh hơn).**
   - Dành cho câu hỏi so sánh hoặc giải thích, không phải tin tức.
   - Ngân sách 3 lần gọi: lập plan → **tìm phần còn thiếu** (sau vòng tải đầu, LLM đề xuất query cho những gì chưa có) → tóm tắt có trích dẫn.

## 4. Cấp hub: mạnh như Hermes mà không tốn thêm lần gọi

1. **Định tuyến bằng Python trước khi tới Supervisor.**
   - Luật từ khoá tiếng Việt: "sửa / thêm hàm / refactor / fix" → `code`; "tin tức / hôm nay / kiểm chứng" → `research`; câu hỏi về project đang chọn → `qa`.
   - Luật theo trạng thái: nếu đang có tác vụ code chờ xử lý thì chuyển cho `code`.
   - Chỉ gọi LLM khi không luật nào khớp. Phần lớn tin nhắn tiết kiệm được 1 request.
2. **Tìm lại hội thoại cũ (session search).** Dùng SQLite FTS5 trên lịch sử đã lưu trong `MemoryStore`. Khi người dùng nói kiểu "như hôm trước", Python tìm đúng đoạn liên quan thay vì gửi cả lịch sử.
3. **Bộ nhớ có giới hạn và được chọn lọc.** Giữ nguyên `/remember` và `/memory`, nhưng chỉ đưa vào prompt những dòng liên quan (xem mục 1.4).
4. **Lịch chạy định kỳ (cron) qua Telegram**, tương tự tính năng lập lịch của Hermes. Ví dụ bản tin buổi sáng: chạy bằng scheduler Python, tốn 1–2 request mỗi ngày.

---

## 5. Lộ trình

| Giai đoạn | Nội dung | Lợi ích chính |
|---|---|---|
| **P1** | Gateway: giới hạn tốc độ (bỏ khoá 1 giờ), usage ledger + `/usage`, Redactor + `hub/privacy.py` + `.hubignore` + nhật ký gửi đi | An toàn dữ liệu; hết bị khoá oan; đo được mọi lần gọi |
| **P2** | Code Agent: Python khám phá + `need_files`, cắt file theo AST, Python rà soát + `remaining`, sửa lỗi gọn, ngân sách lần gọi | Giảm khoảng 60–75% lần gọi và token (ước tính) |
| **P3** | Research: dùng chỉ số thay URL, nén trích xuất, bỏ planner khi không cần, cache | Khoảng 1–1.5 lần gọi mỗi lượt, ít token hơn |
| **P4** | Skill tự ghi, định tuyến bằng Python, FTS5, cron, `/research deep` | Hub mạnh dần theo thời gian sử dụng |

**Đo trước khi tối ưu:** làm P1 trước để có số liệu thật, rồi mới so sánh trước/sau cho P2 và P3.

## 6. Cách đo và kiểm chứng khi triển khai

- **Bộ benchmark:** 5 tác vụ code trên một project mẫu và 10 câu research (theo [benchmarks/README.md](../benchmarks/README.md)). Mỗi lượt ghi:
  - số lần gọi và số token input/output;
  - tỷ lệ tests pass và tỷ lệ patch được duyệt;
  - điểm chất lượng research.
- **Test bảo mật:**
  - Cho một prompt giả chứa đủ các loại key đi qua gateway, rồi kiểm tra nhật ký gửi đi không còn chuỗi gốc nào.
  - Kiểm tra placeholder được khôi phục đúng trong file mà Code Agent ghi xuống đĩa.
- **Hồi quy:** toàn bộ test hiện có phải tiếp tục pass (`C:\Users\LENOVO\miniconda3\envs\agent-hub\python.exe -m pytest -q`). Test mới dùng fake LLM, không cần Internet và không cần API key.
