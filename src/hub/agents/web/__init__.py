"""Web Agent (/web): does a task on a web page step by step, asking before anything is sent.
`SPEC` is built lazily so importing the package does not import Playwright."""

__all__ = ["SPEC"]


def __getattr__(name):
    if name == "SPEC":
        from .spec import SPEC
        return SPEC
    raise AttributeError(name)
