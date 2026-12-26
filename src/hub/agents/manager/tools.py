"""What the manager can use, and what code refuses or asks about before a step is done.

* a link must be in the user's words or in a result of this job; a file must be one the user named;
* what an agent changes is approved the way that agent always asks. Agents that act on their request at once (``ASK_FIRST``)
  get a question here when the request is not what the user wrote: the manager's words may come from a page;
* a new file is only written when the user asked for one; nothing is overwritten.
"""
from __future__ import annotations

import json
import re

from ... import act as hands
from ...schedules import fold
from . import helpers

RESULT = 5000
AGENTS = {
    "qa": "đọc code của dự án đang mở để trả lời câu hỏi về dự án",
    "search": "tìm hàm/class/chuỗi trong code của dự án (0 request)",
    "data": "phân tích file CSV/Excel/JSON; arg = `<file> | <câu hỏi>`",
    "browse": "mở trang web hay localhost trong trình duyệt ẩn, chụp ảnh, xem lỗi console; arg = `<url> | <câu hỏi>`",
    "code": "sửa, tạo file code trong dự án, viết test, tạo dự án mới (người dùng duyệt diff)",
    "git": "git của dự án: status, diff, commit, push, nhánh, pull request (người dùng duyệt)",
    "run": "chạy lệnh trong dự án: arg = đúng lệnh, hoặc test/build",
    "task": "việc với file và máy tính chưa có lệnh: sắp xếp, đổi tên hàng loạt, xử lý Word/Excel/PDF/ảnh (viết script, người dùng duyệt; không có mạng)",
    "web": "bấm, điền form trên một trang web (người dùng duyệt trước khi gửi)",
    "pc": "dùng ứng dụng đang có trên máy: bấm, nhập, nhắn tin (hỏi trước khi gửi)",
}
ASK_FIRST = {"run", "web", "pc"}
OWN = {
    "research": "tra web có nguồn, tự đọc vài trang rồi trả lời gọn (1-2 request); arg = câu hỏi đầy đủ",
    "find": "tìm trên web, chỉ lấy danh sách tên trang, đoạn trích, link (0 request); arg = từ khoá",
    "read": "đọc một trang web (0 request); arg = link người dùng đưa hoặc link có trong kết quả ở trên",
    "file": "đọc một file người dùng đã nêu tên (0 request); arg = tên file",
    "recall": "tìm trong các cuộc trò chuyện cũ (0 request); arg = từ khoá",
    "helpers": "2-4 agent phụ làm riêng, mỗi agent một nguồn khác nhau, rồi phân xử chỗ trái nhau (3-5 request): dùng khi cần kiểm chéo, hoặc cần tra nhiều câu "
               "độc lập; arg = câu hỏi, text = mỗi dòng một câu hỏi riêng (bỏ trống khi cùng một câu)",
    "save": "lưu file MỚI cho người dùng; arg = tên file kèm đuôi .docx, .xlsx, .md hoặc .txt [và nơi: ngoài desktop, trong documents], text = TOÀN BỘ nội dung (markdown; xlsx cần bảng)",
    "command": "một lệnh có sẵn của hub; arg = cả lệnh, vd `/remind 17h gọi cho mẹ`",
    "mcp": "tool của server MCP đã kết nối; arg = `<server>/<tool>`, text = tham số dạng JSON",
}
LABEL = {"research": "Tra web", "find": "Tìm trên web", "read": "Đọc trang", "file": "Đọc file", "recall": "Tìm chuyện cũ", "helpers": "Agent phụ cùng làm", "save": "Lưu file",
         "command": "Chạy lệnh", "mcp": "Tool MCP", "qa": "Đọc code", "search": "Tìm trong code", "data": "Phân tích dữ liệu", "browse": "Mở trang", "code": "Code Agent", "git": "Git Agent",
         "run": "Chạy lệnh dự án", "task": "Task Agent", "web": "Web Agent", "pc": "PC Agent"}
