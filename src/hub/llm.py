
"""Create Gemini models."""

import os

from langchain_google_genai import ChatGoogleGenerativeAI

from .config import MODEL_POOL, TEMPERATURE


def get_llm_models(model_pool=None, thinking_budget: int | None = None, max_output_tokens: int | None = None):
    """One client per model. `thinking_budget`: None = model default, 0 = off, -1 = dynamic, N = up to N tokens.
    `max_output_tokens`: None = model default (65,536 on current Gemini models)."""
    api_key = os.getenv("GOOGLE_API_KEY") or os.getenv("GEMINI_API_KEY")

    if not api_key:
        raise RuntimeError(
            "Chưa có GOOGLE_API_KEY hoặc GEMINI_API_KEY."
        )

    return [
        ChatGoogleGenerativeAI(
            model=model_name,
            temperature=TEMPERATURE,
            google_api_key=api_key,
            api_version="v1beta",
            **({"thinking_budget": thinking_budget} if thinking_budget is not None else {}),
            **({"max_output_tokens": max_output_tokens} if max_output_tokens else {}),
        )
        for model_name in (model_pool or MODEL_POOL)
    ]
