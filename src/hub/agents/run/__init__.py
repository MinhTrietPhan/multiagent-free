"""Run agent (/run): runs a command or the project's tests/build in the project folder, 0 Gemini requests.
`SPEC` is built lazily so importing `.plan` does not build the graph."""

__all__ = ["SPEC"]


def __getattr__(name):
    if name == "SPEC":
        from .spec import SPEC
        return SPEC
    raise AttributeError(name)