_LINK = re.compile(r"https?://[^\s,;)\]>\"'`]+")
_WANTS_FILE = re.compile(r"\b(?:luu|ghi|xuat|file|tep|word|excel|docx|xlsx|markdown|van ban|bao cao|tai lieu)\b")
_BAD = re.compile(r"\s*(?:❌|⚠️|⏹|🔐|(?:da dung|da huy|chua|khong (?:co|tim|chay|lam|doc|mo|hieu|xac dinh|ket noi)|agent (?:hub )?(?:gap )?loi|ban can|chinh sach|co nhieu file)\b)")


def failed(text: str) -> bool:
    """The reply of an agent says that it did not do it."""
    return not text.strip() or bool(_BAD.match(fold(text[:200])))


def tasks_of(call: dict) -> list[str]:
    return [line.strip(" -*•") for line in call["text"].splitlines() if len(line.split()) >= 2]


def catalog(ctx, mcp: dict) -> str:
    lines = [f"- {name}: {text}" for name, text in OWN.items() if name != "mcp" or mcp]
    lines += [f"- {name}: {text}" for name, text in AGENTS.items()]
    if ctx is not None:
        lines += ["Lệnh dùng được với tool `command`:"] + [f"  /{name} {text[:170]}" for name, (text, _r) in hands.ACTIONS.items()]
    if mcp:
        from ..chat.graph import render_catalog
        lines += ["Tool MCP đã kết nối (dùng với tool `mcp`):", render_catalog(mcp)[:4000]]
    return "\n".join(lines)


def refused(call: dict, job: dict, mcp: dict) -> str:
    """Why this step is not done at all; '' = it may be."""
    tool, arg = call["tool"], call["arg"]
    if tool not in OWN and tool not in AGENTS:
        return f"không có công cụ «{tool}»"
    if not arg.strip():
        return "thiếu arg"
    if any(i["tool"] == tool and i["arg"] == arg and i.get("text_in", "") == call["text"] for i in job["log"]):
        return "bước này đã làm rồi, xem kết quả ở trên"
    known = job["said"] + "\n" + "\n".join(i["text"] for i in job["log"])
    if tool != "save":
        for link in _LINK.findall(f"{arg} {call['text']}"):
            if link.rstrip(".,/") not in known:
                return f"link {link[:80]} không do người dùng đưa và không có trong kết quả nào"
    if tool == "read" and not _LINK.search(arg):
        return "read cần một link đầy đủ"
    if tool == "file" and fold(re.split(r"[\\/]", arg)[-1]) not in fold(job["said"]):
        return f"người dùng không nêu tên file {arg[:60]}"
    if tool == "save" and not _WANTS_FILE.search(fold(job["said"])):
        return "người dùng không nhờ lưu file: đưa nội dung vào answer"
    if tool == "save" and len(call["text"]) < 20:
        return "save thiếu nội dung trong text"
    if tool == "mcp":
        server, _, name = arg.partition("/")
        if name not in {t["name"] for t in mcp.get(server, [])}:
            return f"không có tool MCP {arg[:60]}"
        try:
            if not isinstance(json.loads(call["text"] or "{}"), dict):
                raise ValueError
        except ValueError:
            return "tham số của tool MCP phải là một object JSON"
    return ""


def _own_words(text: str, said: str) -> bool:
    words, own = re.findall(r"\w+", fold(text)), set(re.findall(r"\w+", fold(said)))
    return bool(words) and all(w in own for w in words)


def question(call: dict, job: dict) -> str:
    """What the user is asked before this step; '' = nothing, or the agent asks by itself."""
    if call["tool"] == "mcp":
        from ..chat.graph import _allowed, render_question
        server, _, name = call["arg"].partition("/")
        return "" if _allowed(server, name) else render_question([{"server": server, "tool": name, "arguments": json.loads(call["text"] or "{}")}])
    if call["tool"] in ASK_FIRST and not _own_words(call["arg"], job["said"]):
        return f"🧭 Agent quản lý xin phép giao việc cho {LABEL[call['tool']]}:\n\n{call['arg'][:2500]}\n\ny = đồng ý · n = bỏ qua bước này"
    return ""


