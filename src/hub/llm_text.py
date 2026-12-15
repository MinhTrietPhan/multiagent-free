"""One plain-text request through the hub's gateway (redaction, rate limits, usage log), for small non-agent jobs."""
from __future__ import annotations


def text_of(response) -> str:
    content = getattr(response, "content", response)
    if isinstance(content, list):
        content = "\n".join(b if isinstance(b, str) else b.get("text", "") for b in content if isinstance(b, (str, dict)))
    return str(content or "").strip()


def ask(agent: str, prompt: str) -> str:
    from .model_router import get_llm
    return text_of(get_llm(agent).invoke(prompt))
