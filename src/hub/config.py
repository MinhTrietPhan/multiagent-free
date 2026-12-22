"""Hub settings."""
import os
import re
from dotenv import find_dotenv, load_dotenv

load_dotenv(find_dotenv(usecwd=True))
load_dotenv()

TEMPERATURE = 0.0

# Tried with a free key (12/2026): 3.8-flash answers in 3-5 s with a thinking budget; 3.5/3.6-flash took 30 s or more
# for three sentences, 2.5-pro is not offered to free keys. Add others to HUB_MODELS: they are ranked the same way.
DEFAULT_MODELS = "gemini-3.8-flash,gemini-2.5-flash,gemini-3.5-flash-lite,gemini-3.1-flash-lite,gemini-2.5-flash-lite"


def strength(model: str) -> tuple[float, int]:
    """Rough rank of a Gemini model: newer first, pro above flash above lite (pro +0.5, lite -1 version)."""
    name = model.casefold()
    found = re.search(r"(\d+(?:\.\d+)?)", name)
    tier = 2 if "pro" in name else 0 if "lite" in name else 1
    return (float(found.group(1)) if found else 0.0) + {2: 0.5, 1: 0.0, 0: -1.0}[tier], tier


def best_first(models: list[str]) -> list[str]:
    """The strongest Gemini model first; models of other providers (groq:…, ollama:…) keep their order after them."""
    gemini = [m for m in models if ":" not in m]
    return sorted(gemini, key=strength, reverse=True) + [m for m in models if ":" in m]


# The router tries the first model; out of quota (429) it rests that model until the quota comes back and takes the
# next one, then returns to the first. HUB_MODEL_ORDER=list keeps the order of HUB_MODELS as written.
_LISTED = [model.strip() for model in (os.getenv("HUB_MODELS", "").strip() or DEFAULT_MODELS).split(",") if model.strip()]
MODEL_POOL = _LISTED if os.getenv("HUB_MODEL_ORDER", "best").strip().casefold() == "list" else best_first(_LISTED)

# After every Gemini model, when the user has a key of another provider: tried 12/2026 with free keys. Code asks
# OpenRouter first: a free Groq key takes 8000 tokens a minute, less than one project. HUB_FALLBACK=0 turns this off, a
# list of names replaces it; with HUB_MODELS set, only the models written there are used.
_CHAT_FALLBACK = ("groq:openai/gpt-oss-120b", "groq:qwen/qwen3.8-27b", "openrouter:nvidia/nemotron-3-ultra-550b-a55b:free",
                  "openrouter:google/gemma-4-31b-it:free")
_CODE_FALLBACK = ("openrouter:nvidia/nemotron-3-ultra-550b-a55b:free", "openrouter:z-ai/glm-5.3:free", "groq:openai/gpt-oss-120b")
# What a free key of these providers may do (x-ratelimit headers and openrouter.ai/docs, 12/2026); HUB_LIMITS replaces a line
FREE_LIMITS = "groq:openai/gpt-oss-120b:8000tpm,100rpd;groq:qwen/qwen3.8-27b:8000tpm,100rpd;" + ";".join(
    f"{m}:20rpm,50rpd" for m in dict.fromkeys(_CHAT_FALLBACK + _CODE_FALLBACK) if m.startswith("openrouter:"))


def fallback_models(agent: str | None = None) -> list[str]:
    """Models of other providers behind the Gemini ones; only those whose key is there."""
    from .providers import missing_key
    raw = os.getenv("HUB_FALLBACK", "").strip()
    if raw.casefold() in {"0", "false", "no", "off"}:
        return []
    listed = [m.strip() for m in raw.split(",") if ":" in m]
    if not listed and os.getenv("HUB_MODELS", "").strip():
        return []
    names = listed or (_CODE_FALLBACK if (agent or "").startswith("code") else _CHAT_FALLBACK)
    return [m for m in names if not missing_key(m)]
