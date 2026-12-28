# Agent Hub cho VS Code

Khung chat của agent-hub ngay trong VS Code. File đang mở và đoạn đang chọn được gửi kèm câu hỏi. Khi Code Agent đề xuất sửa file, diff hiện trong trình diff của VS Code để bạn bấm **Duyệt và ghi** hoặc **Huỷ**.

Extension chạy `python -m hub.interfaces.vscode.server` (`hub-serve`) làm backend, nên cần cài agent-hub trong Python đó. Mọi request Gemini vẫn đi qua gateway của hub (che dữ liệu nhạy cảm, giới hạn tốc độ, egress log).

Cài đặt (sau khi clone, cần Node.js 18+):

```powershell
npm install
npm run package      # build extension (out/) + webview (media/chat.js, media/settings.js) + đóng gói .vsix
code --install-extension agent-hub-vscode-0.3.0.vsix --force
```

Rồi đặt `agentHub.pythonPath` và `agentHub.hubDir` trong Settings và chạy **Developer: Reload Window**. Chi tiết: mục
`docs/cai-dat.md` (Bước 5) và `docs/vscode.md` của agent-hub.
