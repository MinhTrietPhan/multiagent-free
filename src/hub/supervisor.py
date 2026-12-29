"""Supervisor: route each message to one agent, without a Gemini request by default.

1. `/qa`, `/code`… (forced) and explicit prefixes → that agent.
2. Python keyword rules (Vietnamese/English, "continue" follow-ups) → the agent they name.
3. Anything else → the chat agent, which answers itself (1 request in total) or hands the turn to the right
   agent with a ```handoff block (2 requests, as before, but decided by an agent that sees the conversation).

A routing request to the LLM (which can also delegate to several agents in parallel) only runs with
HUB_LLM_ROUTER=true, or when the hub has no chat agent to fall back to.
"""
import os
import re

from .agents.code.newproject import wants_new_project

from pydantic import BaseModel, Field
from .agents.base import AgentSpec
from .faults import swallowed
from .model_router import get_llm, TRACKER
from .progress import report
from .schedules import fold

PROMPT = """Bạn là bộ điều phối của Agent Hub.
Chọn agent phù hợp nhất. Chỉ giao nhiều agent khi yêu cầu thực sự có các phần việc độc lập;
chỉ chọn nhiều agent trong danh sách parallel-safe. Không chọn context cùng QA cho một yêu cầu thông thường.
Chỉ chọn agent làm việc với dự án (qa, search, context, code) khi yêu cầu thật sự cần đọc hoặc sửa code
của một dự án; chào hỏi, hỏi Agent Hub làm được gì, kiến thức chung, nhờ viết code mẫu và câu nối tiếp
cuộc trò chuyện thì chọn agent trò chuyện chung nếu có. Dựa vào lịch sử để hiểu câu nối tiếp.

Danh sách agent:
{catalog}
{history}
Yêu cầu của người dùng:
{request}

Trả về agent chính và có thể thêm delegate_agents (ít nhất 2 agent parallel-safe) nếu cần phối hợp.
Nếu không cần phối hợp, để delegate_agents là danh sách rỗng. Mặc định: {default}.
"""

class Route(BaseModel):
    agent: str = Field(description="Agent chính")
    delegate_agents: list[str] = Field(default_factory=list, description="Các agent độc lập có thể chạy song song")


_RESEARCH_MARKERS = (
    "tin tức", "tin mới", "tin hot", "điểm tin", "bản tin", "thời sự", "tin nóng", "tin công nghệ",
    "giá vàng", "giá xăng", "giá bitcoin", "tỷ giá", "chứng khoán", "kiểm chứng", "tin đồn",
    "có thật không", "trên mạng", "trên internet", "news", "fact check", "fact-check",
    "đang hot", "hot nhất", "hot hiện nay",
)
# "tin AI hôm nay", "cho tôi tin bóng đá tuần này"; "so sánh X và Y trên web", "tra giá … trên google"
_NEWS = re.compile(r"^(?:(?:cho (?:tôi|mình|xem)|xem|đọc|có|cập nhật)\s+)*(?:các |những )?tin\b(?! nhắn| học| tưởng| cậy).*"
                   r"\b(?:hôm nay|hôm qua|sáng nay|tối nay|tuần này|tháng này|mới nhất|gần đây|hiện nay|nóng|hot)\b")
_ASKS_WEB = re.compile(r"\b(?:tìm|tra|tra cứu|so sánh|tìm hiểu|search)\b.*\btrên (?:web|google)\b")
# "so sánh 3 thư viện requests, httpx và aiohttp": what each can do changes, so it is read on their own pages, not remembered
_COMPARE = re.compile(r"\b(?:so sánh|khác nhau giữa|khác biệt giữa)\b.*\b(?:thư viện|framework|phần mềm|nền tảng|công cụ|dịch vụ|gói cước|api của|model ai|mô hình ai)\b"
                      r"|\b(?:thư viện|framework|phần mềm|nền tảng|công cụ|dịch vụ)\b.*\bso sánh\b")
# "viết bài đăng facebook giới thiệu quán …": something to write, not something to look up (chat wrote it off to a web search)
_COMPOSE = re.compile(r"^(?:(?:hãy|bạn|giúp|cho|tôi|mình|em|ơi|ok|oke)[ ,]+)*(?:viết|soạn|sáng tác|làm|nghĩ)(?: (?:cho|giúp|hộ|giùm|tôi|mình|em|một|1|vài|\d|mấy|cái|đoạn|nội dung))*"
                      r" (?:bài (?:đăng|post|viết (?:facebook|fanpage|tiktok|instagram)|quảng cáo|giới thiệu|thơ|phát biểu)|caption|status|stt|email|mail|thư|tin nhắn|lời (?:chúc|cảm ơn|mời|xin lỗi)|thơ|slogan|đơn xin|mô tả sản phẩm)\b")
