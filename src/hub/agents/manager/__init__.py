"""Manager Agent (/manager): takes a job of several kinds of work apart, gives the parts to agents and commands, reads what
came back and decides the next step. `SPEC` is built lazily so importing `.words` does not build the graph."""

__all__ = ["SPEC"]


def __getattr__(name):
    if name == "SPEC":
        from .spec import SPEC
        return SPEC
    raise AttributeError(name)
