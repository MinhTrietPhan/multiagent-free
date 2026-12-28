[← Mục lục tài liệu](README.md)

# Đánh giá Code Agent (`hub-eval`)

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

## Đo cả hub bằng 30 việc thật (`hub-eval real`)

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

## Chấm hub theo 44 bài, thang 100 (`hub-eval 44`)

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
