# Đóng góp cho Agent Hub

## Báo lỗi

Mở một [issue](https://github.com/MinhTrietPhan/multiagent-free/issues) và ghi:

- Bạn đã gõ gì, hub trả lời gì, bạn mong đợi gì.
- Hệ điều hành, giao diện đang dùng (cửa sổ chat, Telegram, VS Code, CLI) và kết quả `/doctor`.

Xoá key, email và đường dẫn riêng khỏi nội dung trước khi gửi: issue là công khai.

## Chuẩn bị môi trường

```bash
git clone https://github.com/MinhTrietPhan/multiagent-free.git agent-hub
cd agent-hub
python -m venv .venv        # rồi kích hoạt môi trường này
pip install -c constraints.txt -e ".[research,telegram,docs,images,mcp,dev]"
```

## Trước khi gửi pull request

```bash
python -m ruff check src tests
python -m pytest -q
```

Test dùng model giả nên không cần Internet hay API key. GitHub chạy lại cả hai lệnh trên Windows và Linux.

## Quy tắc của dự án

- **Code làm được thì không gọi model.** Mỗi request đều tính vào quota miễn phí của người dùng.
- **Mọi lời gọi model đi qua `ModelRouter`** ([model_router.py](src/hub/model_router.py)), để dữ liệu luôn được che.
- **Việc ghi, gửi, xoá phải hỏi người dùng trước.**
- **Không nuốt lỗi:** `except Exception` phải ghi log, báo lỗi hoặc dùng `swallowed()`; có test kiểm tra.
- **Hàm ngắn hơn 200 dòng;** có test kiểm tra.
- **Sửa lỗi thì kèm test** tái hiện lỗi đó.
- **Không đưa vào repo** key, dữ liệu cá nhân hay file `.env`.

Cấu trúc mã nguồn: [docs/kien-truc.md](docs/kien-truc.md) và [docs/code-agent.md](docs/code-agent.md#mã-nguồn).
