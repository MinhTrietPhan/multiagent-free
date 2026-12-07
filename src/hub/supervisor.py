"""Supervisor planning: route to one agent or delegate independent work to safe subagents.

Routing costs a Gemini request, so clear-cut messages are routed by Python first
(Vietnamese/English keyword rules, plus "continue" follow-ups to the agent that answered
last). The LLM only sees requests the rules cannot classify or that mix several kinds of work.
"""
import os
import re

from pydantic import BaseModel, Field
from .agents.base import AgentSpec
from .model_router import get_llm, TRACKER
from .progress import report

PROMPT = """Bạn là bộ điều phối của Agent Hub.
Chọn agent phù hợp nhất. Chỉ giao nhiều agent khi yêu cầu thực sự có các phần việc độc lập;
chỉ chọn nhiều agent trong danh sách parallel-safe. Không chọn context cùng QA cho một yêu cầu thông thường.

Danh sách agent:
{catalog}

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
)
_QUESTION_MARKERS = (
    "giải thích", "tại sao", "vì sao", "là gì", "như thế nào", "thế nào", "làm sao", "hoạt động",
    "dùng để", "có tác dụng", "ý nghĩa", "luồng", "kiến trúc", "explain", "how does", "what is", "why ",
)
_CODE_VERBS = (
    "sửa", "fix", "thêm", "tạo", "viết", "refactor", "implement", "đổi tên", "rename", "xoá", "xóa",
    "bổ sung", "cập nhật", "nâng cấp", "tách", "gộp", "chuyển", "thay", "add ", "write ", "remove ",
)
_CODE_NOUNS = (
    "hàm", "function", "class", "method", "phương thức", "test", "module", "endpoint", "api",
    "lỗi", "bug", "code", "source", "script", "decorator", "biến", "tham số", "argument", "import",
)
_CODE_FILE = re.compile(r"\b[\w/.-]+\.(?:py|js|ts|tsx|jsx|go|rs|java|kt|cs|cpp|c|h|rb|php|sql|toml|ya?ml|json)\b")
_URL = re.compile(r"https?://\S+", re.IGNORECASE)
_SEARCH_PREFIXES = ("tìm hàm", "tìm class", "tìm chỗ", "tìm nơi", "tìm file", "tìm chuỗi", "find ", "where is ")
_FOLLOW_UPS = {"tiếp", "tiếp tục", "làm tiếp", "sửa tiếp", "thêm nữa", "continue", "go on", "tiếp đi",
               "làm tiếp đi", "ok tiếp", "tiếp tục đi"}


def _has(text: str, markers) -> bool:
    return any(marker in text for marker in markers)


def keyword_route(request: str, names: list[str], last_agent: str | None = None) -> str | None:
    """Python routing for unambiguous messages; ``None`` means "ask the LLM".

    Only one kind of work may match: a message that looks like both research and code
    (or code and a question) is left to the LLM, which can also delegate in parallel.
    """
    text = " ".join((request or "").casefold().split())
    if not text:
        return None
    if text.rstrip(" .!") in _FOLLOW_UPS and last_agent in names:
        return last_agent
    kinds: set[str] = set()
    if "research" in names and (_has(text, _RESEARCH_MARKERS) or _URL.search(text)):
        kinds.add("research")           # a pasted link is read and summarized by the research agent
    if "search" in names and text.startswith(_SEARCH_PREFIXES):
        kinds.add("search")
    code_like = _has(text, _CODE_NOUNS) or bool(_CODE_FILE.search(text))
    question = text.endswith("?") or _has(text, _QUESTION_MARKERS)
    if "code" in names and code_like and not question and _has(text, _CODE_VERBS):
        kinds.add("code")
    elif "qa" in names and question and code_like and "research" not in kinds:
        kinds.add("qa")
    return kinds.pop() if len(kinds) == 1 else None


def keyword_routing_enabled() -> bool:
    return os.getenv("HUB_KEYWORD_ROUTER", "true").strip().lower() not in {"0", "false", "no", "off"}


def _last_agent(state) -> str | None:
    for message in reversed(state.get("messages", [])):
        if getattr(message, "type", "") == "ai" and getattr(message, "name", None):
            return message.name
    return None


def _last_user_text(state) -> str:
    for m in reversed(state.get("messages", [])):
        if getattr(m, "type", "") == "human":
            return m.content if isinstance(m.content, str) else str(m.content)
    return ""


def make_supervisor(agents: list[AgentSpec], llm_factory=get_llm):
    names = [a.name for a in agents]
    safe_names = {a.name for a in agents if a.parallel_safe}
    catalog = "\n".join(f"- {a.name} (parallel-safe={a.parallel_safe}): {a.description}" for a in agents)

    def supervisor(state) -> dict:
        forced = state.get("forced")
        if forced in names:
            return {"next": forced, "delegated": []}
        request = _last_user_text(state).strip().lower()
        # Deterministic shortcuts for explicit utility requests avoid spending a routing call.
        if "context" in names and request.startswith(("context ", "tạo context", "tạo project context", "generate context")):
            return {"next": "context", "delegated": []}
        if "search" in names and request.startswith(("search ", "tìm trong source", "tìm kiếm trong code", "grep ")):
            return {"next": "search", "delegated": []}
        if "research" in names and request.startswith((
            "research ", "web research", "tìm kiếm web", "tìm tin tức",
            "tin tức ", "tìm thông tin trên internet", "tìm kiếm trên internet"
        )):
            return {"next": "research", "delegated": []}
        if len(agents) == 1:
            return {"next": names[0], "delegated": []}
        if keyword_routing_enabled():
            chosen = keyword_route(request, names, _last_agent(state))
            if chosen:
                return {"next": chosen, "delegated": []}
        prompt = PROMPT.format(catalog=catalog, request=request, default=names[0])
        report("Đang chọn agent phù hợp…")
        try:
            router = llm_factory("supervisor")
        except TypeError:  # backward compatibility for injected test/custom factories
            router = llm_factory()
        route = router.with_structured_output(Route).invoke(prompt)
        TRACKER.mark_routing()
        selected = list(dict.fromkeys(n for n in getattr(route, "delegate_agents", []) if n in safe_names))
        if len(selected) >= 2:
            return {"next": "orchestrator", "delegated": selected}
        return {"next": route.agent if route.agent in names else names[0], "delegated": []}
    return supervisor