_NOT_ONLY_WRITING = re.compile(r"\b(?:mới nhất|hôm nay|hôm qua|tuần này|nghiên cứu|tra|tìm|theo (?:trang|link|nguồn)|có nguồn|trích dẫn|dữ liệu|số liệu|word|docx|excel|pdf|file|desktop|hàm|code|script|form|api|template html)\b|https?://")
_QUESTION_MARKERS = (
    "giải thích", "tại sao", "vì sao", "là gì", "như thế nào", "thế nào", "làm sao", "hoạt động",
    "dùng để", "có tác dụng", "ý nghĩa", "luồng", "kiến trúc", "explain", "how does", "what is", "why ",
    "khác gì", "khác nhau", "so sánh", "nên dùng", "có nên", "làm gì",
)
_CODE_VERBS = (
    "sửa", "fix", "thêm", "tạo", "viết", "refactor", "implement", "đổi tên", "rename", "xoá", "xóa",
    "bổ sung", "cập nhật", "nâng cấp", "tách", "gộp", "chuyển", "thay", "add ", "write ", "remove ",
)
# Verbs that produce NEW code: without a reference to the user's project, the answer is example code in chat.
_NEW_CODE_VERBS = ("viết", "tạo", "write ", "create ", "generate", "code giúp", "code cho", "cho tôi code", "ví dụ code")
# "sửa lại tọa độ … để va chạm hoạt động đúng" is an order even with a question word inside; "sửa lỗi này thế nào" asks
_ORDER = re.compile(r"^(?:(?:hãy|bạn|giúp|cho|tôi|mình|ok|oke)\s+)*(?:sửa|fix|thêm|đổi tên|xoá|xóa|bổ sung|cập nhật|refactor)\b")
# "tôi chưa tạo file đó", "đã sửa rồi": tells what was (not) done, asks for nothing
_TOLD = re.compile(r"\b(?:chưa|đã|vừa)\s+(?:được\s+)?(?:" + "|".join(v.strip() for v in _CODE_VERBS) + r")\b")
_CODE_NOUNS = (
    "hàm", "function", "class", "method", "phương thức", "test", "module", "endpoint", "api",
    "lỗi", "bug", "code", "source", "script", "decorator", "biến", "tham số", "argument", "import",
)
# Patterns that real messages kept sending to chat, which then handed them over (2 requests instead of 1).
# Keep this list short: anything not clear-cut stays with chat, which decides with the conversation in view.
# 2. "giải thích dự án hiện tại", "đọc dự án D:\\...", "dự án này cần thêm chức năng gì" -> qa
_PROJECT_REF = re.compile(r"\b(?:dự án|đồ án|project)\s+(?:này|hiện tại|đang mở|của (?:tôi|mình))"
                          r"|\b(?:đọc|phân tích|giải thích|tóm tắt)\s+(?:sơ\s+|qua\s+)?(?:dự án|đồ án|project)"
                          r"|\bhiện\s+(?:tại\s+)?(?:dự án|đồ án|project)")
_READ_VERBS = ("đọc", "phân tích", "giải thích", "tóm tắt")
# Vietnamese questions often end with a particle instead of "?": "dự án này cần thêm chức năng gì cho …"
_ASKS = re.compile(r"\b(?:gì|chưa|không|sao|nào)\b(?:\s+(?:cho|vậy|thế|bây giờ|hiện nay|ạ|nhỉ)\b[^?]*)?\s*[.!]*$")
# 3. "cải thiện game thành 3D", "biến game thành phiên bản 3D" -> code
_UPGRADE_VERBS = ("cải thiện", "nâng cấp", "làm lại", "viết lại", "biến ", "thành phiên bản", "thành 3d")
_APP_NOUNS = ("game", "giao diện", "app", "ứng dụng", "web", "trang", "dự án", "đồ án", "phiên bản")
_CODE_FILE = re.compile(r"\b[\w/.-]+\.(?:py|js|ts|tsx|jsx|go|rs|java|kt|cs|cpp|c|h|rb|php|sql|toml|ya?ml|json)\b")
_URL = re.compile(r"https?://\S+", re.IGNORECASE)
_LOCAL_URL = re.compile(r"(?<![\w.])(?:https?://)?(?:localhost|127\.0\.0\.1|\[::1\]|[\w-]+\.localhost)(?::\d+)?\b",
                        re.IGNORECASE)
_BROWSE_WORDS = ("chụp màn hình", "chụp trang", "screenshot", "console", "giao diện", "bản mobile", "trên điện thoại",
                 "responsive", "bấm thử", "click thử", "mở thử", "trình duyệt", "browser")
# Work to do on a page (not reading it): with a link, or "trên trang / trên web …"
_WEB_WORK = re.compile(r"\b(?:điền|nhập)\b[^.?!]{0,40}\b(?:form|biểu mẫu|đơn|khảo sát|thông tin)\b|\bđăng ký\b|\bđặt (?:lịch|bàn|chỗ|vé|phòng)\b"
                       r"|\b(?:nộp|gửi) (?:form|đơn|biểu mẫu)\b")
_EXPORT = re.compile(r"\b(?:xuất|lưu|tạo|gửi|ghi|xuat|luu)\b.{0,30}\b(?:excel|xlsx|csv)\b")
_FILE_WORD = re.compile(r"\b(?:file|tệp|bảng|tep|bang)\b")
_DATA_FILE = re.compile(r"[\w\-]\.(?:csv|tsv|xlsx|xlsm)\b", re.IGNORECASE)
_DATA_WORDS = ("phân tích", "thống kê", "tổng", "trung bình", "đếm", "bao nhiêu", "biểu đồ", "top ", "cao nhất",
               "thấp nhất", "nhiều nhất", "ít nhất", "chạy nhất", "lớn nhất", "nhỏ nhất", "theo tháng", "theo năm", "theo ngày", "theo quý", "tổng quan",
               "dữ liệu", "số liệu", "analy", "average", "total", "chart", "plot", "summar")
