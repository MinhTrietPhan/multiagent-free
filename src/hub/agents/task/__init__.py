"""Task Agent (/task): work on this computer that has no command of its own, by a script the user sees and approves first.
`SPEC` is built lazily so importing `.checks` does not build the graph."""

__all__ = ["SPEC"]


def __getattr__(name):
    if name == "SPEC":
        from .spec import SPEC
        return SPEC
    raise AttributeError(name)
