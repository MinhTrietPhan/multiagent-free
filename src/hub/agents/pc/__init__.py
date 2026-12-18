"""PC Agent (/pc): uses a program on this computer for the user, asking before anything is deleted, sent or published.
`SPEC` is built lazily: the background watcher needs only a part of this package."""

__all__ = ["SPEC"]


def __getattr__(name):
    if name == "SPEC":
        from .spec import SPEC
        return SPEC
    raise AttributeError(name)