# The whole message is one folder path (the most frequent real message: "D:\code\my-project"): context agent
_PATH_ONLY = re.compile(r"""^["'`]?((?:[a-z]:[\\/]|[\\/]|~[\\/])[^"'`\n]*?)["'`]?\s*$""", re.IGNORECASE)


def _is_code_config(text: str) -> bool:
    words = text.split()
    if not words or words[0] not in {"config", "settings"}:
        return False
    if len(words) == 1:
        return True
    from dataclasses import fields
    from .agents.code.settings import CodeSettings
    return words[1].split("=")[0].replace("-", "_") in {f.name for f in fields(CodeSettings)} | {"reset"}


# A message that is only a command line (what people paste from a README): run it, never ask Gemini about it.
_COMMAND_LINE = re.compile(
    r"^(?:\$\s+)?(?:pytest|py\.test"
    r"|python3?(?:\.exe)?\s+(?:-m\s+[\w.]+|[\w./\\-]+\.py)"
    r"|pip3?\s+install|(?:npm|pnpm|yarn|bun)\s+(?:test|start|install|i|ci|run\s+[\w:.-]+|run-script\s+[\w:.-]+)"
    r"|npx\s+[\w@./-]+|node\s+[\w./-]+\.[cm]?js|go\s+(?:build|run|test|vet|mod)|cargo\s+(?:build|run|test|check|clippy)"
    r"|dotnet\s+(?:build|run|test|restore))(?:\s+[^\n?]*)?$"
    r"|^(?:make|mvn|gradle|\./gradlew|\./mvnw)(?:\s+[\w:.=-]+)?$"
    r"|^(?:chạy|chay|run)\s+(?:các\s+|cac\s+|the\s+|all\s+)?(?:unit\s+)?(?:tests?|build)"
    r"(?:\s+(?:giúp|giup|đi|di|nhé|nhe|cho)(?:\s+(?:tôi|toi|mình|minh|em))?)?$", re.IGNORECASE)


def _is_command_line(text: str) -> bool:
    text = text.strip()
    if not text or "\n" in text or len(text) > 200 or not _COMMAND_LINE.match(text):
        return False
    return not _VI_TEXT.search(text) or text.casefold().startswith(("chạy", "chay"))


_VI_TEXT = re.compile(r"[ăâđêôơưàảãáạằẳẵắặầẩẫấậèẻẽéẹềểễếệìỉĩíịòỏõóọồổỗốộờởỡớợùủũúụừửữứựỳỷỹýỵ]", re.IGNORECASE)


def _is_folder_path(text: str) -> bool:
    match = _PATH_ONLY.match(text.strip())
    if not match:
        return False
    try:
        from pathlib import Path
        return Path(match.group(1).strip()).expanduser().is_dir()
    except (OSError, ValueError):
        return False
# Git requests that start the message: "commit và push", "push code lên", "tạo nhánh x", "mở pr"
_GIT = re.compile(r"^(?:hãy\s+|giúp\s+(?:tôi\s+|mình\s+)?|làm ơn\s+)?(?:git\s+)?"
                  r"(?:commit\b|push\b|(?:tạo|mở|open|create)\s+(?:một\s+)?(?:pr|pull request|nhánh|branch)\b|"
                  r"(?:chuyển|switch)\s+(?:sang\s+)?(?:nhánh|branch)\b|git\s+(?:status|diff|log|merge)\b|"
                  r"(?:gộp|merge)\s+(?:nhánh|branch)\b)")
_SEARCH_PREFIXES = ("tìm hàm", "tìm class", "tìm chỗ", "tìm nơi", "tìm file", "tìm chuỗi", "find ", "where is ")
_FOLLOW_UPS = {"tiếp", "tiếp tục", "làm tiếp", "sửa tiếp", "thêm nữa", "continue", "go on", "tiếp đi",
               "làm tiếp đi", "ok tiếp", "tiếp tục đi"}
# Small talk and questions about the hub itself.
_SMALL_TALK = re.compile(
    r"^(?:xin\s+)?(?:chào|chao|hello|hi|hey|alo|yo)\b|^(?:cảm\s*ơn|cám\s*ơn|thanks?|thank\s+you|tks|ok|oke|okay|"
    r"tuyệt|hay\s+quá|good|great|bye|tạm\s+biệt)\b", re.IGNORECASE)
_ABOUT_HUB = ("bạn là ai", "bạn làm được", "bạn có thể", "bạn có khả năng", "bạn biết", "bạn giúp", "giúp được gì", "làm được gì",
              "dùng thế nào", "sử dụng thế nào", "hướng dẫn sử dụng", "có những lệnh", "lệnh nào", "agent hub là gì",
              "agent hub làm", "who are you", "what can you", "can you ")
# "bạn có thể sửa lỗi … không?", "ok, giá vàng hôm nay": a polite start; what follows is the message
_GREETING = re.compile(r"^(?:(?:(?:xin )?(?:chào|chao)|hello|hi|hey|alo|cảm\s*ơn|cám\s*ơn|thanks?|thank you|tks|ok|oke|okay|tuyệt(?: vời)?(?! đối)|hay quá)"
                       r"(?: (?:bạn|em|anh|nhé|nha|nhiều|rồi))*[\s,.!]+)+(?=\S)")
