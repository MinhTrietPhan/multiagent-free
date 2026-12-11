"""Agent contract.

An agent = AgentSpec(name, description, node)
  - name:        unique id, used as the graph node name
  - description: ONE clear sentence; the supervisor reads it to decide when to route here
  - node:        (HubState) -> dict, normally {"messages": [AIMessage(...)]}
  - parallel_safe: True only for read-only, non-interrupting agents safe to run concurrently
  - parallel_node: optional plain function the orchestrator runs instead of `node` (when `node` is a
                   subgraph that may interrupt, e.g. chat asking before an MCP tool call)
  - default_request: what a bare `/<name>` means (e.g. git -> "status"); empty = the command needs text

Inside, an agent can be anything: plain code (like `context`), a LangChain agent, or its own LangGraph
subgraph. Use `langgraph.types.interrupt(...)` in a node when it needs to ask the user something.
"""
from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True)
class AgentSpec:
    name: str
    description: str
    node: Callable[[dict], dict]
    parallel_safe: bool = False
    parallel_node: Callable[[dict], dict] | None = None
    default_request: str = ""
