"""Slash commands of the VS Code chat: the list shown when the user types "/", and how each one runs.

Agent prefixes (/code, /qa, ...) go through the hub graph like in the CLI; the commands below are
answered directly (no graph), reusing the CLI/Telegram helpers. `new` is handled by the extension.
"""
from __future__ import annotations

from pathlib import Path

# name, usage, description; `client` commands never reach the server
COMMANDS: list[dict] = [
    {"name": "new", "usage": "", "description": "Cuộc trò chuyện mới", "client": True},
    {"name": "settings", "usage": "", "description": "Mở trang cài đặt (model, MCP, Code Agent…)", "client": True},
    {"name": "help", "usage": "", "description": "Danh sách lệnh và agent"},
    {"name": "review", "usage": "[đường dẫn | pr <số> [gửi]]", "description": "Review thay đổi chưa commit, hoặc một PR GitHub (1 request)"},
    {"name": "undo", "usage": "[list | <id> | yes <id>]", "description": "Xem / hoàn tác lần sửa code gần nhất"},
    {"name": "doc", "usage": "<đường dẫn> | <câu hỏi>", "description": "Hỏi file PDF/DOCX/TXT/MD/code (1 request)"},
    {"name": "remember", "usage": "<ghi chú>", "description": "Lưu ghi chú vào memory của project đang làm"},
    {"name": "memory", "usage": "[thêm <…> | quên <số>]", "description": "Điều hub đang nhớ về bạn (mọi dự án)"},
    {"name": "recall", "usage": "<từ khoá>", "description": "Tìm trong lịch sử trò chuyện"},
    {"name": "open", "usage": "<trang | link | từ khoá>", "description": "Mở trang trên máy này (0 request)"},
    {"name": "compress", "usage": "[ai] [giữ N]", "description": "Nén các lượt cũ của hội thoại dài thành 1 bản tóm tắt (0 request; ai: 1)"},
    {"name": "model", "usage": "[agent] [số | tên | reset]", "description": "Đổi model ngay trong chat (cả endpoint kiểu OpenAI)"},
    {"name": "models", "usage": "", "description": "Model pool và model sẽ gọi tiếp"},
    {"name": "usage", "usage": "[routes]", "description": "Số request / token đã dùng · routes: định tuyến và chuyển việc 7 ngày"},
    {"name": "privacy", "usage": "", "description": "Dữ liệu nào được gửi lên LLM"},
    {"name": "allow", "usage": "[thư mục | bỏ <số>]", "description": "Thư mục agent được làm việc: xem, cho phép, bỏ"},
    {"name": "hint", "usage": "<gợi ý>", "description": "Gợi ý cho Code Agent đang chạy (hoặc cứ gõ khi agent đang làm)"},
    {"name": "doctor", "usage": "[ping]", "description": "Kiểm tra cài đặt (ping gọi thử Gemini 1 request)"},
    {"name": "skills", "usage": "", "description": "Skill đã cài"},
    {"name": "schedule", "usage": "<khi nào> <lệnh> | list | del <id>",
     "description": "Lịch bằng lời (8h, mỗi thứ 2 9h, mỗi 2 tiếng…): kết quả về đây và Telegram"},
]
SERVER_COMMANDS = {c["name"] for c in COMMANDS if not c.get("client")}
AGENT_USAGE = {"research": "[deep] <câu hỏi>", "code": "<yêu cầu sửa code>", "context": "[đường dẫn]",
               "git": "[status | diff | branch <tên> | commit [\"msg\"] | commit push | push | pr | merge [nhánh]]",
               "run": "[test | build | install | <lệnh>]", "data": "<file csv/xlsx/json> [| câu hỏi]",
               "browse": "<url> [mobile] [bấm \"nút\"] [| câu hỏi]", "web": "<việc cần làm trên trang web>",
               "pc": "<ứng dụng>: <việc cần làm trong đó>", "task": "<việc cần làm trên máy> | lại",
               "manager": "<việc nhiều bước khác loại> | nhờ 2 agent cùng tra … rồi so"}
USES_LLM = {"review", "doc", "doctor"}