def _delegate(call: dict, state: dict, agents) -> dict:
    """Another agent with a clean conversation: only its request, and the project, table and page this chat works on."""
    from langchain_core.messages import HumanMessage
    agent = agents[call["tool"]]
    own = {k: state[k] for k in ("active_project_root", "active_dataset", "active_url") if state.get(k)}
    own |= {"messages": [HumanMessage(call["arg"])], "handoff_task": "", "handoff_targets": []}
    out = agent.node.invoke(own) if hasattr(agent.node, "invoke") else agent.node(own)
    last = out["messages"][-1]
    extra = (getattr(last, "additional_kwargs", None) or {}).get("hub_reply") or {}
    text = str(last.content)
    return {"ok": not failed(text), "text": text, "files": extra.get("files", []), "buttons": extra.get("buttons", []),
            "carry": {k: out[k] for k in ("active_project_root", "active_dataset", "active_url") if out.get(k)}}


def _command(call: dict, job: dict, ctx) -> dict:
    command = "/" + call["arg"].strip().strip("`").lstrip("/")
    look = hands.ACTIONS.get(command[1:].split(" ")[0], ("", ""))[1] == hands.READ
    [result] = hands.run([command.splitlines()[0]], job["said"], look=look, ctx=ctx, asked=job["said"])
    waits = not result.ran and bool(result.buttons)
    return {"ok": result.ok and result.ran, "text": "(chưa làm: đang chờ người dùng bấm nút xác nhận)" if waits else hands.for_model(result, look),
            "shown": "" if look and not waits else result.text, "files": result.files, "buttons": [list(map(list, row)) for row in result.buttons], "waits": waits}


def _save(call: dict) -> dict:
    from ..research import keep
    name, _, rest = call["arg"].partition(" ")
    found = re.search(r"[^\\/]*?\.(docx|xlsx|md|txt)\b", call["arg"], re.IGNORECASE)
    name, rest = (found.group(0), call["arg"][found.end():]) if found else (call["arg"], "")
    path = keep.save(call["text"], re.sub(r"\.(?:docx|xlsx|md|txt)$", "", name, flags=re.IGNORECASE).strip(), found[1].lower() if found else "docx", rest)
    return {"ok": path.is_file(), "text": f"Đã lưu: {path}", "files": [str(path)]}


def perform(call: dict, job: dict, state: dict, agents: dict, left: int, caller=None) -> dict:
    """Do one step. {"ok", "text"} and maybe shown, files, buttons, carry."""
    tool, arg, ctx = call["tool"], call["arg"], hands.current()
    if tool in AGENTS:
        return _delegate(call, state, agents)
    if tool == "command":
        return _command(call, job, ctx)
    if tool == "save":
        return _save(call)
    if tool == "helpers":
        parts = tasks_of(call)
        out = helpers.ask_helpers(arg, job["said"], min(max(2, call.get("count") or 2), max(2, left - 1)), parts[:max(2, left - 1)])
        return {"ok": out.ok, "text": out.text}
    if tool == "mcp":
        if caller is None:
            from ...tools.mcp_client import call_tool as caller
        server, _, name = arg.partition("/")
        return {"ok": True, "text": str(caller(server, name, json.loads(call["text"] or "{}")))}
    if tool == "research":
        from ..research.controller.pipeline import quick_research
        text = quick_research(arg, RESULT)[0]
    elif tool == "find":
        from ...automate import _web_search
        text = _web_search(arg)
        return {"ok": not text.startswith("("), "text": text}
    elif tool == "read":
        from ..research.collectors.fetch import fetch_page
        text = fetch_page(_LINK.search(arg).group(0))[0]
    elif tool == "file":
        from ...documents import extract_text, select_passages
        found = helpers.named_files(arg)
        if not found:
            return {"ok": False, "text": f"Không tìm thấy file {arg}."}
        text = select_passages(extract_text(found[0]), job["request"], RESULT)
    else:
        from ...memory.store import recall_report
        if ctx is None or ctx.store is None or ctx.in_group:
            return {"ok": False, "text": "Không xem được chuyện cũ ở đây."}
        text = recall_report(ctx.store, arg)
    return {"ok": not failed(text), "text": text}
