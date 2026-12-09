# Agent Hub cho VS Code

Khung chat của agent-hub ngay trong VS Code. File đang mở và đoạn đang chọn được gửi kèm câu hỏi. Khi Code Agent đề xuất sửa file, diff hiện trong trình diff của VS Code để bạn bấm **Chấp nhận** hoặc **Từ chối**.

Extension chạy `python -m hub.interfaces.vscode.server` (`hub-serve`) làm backend, nên cần cài agent-hub trong Python đó. Mọi request Gemini vẫn đi qua gateway của hub (che dữ liệu nhạy cảm, giới hạn tốc độ, egress log).

Cách cài và cấu hình: xem mục "VS Code" trong README của agent-hub.