def command_list() -> list[dict]:
    """Agents first (what most messages need), then commands."""
    from ...registry import AGENTS
    items = [{"name": a.name, "usage": AGENT_USAGE.get(a.name, "<câu hỏi>"), "kind": "agent",
              "description": a.description.split(":")[0].strip()} for a in AGENTS]
    items += [{"name": c["name"], "usage": c["usage"], "description": c["description"], "kind": "command",
               **({"client": True} if c.get("client") else {})} for c in COMMANDS]
    from ...quick import COMMANDS as QUICK
    items += [{"name": c.name, "usage": c.usage, "description": c.description, "kind": "command"} for c in QUICK if c.name not in {i["name"] for i in items}]
    from ...menu import MAIN, NAMES
    order, words = [name for name, _text in MAIN], dict(MAIN)
    items.sort(key=lambda c: order.index(c["name"]) if c["name"] in NAMES else len(order))          # the rest keeps its order
    return [{**c, "description": words[c["name"]]} if c["name"] in NAMES else {**c, "hidden": True} for c in items]                      # hidden: found by typing its name


def help_text() -> str:
    lines = ["**Agent** (gõ `/tên` rồi câu hỏi; không có prefix thì hub tự chọn):"]
    lines += [f"- `/{c['name']} {c['usage']}` — {c['description']}" for c in command_list() if c["kind"] == "agent"]
    lines += ["", "**Lệnh:**"]
    lines += [f"- `/{c['name']}{' ' + c['usage'] if c['usage'] else ''}` — {c['description']}"
              for c in command_list() if c["kind"] == "command"]
    lines += ["", "Đính kèm file bằng nút 📎, gõ `@` để chọn file trong workspace, hoặc dán ảnh (Ctrl+V)."]
    return "\n".join(lines)


def run_command(name: str, arg: str, project: str | None, store, thread: str) -> str:
    """Text reply of a server command (may call Gemini for review/doc/doctor ping)."""
    if name == "help":
        from ...menu import short_help, wants_all
        return help_text() if wants_all(arg) else short_help()
    if name == "review":
        from ...review import run_review
        return run_review(arg, project)
    if name == "undo":
        from ...agents.code.undo import undo_command
        return undo_command(arg, project)
    if name == "doc":
        from ...cli import DOC_USAGE, parse_doc_args
        from ...documents import ask_file
        path, question = parse_doc_args(arg)
        return ask_file(path, question) if path else DOC_USAGE
    if name == "remember":
        if not arg:
            return "Cách dùng: `/remember <ghi chú>`"
        if not project or not Path(project).is_dir():
            return "Chưa có project đang làm việc: mở một thư mục trong VS Code hoặc hỏi `/qa` một câu trước."
        return f"Đã lưu vào `{store.append_project_memory(project, arg)}`"
    if name == "memory":
        from ...memory.about import memory_command
        from ...quick import Context
        return memory_command(arg, Context("vscode", store=store))
    if name == "open":
        from ...opener import open_command
        return open_command(arg)
    if name == "model":
        from ...model_choice import model_command
        return model_command(arg)
    if name == "schedule":
        from ...schedules import schedule_reply
        return schedule_reply(arg)
    if name == "recall":
        from ...memory.store import recall_report
        return recall_report(store, arg)
    if name == "models":
        from ...cli import models_report
        return models_report()
    if name == "allow":
        from ...workspace import allow_command
        return allow_command(arg)
    if name == "hint":
        from ...agents.code.hints import add_hint
        return add_hint(arg)
    if name == "usage":
        from ...usage import usage_report
        return usage_report(arg)
    if name == "privacy":
        from ...usage import privacy_report
        return privacy_report()
    if name == "doctor":
        from ...doctor import run_doctor
        return run_doctor(ping="ping" in arg.lower().split())
    if name == "skills":
        from ...skills import SkillRegistry
        skills = SkillRegistry().load_all()
        if not skills:
            return "Chưa có skill. Tạo `skills/<tên>/SKILL.md` hoặc `~/.agent-hub/skills/<tên>/SKILL.md`."
        return "\n".join(f"- **{s.name}**: {s.description}" for s in skills)
    raise ValueError(f"Không có lệnh /{name}")
