"""Create the chat models of the pool: Gemini by default, other providers by prefix (see hub.providers)."""

import logging
import os

from .config import MODEL_POOL, TEMPERATURE
from .providers import OpenAICompatChat, missing_key, provider_of

logger = logging.getLogger(__name__)


def get_llm_models(model_pool=None, thinking_budget: int | None = None, max_output_tokens: int | None = None):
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
    for model_name in usable:
        if provider_of(model_name):
            models.append(OpenAICompatChat.from_name(model_name, TEMPERATURE, max_output_tokens))
            continue
        from langchain_google_genai import ChatGoogleGenerativeAI
        models.append(ChatGoogleGenerativeAI(
            model=model_name,
            temperature=TEMPERATURE,
            google_api_key=api_key,
            api_version="v1beta",
            **({"thinking_budget": thinking_budget} if thinking_budget is not None else {}),
            **({"max_output_tokens": max_output_tokens} if max_output_tokens else {}),
        ))
    return models
