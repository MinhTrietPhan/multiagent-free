"""State of the top-level hub graph. Agents read `messages` and append their reply to it."""
from typing import Annotated, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages


class HubState(TypedDict, total=False):
    messages: Annotated[list[AnyMessage], add_messages]
    next: str   # agent chosen by the supervisor
    forced: str | None  # agent do người dùng chọn thẳng
    delegated: list[str]
    jobs: list[dict]    # {agent, text}: the parts of "làm 3 việc: A, B, C", done side by side by the orchestrator
    active_project_root: str  # selected project retained across turns in this thread
    active_dataset: dict      # data file the Data Agent is working on: {path, sheet}
    active_url: str           # page the Browser Agent opened last
    handoff_targets: list[str]  # agents the chat agent may hand this turn to (set by the supervisor)
    handoff: str                # agent the chat agent handed the turn to ("" = it answered itself)
    handoff_task: str           # standalone rewrite of the question the chat agent passed along (research, task)
