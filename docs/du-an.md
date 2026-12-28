[← Mục lục tài liệu](README.md)

# Làm việc với dự án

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