_ASKED_NICELY = re.compile(r"^(?:bạn|em) (?P<order>giúp)(?: (?:tôi|mình|em|tui|cho))+ |^(?:bạn|em) (?:có thể|có biết|biết|giúp)(?: (?:giúp|hộ|cho))?(?: (?:tôi|mình|em|tui))?(?: biết)? "
                           r"|^can you (?:please |help me )?")
_NICE_END = re.compile(r"\s*(?:được )?(?:không|ko|hông)(?: (?:vậy|ạ|nhỉ|bạn))?\s*\?*$|\s*\?+$")
# The message is about the user's own code: a project word, "this", a file name or an identifier.
_PROJECT_WORDS = ("dự án", "project", "repo", "codebase", "mã nguồn", "source code", "trong code", "của tôi",
                  "của mình", "này", "đang mở", "file ")
_IDENTIFIER = re.compile(r"`[^`]+`|\b[A-Za-z]+_\w+\b|\b[a-z]+[A-Z]\w*\b|\b\w+\(\)"
                         r"|\b(?:hàm|class|function|method|module|biến)\s+(?!(?i:python|javascript|js|typescript|ts|java|kotlin|swift|go|golang|rust|php|ruby|sql|bash|c|cpp|csharp|excel|vba|react)\b)[A-Za-z_][A-Za-z0-9_]*\b(?![À-ỹ])")
# Data the interfaces append after the user's words (editor context, attachments, image text).
_APPENDED = re.compile(r"\n\s*\n\[(?:VS Code\]|Tệp đính kèm|Nội dung ảnh đính kèm)")


def _has(text: str, markers) -> bool:
    return any(marker in text for marker in markers)


def user_words(text: str) -> str:
    """The user's own words, without the editor/attachment blocks interfaces append (routing ignores them)."""
    match = _APPENDED.search(text or "")
    return (text[:match.start()] if match else text or "").strip()


def _mentions_mcp(text: str) -> bool:
    """The message names an enabled MCP server ("github", "postgres"...) or says "mcp": the chat agent has the tools."""
    if re.search(r"\bmcp\b", text):
        return True
    try:
        from .tools.mcp_client import enabled_servers
        names = [n.casefold() for n in enabled_servers() if len(n) >= 3]
    except Exception:
        swallowed()
        return False
    shapes = [re.escape(n).replace("\\-", "[ -]") for n in names]                          # hugging-face: "Hugging Face" too
    return any(re.search(rf"(?<![\w.-]){shape}(?![\w-])", text) for shape in shapes)


def _bare(original: str) -> tuple[str, bool]:
    """(the message without its polite start, was the hub asked nicely): ("", …) when nothing else is said. A few words
    after "bạn có thể" ask what the hub can do ("bạn có thể sửa code không"), more of them name a piece of work."""
    text = original.casefold()
    greeting = _GREETING.match(text)
    begin = greeting.end() if greeting and len(text) == len(original) else 0
    nicely = _ASKED_NICELY.match(text[begin:]) if len(text) == len(original) else None
    if nicely:
        rest = _NICE_END.sub("", original[begin + nicely.end():])
        return (rest, True) if nicely["order"] or len(rest.split()) >= 4 else ("", False)
    return (original[begin:], False) if begin else ("", False)


_TABLE_TALK = frozenset(fold(" ".join(_DATA_WORDS) + """ theo của cho các những này đó thì là sao còn và với từ đến trong ra xem vẽ lại thêm hơn nữa đi tôi mình giúp hãy bạn ai nào gì có
    không được bao mỗi từng số lượng dòng cột bảng giá trị file cái mấy mua bán ngày tháng năm quý tuần doanh thu lợi nhuận chi phí khu vực sản phẩm khách hàng đơn nhân viên cửa
    kết quả so sánh sắp xếp tăng giảm dần lớn nhỏ cuối đầu tiên tỷ lệ phần trăm the of by for me show what is how many and in per"""
                           ).split())


def _off_the_table(text: str, talk: str) -> bool:
    """"có bao nhiêu tỉnh ở việt nam" right after /data: no word of it is a column (``talk``: their names; "" = unknown)."""
    if not talk:
        return False
    plain = text.isascii()
    columns = {w for w in re.findall(r"[^\W_]+", talk.casefold())}
    columns |= {fold(w) for w in columns} if plain else set()
    said = [w for w in re.findall(r"[^\W_]+", text) if not w.isdigit() and fold(w) not in _TABLE_TALK]
    return bool(said) and not any(w in columns or fold(w) in columns for w in said)


def _names_a_table(text: str) -> bool:
    """A question about numbers that names a table in Documents, Downloads or Desktop without its ending."""
    if _DATA_FILE.search(text) or not _FILE_WORD.search(text) or not _has(text, _DATA_WORDS) or _has(text, _CODE_VERBS) or _CODE_FILE.search(text):
        return False
    from .agents.data.agent import tables_named
    return bool(tables_named(text)[0])


def _is_data_question(text: str, last_agent: str | None, talk: str = "") -> bool:
    if _has(text, _CODE_VERBS) or _CODE_FILE.search(text):
        return False                    # "sửa hàm đọc data.csv trong loader.py" is code work
    if _DATA_FILE.search(text):
        return _has(text, _DATA_WORDS) or len(text.split()) <= 3     # "sales.xlsx" alone: its overview
    return last_agent == "data" and _has(text, _DATA_WORDS) and not _URL.search(text) and not _off_the_table(text, talk)


