"""Data Agent (/data): CSV/TSV/JSON/Excel questions answered by Python; Gemini only turns an unclear question into a
structured query (never code). `SPEC` is built lazily."""

__all__ = ["SPEC"]


def __getattr__(name):
    if name == "SPEC":
        from .spec import SPEC
        return SPEC
    raise AttributeError(name)
