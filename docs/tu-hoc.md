[← Mục lục tài liệu](README.md)

# Tự học (`/hoc`)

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

Ý tưởng của phần này và của [agent quản lý](agent-khac.md#agent-quản-lý-và-agent-phụ-manager) (xem lại sau khi làm xong, vòng lặp chọn công cụ, agent phụ, cất kỹ năng cũ) lấy từ
[Hermes Agent](https://github.com/NousResearch/hermes-agent) của Nous Research, giấy phép MIT. Code là của Agent Hub, không chép từ đó.
