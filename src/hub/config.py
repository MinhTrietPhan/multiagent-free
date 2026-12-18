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
_LISTED = [model.strip() for model in os.getenv("HUB_MODELS", DEFAULT_MODELS).split(",") if model.strip()]
MODEL_POOL = _LISTED if os.getenv("HUB_MODEL_ORDER", "best").strip().casefold() == "list" else best_first(_LISTED)