# "game", "code hiện tại", "dự án của tôi": the user's own program, not a general question ("lỗi 404 là gì")
_OWN_WORK = re.compile(r"\b(?:game|code|mã nguồn|dự án|project|app|ứng dụng|chương trình|web|trang|tool|bot|script)\b"
                       r"|\b(?:hiện tại|của tôi|của mình|này)\b|\.\w{1,4}\b", re.IGNORECASE)


# Words of the computer and its players, not of a program being written (outside a run of code work)
_COMPUTER = re.compile(r"\b(?:youtube|video|nhac|bai hat|am luong|trinh duyet|chrome|may tinh|tab|phim)\b")


# "ừ sửa đi", "thêm nút đổi màu nền", "à thôi bỏ cái sửa tên đi": the next step of the program just worked on. Verbs that
# are as often about something else (viết, chuyển, dịch …) are left to the other rules. On accent-free text.
_NEXT_STEP = re.compile(
    r"^(?:(?:u|uh|um|uk|ok|oke|okay|vay|roi|a|thoi|the|gio|bay gio|hay|ban|giup|cho|toi|minh|em|duoc|nhe|con)[\s,.!]+)*"
    r"(?:(?:them|sua|fix|bo|xoa|go|chinh|tach|gop|cai thien|nang cap)\b(?! qua\b)|doi\b(?! \d)"
    r"|lam (?:lai|tiep|luon|di|no|cho (?:no|trang|game|app|nut|chu|web))\b|cho (?:no|nut|trang|game|chu)\b)")
_OTHER_WORK = re.compile(r"\b(?:nhac nho|lich|hen gio|bao thuc|ghi nho|tri nho|email|gmail|bai van|doan van|bai tho|chinh ta"
                         r"|tieng anh|usd|vnd|tin tuc|thoi tiet)\b")


_LOG_LINE = re.compile(r"Traceback \(most recent|^\s*File \".+\", line \d+|^\S*(?:Error|Exception)\b.*:|\b(?:ERROR|FATAL|WARN(?:ING)?|LOG|INFO|DEBUG)\b[: \]]|\bexited with code\b|"
                       r"\bat [\w.$<>]+ ?\(|^\S+\s+\| |\d{4}-\d\d-\d\d[ T]\d\d:\d\d|\berror\[E\d+\]|npm ERR!|\bpanic:")
_EXPLAIN = re.compile(r"\b(?:nguyen nhan|tai sao|vi sao|la sao|la gi|giai thich|noi|cho biet|phan tich|doc|xem|bi gi|loi gi|cach sua|sua (?:sao|the nao|nhu nao))\b")
_FIX_IT = re.compile(r"\bsua (?:giup|gium|ho|luon|di|cho|lai|loi nay|no|code)\b|\b(?:fix it|tu sua)\b")


def pasted_log(request: str) -> bool:
    """A log or traceback pasted with "nguyên nhân là gì, sửa sao": something to explain, wherever it comes from; no project is needed."""
    lines = [line for line in user_words(request).splitlines() if line.strip()]
    marks = [bool(_LOG_LINE.search(line)) for line in lines]
    if len(lines) < 3 or sum(marks) < 2:
        return False
    own = " ".join(fold(" ".join(line for line, mark in zip(lines, marks) if not mark and len(line) < 300)).split())
    return bool(_EXPLAIN.search(own)) and not _FIX_IT.search(own)


_TOGETHER = re.compile(r"^\s*(?:(?:hãy|bạn|giúp|tôi|mình)\s+)*(?:cùng lúc|đồng thời|song song|một lúc)?[\s,]*(?:làm|chạy|xử lý)?(?:\s+(?:cho|giúp)(?:\s+(?:tôi|mình))?)?(?:\s+(?:cùng lúc|đồng thời|song song|một lúc))?"
                       r"\s*(?:\d|hai|ba|bốn|mấy|các|những)\s+(?:việc|thứ|yêu cầu|câu)(?:\s+(?:này|sau|cùng lúc|song song|đồng thời|giúp tôi|nhé|cho tôi))*\s*[:：]\s*(?P<list>.+)$", re.IGNORECASE | re.DOTALL)


def several(request: str) -> list[str]:
    """"cùng lúc làm 3 việc: A, B, và C" → [A, B, C]; [] when it is one thing."""
    found = _TOGETHER.match(user_words(request))
    if not found:
        return []
    text = found["list"].strip(" .")
    numbered = [p.strip(" .;,-\n") for p in re.split(r"(?:^|\s)(?:\(?\d[.)]|-)\s+", text) if p.strip(" .;,-\n")]
    parts = numbered if len(numbered) > 1 else [p.strip(" .") for p in re.split(r"\s*[;,\n]\s*(?:và\s+)?|\s+và\s+(?=(?:tìm|giải thích|tra|tóm tắt|nói|cho|so sánh|liệt kê|xem|kiểm tra|dịch|viết)\b)", text) if p.strip(" .")]
    return parts if 2 <= len(parts) <= 5 and all(len(p.split()) >= 2 for p in parts) else []


