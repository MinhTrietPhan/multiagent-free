import re

from ...faults import swallowed
from . import keep
from .controller.pipeline import run_research
from .link import find_url, summarize_link

# Routing prefixes the supervisor matched on ("research …", "tìm tin tức …"): not part of the question.
_PREFIX = re.compile(
    r"^\s*/?(?:web research|research|reseach|reserch|tìm kiếm web|tìm kiếm trên internet|tìm thông tin trên internet)\s*[:\-]?\s+",
    re.IGNORECASE,
)


_MINE = r" (?:của|cua) (?:tôi|toi|mình|minh)\b"
_NAME = r"\b(?:agent[ -]?hub|hub(?=" + _MINE + r"))\b"
# "… làm được với agent hub của tôi", "… và cách Agent Hub hỗ trợ": the hub as the means. "agent hub là gì" is about it: kept.
_HUB_PHRASE = re.compile(
    r"(?:(?:có thể |mà )?(?:làm|chạy|dùng|thực hiện) được )?\b(?:với|bằng|trên|trong|cho|và|của) (?:cách )?" + _NAME
    + r"(?:" + _MINE + r")?(?: hỗ trợ| làm được)?|" + _NAME + _MINE, re.IGNORECASE)
_HUB = re.compile(r"\bagent[ -]?hub\b|\bhub (?:của|cua) (?:tôi|toi|mình|minh)\b", re.IGNORECASE)


def _last_user_text(state):
    for message in reversed(state.get("messages", [])):
        if getattr(message, "type", "") == "human":
            content = getattr(message, "content", "")
            return content if isinstance(content, str) else str(content)
    return ""


def _question(state) -> str:
    from ...supervisor import user_words

    text = user_words(_last_user_text(state)).strip()
    return _PREFIX.sub("", text, count=1).strip() or text


def _history(state) -> str:
    """Recent turns, so the planner can resolve follow-ups ("thế còn giá của nó?")."""
    try:
        from ..qa.history import render_history

        return render_history(state, max_turns=4, total_chars=3000)
    except Exception:
        swallowed()
        return ""


def _about(asked: str) -> str:
    """"… làm được với agent hub của tôi": the web knows nothing about this hub, so its abilities go with the question."""
    if not _HUB.search(asked):
        return ""
    from ..chat.node import capabilities

    return capabilities()


def _without_hub(question: str) -> str:
    """The hub's name finds only pages about other "agents": it is told to the writer, not searched."""
    left = " ".join(_HUB_PHRASE.sub(" ", question).split())
    return left if len(left.split()) >= 2 else question


def research_node(state):
    # Import message class only when the full Hub runtime is invoked.
    from langchain_core.messages import AIMessage
    query = _question(state)
    if not query:
        return {"messages": [AIMessage("Bạn cần nhập chủ đề muốn research.", name="research")]}
    task = " ".join(str(state.get("handoff_task") or "").split())
    query, kind, place = keep.split(query)       # "… rồi lưu ra file word": the file is made here, the web is not asked about it
    if kind and task:
        task = keep.split(task)[0]
    try:
        # A pasted link means "read this page" (1 request), not "search the web" (deep keeps searching).
        if find_url(query) and not query.casefold().startswith(("deep ", "sâu ", "deep:", "sâu:")):
            report = summarize_link(query)
        else:
            # The chat agent may hand over a self-contained rewrite of a follow-up question.
            question = task if task and not find_url(task) else query
            deep_prefix = query.casefold().startswith(("deep ", "sâu ", "deep:", "sâu:"))
            about = _about(query)
            if about:
                own = _without_hub(query)        # a rewrite tends to search for "AI agents" instead of the topic
                question = own if len(own.split()) >= 4 else _without_hub(question)
            if deep_prefix and not question.casefold().startswith(("deep", "sâu")):
                question = "deep " + question
            report = run_research(question, history=_history(state), asked=query, about=about)
    except Exception as exc:
        report = f"Research thất bại: {type(exc).__name__}: {exc}"
    if kind and len(str(report)) > 200 and not str(report).startswith(("Research thất bại", "Chưa tìm được")):
        try:
            path = keep.save(str(report), query, kind, place)
            return {"messages": [AIMessage(content=f"{report}\n\n📄 Đã lưu vào {path.name} (thư mục {path.parent.name}).", name="research",
                                           additional_kwargs={"hub_reply": {"files": [str(path)], "buttons": [[list(b) for b in row] for row in getattr(report, "buttons", [])]}})]}
        except Exception as exc:
            swallowed()
            report = f"{report}\n\n⚠️ Chưa lưu được ra file ({type(exc).__name__})."
    buttons = [[list(button) for button in row] for row in getattr(report, "buttons", [])]
    kwargs = {"hub_reply": {"files": [], "buttons": buttons}} if buttons else {}
    return {"messages": [AIMessage(content=str(report), name="research", additional_kwargs=kwargs)]}
