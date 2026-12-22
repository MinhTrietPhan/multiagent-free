"""Top-level graph: START -> supervisor -> agent/orchestrator -> END (chat may hand the turn to one agent).

The default checkpointer is durable (SQLite in HUB_DATA_DIR, see ``hub.checkpoint``), so an agent
that is waiting for the user (patch approval, project choice) can be answered after a restart.
"""
from langchain_core.messages import AIMessage
from langgraph.graph import END, START, StateGraph
from . import guard, side
from .agents.base import AgentSpec
from .checkpoint import make_checkpointer
from .model_router import get_llm
from .registry import AGENTS
from .state import HubState
from .supervisor import make_supervisor
from .orchestrator import make_orchestrator


def _pin(state) -> dict:
    """The chosen agent needs the PIN of the Telegram bot first (guard.py): the turn ends here, the bot shows a
    keypad and sends the request to that agent again."""
    name = state.get("handoff") or state.get("next") or ""
    return {"messages": [AIMessage(f"🔐 Cần mã PIN để dùng /{name}.", name=name, additional_kwargs={"hub_pin": name})]}


def _later(state) -> dict:
    """Another agent is at work and this request needs one that changes things: the turn ends here (side.py)."""
    name = state.get("handoff") or state.get("next") or ""
    return {"messages": [AIMessage("Việc này làm sau khi xong việc đang chạy.", additional_kwargs={"hub_later": name})]}


def build_hub(agents: list[AgentSpec] | None = None, llm_factory=get_llm, checkpointer=None):
    agents = agents or AGENTS
    g = StateGraph(HubState)
    g.add_node("supervisor", make_supervisor(agents, llm_factory))
    g.add_node("orchestrator", make_orchestrator(agents))
    g.add_node("pin", _pin)
    g.add_edge("pin", END)
    g.add_node("later", _later)
    g.add_edge("later", END)
    g.add_edge(START, "supervisor")
    others = {a.name: a.name for a in agents if a.name != "chat"}

    def allowed(name: str) -> str:
        return "later" if side.must_wait(name) else "pin" if guard.blocks_agent(name) else name
    for agent in agents:
        g.add_node(agent.name, agent.node)
        if agent.name == "chat" and others:
            # chat answered itself, or handed the turn over (only once: other agents never go back to chat)
            g.add_conditional_edges("chat", lambda s: allowed(s["handoff"]) if s.get("handoff") in others else END,
                                    {**others, "pin": "pin", "later": "later", END: END})
        else:
            g.add_edge(agent.name, END)
    g.add_edge("orchestrator", END)
    routes = {a.name: a.name for a in agents}
    routes.update(orchestrator="orchestrator", pin="pin", later="later")
    g.add_conditional_edges("supervisor", lambda s: allowed(s["next"]), routes)
    return g.compile(checkpointer=checkpointer if checkpointer is not None else make_checkpointer())
