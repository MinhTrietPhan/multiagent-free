"""Git agent (/git): status, diff, branch, commit, push and GitHub PRs, every write after the user's yes.
`SPEC` is built lazily so importing `.ops` does not build the graph."""

__all__ = ["SPEC"]


def __getattr__(name):
    if name == "SPEC":
        from .spec import SPEC
        return SPEC
    raise AttributeError(name)