def _part_agent(part: str, names: list[str], in_project: bool) -> str:
    """The agent of one part: there is no second chance to hand over, so news goes to the web at once."""
    from .agents.research.controller.planner import detect_intent
    chosen = keyword_route(part, names, None, in_project)
    if chosen in {None, "chat"} and "research" in names and detect_intent(part) in {"digest", "verify"}:
        return "research"
    return chosen or "chat"


def _goes_on(text: str, last_agent: str | None, in_project: bool) -> bool:
    said = " ".join(fold(text).split())
    return (last_agent == "code" or in_project and last_agent in {"qa", "search", "run"}) and len(said) <= 600 \
        and bool(_NEXT_STEP.match(said)) and not _COMPUTER.search(said) and not _OTHER_WORK.search(said)


def _broken_work(text: str, last_agent: str | None, in_project: bool) -> bool:
    """"vẫn không ăn được táo", "nút bấm không có gì": the program being worked on does not do what it should."""
    from .agents.code.followup import complains
    if last_agent != "code" and not in_project or _COMPUTER.search(fold(text)) and not _OWN_WORK.search(text):
        return False
    return complains(text)


_WRITES_CODE = re.compile(r"\b(?:viết|tạo|code|thêm|sửa|cài đặt|implement|dựng|làm)\b(?P<what>.*)$")
_CODE_THING = re.compile(r"\b(?:code|hàm|script|class|module|chương trình|endpoint|thuật toán)\b")


def _studies_then_codes(original: str, in_project: bool) -> bool:
    """Something to read on the web, and code to write from it. Both words in one sentence are one job, not a choice between
    two agents. Code is a file with its name, or in a project also "hàm", "script"…; a report or a post is not."""
    from .agents.code.vague import to_look_up
    if not to_look_up(original):
        return False
    then = re.search(r"\b(?:rồi|xong|sau đó|và|dựa)\b(.*)|[,;.]\s*(.*)", original.casefold())
    written = _WRITES_CODE.search((then[1] or then[2] or "") if then else "")
    return bool(written and (_CODE_FILE.search(written["what"]) or in_project and _CODE_THING.search(written["what"])))


