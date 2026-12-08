"""Agent Hub as an MCP server: tool core (fake agents, no network) and FastMCP registration."""
import sys

import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import interrupt

from hub import build_hub
from hub.agents.base import AgentSpec
from hub.mcp_server import NO_FOLLOW_UP, HubTools, build_server


def echo(name):
    def node(state):
        print("noise from an agent")                    # must not reach stdout (the MCP channel)
        return {"messages": [AIMessage(content=f"{name}: {state['messages'][-1].content}", name=name)]}
    return node


def asks(state):
    interrupt("Bạn muốn dùng project nào?")
    return {"messages": [AIMessage(content="không tới đây", name="qa")]}


def hub_tools(qa=None):
    agents = [AgentSpec("research", "r", echo("research")), AgentSpec("qa", "q", qa or echo("qa"))]
    app = build_hub(agents, llm_factory=lambda: (_ for _ in ()).throw(AssertionError("supervisor LLM")),
                    checkpointer=MemorySaver())
    return HubTools(app)


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / "proj"
    (root / "src").mkdir(parents=True)
    (root / "src" / "app.py").write_text("def train_model():\n    return 1\n")
    (root / ".env").write_text("TRAIN_SECRET=1\n")
    monkeypatch.setenv("HUB_WORKSPACE_ROOTS", str(tmp_path))
    return root


def test_research_and_deep_flag_route_to_the_agent(capsys):
    tools = hub_tools()
    assert tools.research("tin AI") == "research: tin AI"
    assert tools.research("so sánh xe", deep=True) == "research: deep so sánh xe"
    assert "noise from an agent" not in capsys.readouterr().out          # stdout kept clean


def test_ask_project_sends_absolute_path_and_checks_workspace(project, tmp_path, monkeypatch):
    tools = hub_tools()
    assert tools.ask_project("hàm train ở đâu", str(project)) == f'qa: trong dự án "{project.resolve()}" hàm train ở đâu'
    with pytest.raises(ValueError, match="tuyệt đối"):
        tools.ask_project("x", "relative/path")
    monkeypatch.setenv("HUB_WORKSPACE_ROOTS", str(project / "src"))
    with pytest.raises(ValueError, match="HUB_WORKSPACE_ROOTS"):
        tools.ask_project("x", str(project))


def test_follow_up_questions_come_back_as_text_and_threads_are_dropped():
    tools = hub_tools(qa=asks)
    reply = tools.run_agent("qa", "hỏi gì đó")
    assert reply.startswith("Bạn muốn dùng project nào?") and reply.endswith(NO_FOLLOW_UP)
    assert list(tools.app.checkpointer.list(None)) == []                # nothing left behind


def test_search_code_is_direct_and_skips_secrets(project):
    result = hub_tools().search_code("train", str(project))
    assert "src/app.py:L1: def train_model():" in result and ".env" not in result


def test_project_context_returns_text_without_writing(project):
    text = hub_tools().project_context(str(project), "map")
    assert "app.py" in text and not list(project.glob("PROJECT_CONTEXT*"))


def test_agent_errors_are_returned_not_raised():
    def boom(state):
        raise RuntimeError("quota")
    reply = hub_tools(qa=boom).run_agent("qa", "x")
    assert reply == "Agent qa gặp lỗi: RuntimeError: quota"


def test_fastmcp_registers_all_tools():
    pytest.importorskip("mcp.server.fastmcp")
    import asyncio
    server = build_server(hub_tools())
    names = {tool.name for tool in asyncio.run(server.list_tools())}
    assert names == {"research", "ask_project", "search_code", "project_context", "ask_document", "review_changes"}
