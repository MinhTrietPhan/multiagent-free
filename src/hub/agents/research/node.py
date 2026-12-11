import re

from .controller.pipeline import run_research
from .link import find_url, summarize_link

# Routing prefixes the supervisor matched on ("research …", "tìm tin tức …"): not part of the question.
_PREFIX = re.compile(
    r"^\s*/?(?:web research|research|tìm kiếm web|tìm kiếm trên internet|tìm thông tin trên internet)\s*[:\-]?\s+",
    re.IGNORECASE,
)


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
        return ""


def research_node(state):
    # Import message class only when the full Hub runtime is invoked.
    from langchain_core.messages import AIMessage
    query = _question(state)
    if not query:
        return {"messages": [AIMessage("Bạn cần nhập chủ đề muốn research.", name="research")]}
    task = " ".join(str(state.get("handoff_task") or "").split())
    try:
        # A pasted link means "read this page" (1 request), not "search the web" (deep keeps searching).
        if find_url(query) and not query.casefold().startswith(("deep ", "sâu ", "deep:", "sâu:")):
            report = summarize_link(query)
        else:
            # The chat agent may hand over a self-contained rewrite of a follow-up question.
            question = task if task and not find_url(task) else query
            deep_prefix = query.casefold().startswith(("deep ", "sâu ", "deep:", "sâu:"))
            if deep_prefix and question is task:
                question = "deep " + question
            report = run_research(question, history=_history(state))
    except Exception as exc:
        report = f"Research thất bại: {type(exc).__name__}: {exc}"
    return {"messages": [AIMessage(content=report, name="research")]}