def keyword_route(request: str, names: list[str], last_agent: str | None = None, in_project: bool = False, talk: str = "") -> str | None:
    """Python routing for unambiguous messages; ``None`` means "ask the LLM".

    Only one kind of work may match: a message that looks like both research and code
    (or code and a question) is left to the LLM, which can also delegate in parallel.
    With a `chat` agent, small talk, questions about the hub and general (not project) code questions
    go there instead of the project agents. ``in_project``: the session belongs to a project (hub.projects), so code
    words are about its code. ``talk``: the columns of the table being talked about.
    """
    original = " ".join(user_words(request).split())
    text = original.casefold()
    if not text:
        return None
    if text.rstrip(" .!") in _FOLLOW_UPS and last_agent in names:
        return last_agent
    bare, _nicely = _bare(original)
    if bare and "chat" in names and (found := keyword_route(bare, names, last_agent, in_project, talk)) not in {None, "chat"}:
        return found                    # "bạn có thể sửa lỗi trong hàm main không?", "ok giá vàng hôm nay"
    if "manager" in names:
        from .agents.manager.words import wants_manager
        if wants_manager(original):
            return "manager"            # "tra …, lưu ra file rồi nhắc tôi …", "nhờ 2 agent cùng tra … rồi so"
    if "chat" in names and pasted_log(request):
        return "chat"                   # "đọc log này rồi nói nguyên nhân và cách sửa": explained, nothing is edited
    if "code" in names and (last_agent == "code" or in_project and last_agent in {None, "run", "qa", "search"}):
        from .agents.code.followup import wants_undo
        if wants_undo(original):
            return "code"               # "thôi trả lại như cũ đi": the last change is taken back (0 requests)
    if "context" in names and _is_folder_path(user_words(request)):
        return "context"                # a pasted project folder alone: build its PROJECT_CONTEXT (0 requests)
    if "code" in names and _is_code_config(text):
        return "code"                   # "config max_context_chars 60000": the Code Agent's own settings
    if "run" in names and _is_command_line(user_words(request)):
        return "run"                    # "pytest -x", "npm run build", "pip install -e .": run it (0 requests)
    if "run" in names and (in_project or last_agent in {"code", "run"}):
        from .agents.run.plan import wants_how, wants_try
        if wants_try(text) or wants_how(text) and not _COMPUTER.search(fold(text)):
            return "run"                # "chạy thử xem", "code này chạy sao": the program of this project (0 requests)
    if "web" in names and _URL.search(text) and _WEB_WORK.search(text) and not _CODE_FILE.search(text) \
            and not re.search(r"^\s*(?:tóm tắt|đọc|giải thích|dịch)\b|\b(?:cách|hướng dẫn|tìm hiểu|là gì)\b|\?", text):
        return "web"                    # "điền form https://… giúp tôi": asks before it sends anything
    if "pc" in names and not _URL.search(text):
        from .agents.pc.apps import split
        if not _DATA_FILE.search(text) and split(original) and not (in_project and _has(text, _CODE_NOUNS)):
            from .write_into import for_chat
            if "chat" in names and for_chat(original):
                return "chat"           # "mở word rồi viết một bài thơ": it thinks of the text, /viet writes it into a new page
            return "pc"                 # "vào PMT Studio tạo video …": a program on this computer, when there is one
    if "task" in names and not _URL.search(text):
        from .agents.task.words import wants_task
        if wants_task(original, in_project):
            return "task"               # "sắp xếp thư mục downloads", "đổi tên các ảnh …": files of this computer, not of a project
    if "browse" in names and (_LOCAL_URL.search(text) and not _CODE_FILE.search(text) and not _has(text, _CODE_VERBS)
                              or _URL.search(text) and _has(text, _BROWSE_WORDS)):
        return "browse"                 # "kiểm tra localhost:5173", "chụp màn hình https://…" (0 requests)
    if "data" in names and last_agent == "data" and _EXPORT.search(text):
        return "data"                   # "xuất ra excel cho tôi": the table just worked out
    if "data" in names and _names_a_table(text):
        return "data"                   # "trong documents có file ban hang, tính tổng doanh thu theo khu vực"
    if "data" in names and _is_data_question(text, last_agent, talk):
        return "data"                   # "phân tích sales.xlsx", or "tổng doanh thu theo tháng" right after /data
    chat = "chat" in names
    file_or_ident = bool(_CODE_FILE.search(text) or _IDENTIFIER.search(original))
    small_talk = len(text.split()) <= 8 and _SMALL_TALK.match(text) and not _has(text, _CODE_VERBS) \
        and not ("code" in names and _goes_on(text, last_agent, in_project))         # "ok làm đi" after a code answer
    if chat and not file_or_ident and small_talk:      # "ok sửa luôn đi" is a follow-up, not small talk
        return "chat"
    if chat and not file_or_ident and _has(text, _ABOUT_HUB):
        return "chat"
    if chat and _mentions_mcp(text):
        return "chat"                   # "xem issue mới trên github": a connected MCP server has the tools
    if "git" in names and _GIT.search(text) and "?" not in text:
        return "git"                    # "commit và push", "tạo nhánh feature/x", "mở pull request"
    if "chat" in names and _COMPOSE.search(text) and not _NOT_ONLY_WRITING.search(text) and not _has(text, _RESEARCH_MARKERS):
        return "chat"
    if "code" in names and not _URL.search(text) and _broken_work(text, last_agent, in_project):
        return "code"                   # a complaint is work, not a question: evidence first, then the fix
    if "code" in names and wants_new_project(original):
        return "code"                   # "làm cho tôi game rắn ở desktop": build a new project
    if "code" in names and not _URL.search(text) and _studies_then_codes(original, in_project):
        return "code"                   # "nghiên cứu … trên mạng rồi viết file a.py": it reads the web first, then writes the file
    if "code" in names and _OWN_WORK.search(text):
        from .agents.code.diagnose import wants_diagnosis
        if wants_diagnosis(text) and not re.match(r"\s*(?:tại sao|vì sao|sao)\b", text):
            return "code"               # ("tại sao import này lỗi?" stays a question: QA explains it)               # "kiểm tra xem game bị lỗi gì": find the real errors, then fix (not /run)
    kinds: set[str] = set()
    if "research" in names and (_has(text, _RESEARCH_MARKERS) or _URL.search(text) or _NEWS.search(text)
                                or _ASKS_WEB.search(text) or _COMPARE.search(text) and last_agent != "data" and not _PROJECT_REF.search(text)):
        kinds.add("research")           # a pasted link is read and summarized by the research agent
    if "search" in names and text.startswith(_SEARCH_PREFIXES):
        kinds.add("search")
    code_like = _has(text, _CODE_NOUNS) or bool(_CODE_FILE.search(text))
    question = "?" in text or _has(text, _QUESTION_MARKERS)
    if question and "?" not in text and _ORDER.search(text) and not _ASKS.search(text):
        question = False
    about_project = in_project or file_or_ident or _has(text, _PROJECT_WORDS)
    if "qa" in names and _PROJECT_REF.search(text) \
            and (question or _ASKS.search(text) or _has(text, _READ_VERBS)) \
            and "research" not in kinds:
        kinds.add("qa")                 # a question about the project itself, even without code words
    elif "code" in names and not question and _has(text, _UPGRADE_VERBS) and _has(text, _APP_NOUNS):
        kinds.add("code")               # "cải thiện game thành 3D": a feature request on a project
    elif "code" in names and code_like and not question and _has(_TOLD.sub(" ", text), _CODE_VERBS):
        if chat and not about_project and _has(text, _NEW_CODE_VERBS):
            kinds.add("chat")           # "viết hàm đảo ngược chuỗi": example code, not an edit of a project
        else:
            kinds.add("code")
    elif "qa" in names and question and code_like and "research" not in kinds:
        kinds.add("qa" if about_project or not chat else "chat")
    if not kinds and "code" in names and not (question or _ASKS.search(text)) and _goes_on(text, last_agent, in_project):
        return "code"                   # it knows the conversation and its last change (agents/code/followup.py)
    return kinds.pop() if len(kinds) == 1 else None


def keyword_routing_enabled() -> bool:
    return os.getenv("HUB_KEYWORD_ROUTER", "true").strip().lower() not in {"0", "false", "no", "off"}


def llm_router_enabled() -> bool:
    """Spend a Gemini request on routing ambiguous messages (off: they go to chat, which can hand off)."""
    return os.getenv("HUB_LLM_ROUTER", "false").strip().lower() in {"1", "true", "yes", "on"}


