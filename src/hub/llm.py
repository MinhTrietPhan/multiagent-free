"""Create the chat models of the pool: Gemini by default, other providers by prefix (see hub.providers)."""

import logging
import os

from .config import MODEL_POOL, TEMPERATURE
from .providers import OpenAICompatChat, missing_key, provider_of

logger = logging.getLogger(__name__)


def client_retries() -> int:
    """Retries inside the Gemini client (HUB_CLIENT_RETRIES, default 0)."""
    try:
        return max(0, int(os.getenv("HUB_CLIENT_RETRIES", "0")))
    except ValueError:
        return 0


def no_thinking_models() -> set[str]:
    """Models that answer in seconds without thinking but take minutes with it (gemini-3.8-flash on a free key, 12/2026)."""
    return {m.strip() for m in os.getenv("HUB_NO_THINKING_MODELS", "gemini-3.8-flash").split(",") if m.strip()}


LITE_THINKING = 2048


def thinking_for(model: str, budget: int | None) -> int | None:
    """The thinking budget this model gets. A large one makes a lite model think without end: 3.1-flash-lite given 8192
    spent 31,457 tokens and 63 s on a two-line fix, given 2048 it took 631 tokens and 3 s for the same prompt (12/2026)."""
    if budget is None or "lite" not in model.casefold():
        return budget
    try:
        most = int(os.getenv("HUB_THINKING_LITE", "") or LITE_THINKING)
    except ValueError:
        most = LITE_THINKING
    return min(budget, most) if budget > 0 else budget


def get_llm_models(model_pool=None, thinking_budget: int | None = None, max_output_tokens: int | None = None,
                   timeout: float | None = None):
    """One client per model. `thinking_budget`: None = model default, 0 = off, -1 = dynamic, N = up to N tokens
    (Gemini only). `max_output_tokens`: None = model default (65,536 on current Gemini models).

    A model whose provider has no key is left out (with a warning) as long as another model remains."""
    names = list(model_pool or MODEL_POOL)
    api_key = os.getenv("GOOGLE_API_KEY") or os.getenv("GEMINI_API_KEY")
    usable = [n for n in names if (provider_of(n) and not missing_key(n)) or (not provider_of(n) and api_key)]
    for name in names:
        if name not in usable:
            logger.warning("Bỏ qua model %s: thiếu %s", name, missing_key(name) or "GOOGLE_API_KEY")
    if not usable:
        if any(not provider_of(n) for n in names):
            raise RuntimeError("Chưa có GOOGLE_API_KEY hoặc GEMINI_API_KEY.")
        raise RuntimeError("Không model nào trong pool dùng được: thiếu " +
                           ", ".join(sorted({missing_key(n) for n in names if missing_key(n)})))

    models = []
    quick = no_thinking_models()
    for model_name in usable:
        thinking = thinking_for(model_name, thinking_budget)
        if provider_of(model_name):
            chat = OpenAICompatChat.from_name(model_name, TEMPERATURE, max_output_tokens)
            if timeout:
                chat.timeout = int(timeout)
            models.append(chat)
            continue
        from langchain_google_genai import ChatGoogleGenerativeAI
        models.append(ChatGoogleGenerativeAI(
            model=model_name,
            temperature=TEMPERATURE,
            google_api_key=api_key,
            api_version="v1beta",
            **({"thinking_budget": 0} if model_name in quick else
               {"thinking_budget": thinking} if thinking is not None else {}),
            **({"max_output_tokens": max_output_tokens} if max_output_tokens else {}),
            **({"timeout": timeout} if timeout else {}),
            max_retries=client_retries(),       # the router moves to the next model; 6 quiet retries took minutes
        ))
    return models
