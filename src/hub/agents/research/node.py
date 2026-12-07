from .controller.pipeline import run_research
from .link import find_url, summarize_link


def _last_user_text(state):
    for message in reversed(state.get("messages", [])):
        if getattr(message, "type", "") == "human":
            content = getattr(message, "content", "")
            return content if isinstance(content, str) else str(content)
    return ""


def research_node(state):
    # Import message class only when the full Hub runtime is invoked.
    from langchain_core.messages import AIMessage
    query = _last_user_text(state).strip()
    if not query:
        return {"messages": [AIMessage("Bạn cần nhập chủ đề muốn research.", name="research")]}
    try:
        # A pasted link means "read this page" (1 request), not "search the web" (deep keeps searching).
        if find_url(query) and not query.casefold().startswith(("deep ", "sâu ", "deep:", "sâu:")):
            report = summarize_link(query)
        else:
            report = run_research(query)
    except Exception as exc:
        report = f"Research thất bại: {type(exc).__name__}: {exc}"
    return {"messages": [AIMessage(content=report, name="research")]}