def _last_agent(state) -> str | None:
    for message in reversed(state.get("messages", [])):
        if getattr(message, "type", "") == "ai" and getattr(message, "name", None):
            return message.name
    return None


def _columns(state) -> str:
    """The column names of the table this chat works on, when it is still in memory."""
    remembered = state.get("active_dataset") or {}
    if not remembered.get("path"):
        return ""
    from .agents.data.agent import known_columns
    return " ".join(known_columns(remembered["path"]))


def _last_user_text(state) -> str:
    for m in reversed(state.get("messages", [])):
        if getattr(m, "type", "") == "human":
            return m.content if isinstance(m.content, str) else str(m.content)
    return ""


def _history_block(state) -> str:
    from .agents.qa.history import render_history
    block = render_history(state, max_turns=3, total_chars=1500)
    return f"\nLịch sử gần đây (để hiểu câu nối tiếp):\n{block}\n" if block else ""


def make_supervisor(agents: list[AgentSpec], llm_factory=get_llm):
    from .agents.chat import rework
    from .agents.code.vague import which_file
    from .projects import bound_root
    from .registry import DEFAULT_AGENT
    names = [a.name for a in agents]
    default = DEFAULT_AGENT if DEFAULT_AGENT in names else names[0]
    safe_names = {a.name for a in agents if a.parallel_safe}
    catalog = "\n".join(f"- {a.name} (parallel-safe={a.parallel_safe}): {a.description}" for a in agents)

    handoff_targets = [n for n in names if n != "chat"]

    def supervisor(state) -> dict:
        source, out = route(state)
        TRACKER.note_route(source, out["next"])
        return {"handoff": "", "handoff_task": "", "handoff_targets": [], "jobs": [], **out}

    def route(state) -> tuple[str, dict]:
        """(how it was routed, state update); the source goes to the turns log (hub.usage.record_turn)."""
        forced = state.get("forced")
        if forced in names:
            return "forced", {"next": forced, "delegated": []}
        said = user_words(_last_user_text(state))
        request = said.lower()
        # Deterministic shortcuts for explicit utility requests avoid spending a routing call.
        if "context" in names and request.startswith(("context ", "tạo context", "tạo project context", "generate context")):
            return "prefix", {"next": "context", "delegated": []}
        if "search" in names and request.startswith(("search ", "tìm trong source", "tìm kiếm trong code", "grep ")):
            return "prefix", {"next": "search", "delegated": []}
        if "research" in names and request.startswith((
            "research ", "reseach ", "reserch ", "web research", "tìm kiếm web", "tìm tin tức",
            "tin tức ", "tìm thông tin trên internet", "tìm kiếm trên internet"
        )):
            return "prefix", {"next": "research", "delegated": []}
        if len(agents) == 1:
            return "single", {"next": names[0], "delegated": []}
        if "chat" in names and rework.applies(said, state):
            return "keyword", {"next": "chat", "delegated": [], "handoff_targets": []}
        if "code" in names and which_file(said, state.get("messages", [])[:-1]):
            return "keyword", {"next": "code", "delegated": []}      # "sửa cái file đó": nothing was talked about yet, it asks which one
        if keyword_routing_enabled() and (parts := several(said)):
            from .orchestrator import READS
            free = [n for n in names if n in READS]
            jobs = [{"agent": _part_agent(p, names, bound_root() is not None), "text": p} for p in parts]
            if all(j["agent"] in free for j in jobs):        # only looking and answering: these do not wait for a yes
                return "keyword", {"next": "orchestrator", "delegated": [j["agent"] for j in jobs], "jobs": jobs}
        if keyword_routing_enabled():
            chosen = keyword_route(said, names, _last_agent(state), in_project=bound_root() is not None, talk=_columns(state))
            if chosen:
                follow_up = " ".join(said.casefold().split()).rstrip(" .!") in _FOLLOW_UPS
                # "bạn có thể … không?" that no rule knows: chat answers, and may hand over what turns out to be work
                free = chosen == "chat" and _bare(" ".join(said.split()))[1]
                return ("follow_up" if follow_up else "keyword"), {"next": chosen, "delegated": [], "handoff_targets": handoff_targets if free else []}
        if "chat" in names and not llm_router_enabled():
            return "chat", {"next": "chat", "delegated": [], "handoff_targets": handoff_targets}
        shown = said
        if said != _last_user_text(state).strip():
            shown += "\n(Tin nhắn có kèm ngữ cảnh từ giao diện: file đang mở / đoạn code đang chọn / tệp đính kèm.)"
        prompt = PROMPT.format(catalog=catalog, request=shown, default=default, history=_history_block(state))
        report("Đang chọn agent phù hợp…")
        try:
            router = llm_factory("supervisor")
        except TypeError:  # backward compatibility for injected test/custom factories
            router = llm_factory()
        picked = router.with_structured_output(Route).invoke(prompt)
        TRACKER.mark_routing()
        selected = list(dict.fromkeys(n for n in getattr(picked, "delegate_agents", []) if n in safe_names))
        if len(selected) >= 2:
            return "llm", {"next": "orchestrator", "delegated": selected}
        return "llm", {"next": picked.agent if picked.agent in names else default, "delegated": []}
    return supervisor
