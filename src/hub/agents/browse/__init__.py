"""Browser Agent (/browse): open a page in headless Chromium, report errors, text and a screenshot.
`SPEC` is built lazily so importing the package does not import Playwright."""

__all__ = ["SPEC"]


def __getattr__(name):
    if name == "SPEC":
        from .spec import SPEC
        return SPEC
    raise AttributeError(name)
