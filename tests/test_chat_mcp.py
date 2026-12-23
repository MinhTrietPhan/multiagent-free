"""Chat agent using MCP tools: ask before calling, "always allow", deny, bad blocks, the real stdio client."""
import json
import sys

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

from hub import build_hub
from hub.agents.base import AgentSpec
from hub.agents.chat.graph import build_chat_graph, parse_calls, render_catalog
from hub.questions import TOOL, cancel_answer, classify, looks_like_answer
from hub.supervisor import keyword_route
from hub.tools import mcp_client
from hub.tools.mcp import load_mcp_servers, save_mcp_servers

TOOLS = {"github": [{"name": "search_issues", "description": "Search issues",
                     "schema": {"type": "object", "properties": {"q": {"type": "string"}}, "required": ["q"]}}]}
CALL = '```mcp\n{"server": "github", "tool": "search_issues", "arguments": {"q": "bug"}}\n```'


class ScriptedLLM:
    def __init__(self, replies):
        self.replies, self.prompts = list(replies), []

    def invoke(self, messages):
        self.prompts.append("\n".join(m.content for m in messages))
        return AIMessage(self.replies.pop(0))


def make_app(llm, calls, tools=TOOLS):
    def caller(server, tool, arguments):
        calls.append((server, tool, arguments))
        return "#12 Crash on start (open)"
    chat = build_chat_graph(llm_factory=lambda key: llm, tools_provider=lambda: tools, caller=caller)
    spec = AgentSpec("chat", "chat", chat)
    return build_hub([spec], llm_factory=lambda: (_ for _ in ()).throw(AssertionError("router")),
                     checkpointer=MemorySaver())


def ask(app, text, thread="t"):
    config = {"configurable": {"thread_id": thread}}
    return app.invoke({"messages": [HumanMessage(text)], "forced": "chat"}, config), config


def pending_question(app, config):
    state = app.get_state(config, subgraphs=True)
    for task in state.tasks:
        for item in task.interrupts:
            return item.value
        if task.state is not None:
            for sub in task.state.tasks:
                for item in sub.interrupts:
                    return item.value
    return None


@pytest.fixture
def server_file():
    save_mcp_servers({"github": {"command": "npx", "args": ["x"], "enabled": True}})


def test_without_tools_chat_is_one_request():
    llm = ScriptedLLM(["Chào bạn!"])
    calls = []
    out, _ = ask(make_app(llm, calls, tools={}), "xin chào")
    assert out["messages"][-1].content == "Chào bạn!" and len(llm.prompts) == 1
    assert "```mcp" not in llm.prompts[0] and not calls


def test_tool_call_asks_then_runs_and_answers(server_file):
    llm = ScriptedLLM([CALL, "Có 1 issue mở: #12 Crash on start."])
    calls = []
    app = make_app(llm, calls)
    _, config = ask(app, "có issue nào về bug không?")
    question = pending_question(app, config)
    assert classify(question) == TOOL and "github · search_issues" in question and '"q": "bug"' in question
    assert not calls and len(llm.prompts) == 1
    out = app.invoke(Command(resume="y"), config)
    assert calls == [("github", "search_issues", {"q": "bug"})]
    answer = out["messages"][-1].content
    assert answer.startswith("Có 1 issue mở") and "Đã dùng tool MCP: github · search_issues" in answer
    assert len(llm.prompts) == 2 and "#12 Crash on start" in llm.prompts[1] and "DỮ LIỆU" in llm.prompts[1]
    assert "search_issues q: string" in render_catalog(TOOLS) or "q: string" in llm.prompts[0]


def test_deny_tells_the_model_and_calls_nothing(server_file):
    llm = ScriptedLLM([CALL, "Không xem được issue vì bạn không cho phép."])
    calls = []
    app = make_app(llm, calls)
    _, config = ask(app, "xem issue trên github")
    out = app.invoke(Command(resume="n"), config)
    assert not calls and "KHÔNG cho phép" in llm.prompts[1]
    assert "Đã dùng tool MCP" not in out["messages"][-1].content


def test_always_allow_is_remembered(server_file):
    llm = ScriptedLLM([CALL, "Xong.", CALL, "Xong lần 2."])
    calls = []
    app = make_app(llm, calls)
    _, config = ask(app, "xem issue", thread="a")
    app.invoke(Command(resume="a"), config)
    assert load_mcp_servers()["github"]["allowed_tools"] == ["search_issues"]
    out, config = ask(app, "xem issue lần nữa", thread="b")          # no question this time
    assert pending_question(app, config) is None and len(calls) == 2
    assert out["messages"][-1].content.startswith("Xong lần 2.")


def test_bad_block_is_reported_back_then_answered(server_file):
    bad = '```mcp\n{"server": "github", "tool": "delete_repo", "arguments": {}}\n```'
    llm = ScriptedLLM([bad, "Mình không có tool đó."])
    calls = []
    out, _ = ask(make_app(llm, calls), "xoá repo giúp mình")
    assert not calls and "không có tool github · delete_repo" in llm.prompts[1]
    assert out["messages"][-1].content == "Mình không có tool đó."


def test_rounds_are_capped(server_file, monkeypatch):
    monkeypatch.setattr("hub.agents.chat.graph._allowed", lambda server, tool: True)
    llm = ScriptedLLM([CALL.replace("bug", str(i)) for i in range(3)] + ["Tổng kết."])
    calls = []
    out, _ = ask(make_app(llm, calls), "tìm hết")
    assert len(calls) == 3 and "Đã hết lượt gọi tool" in llm.prompts[-1] and "```mcp" not in llm.prompts[-1].split("Tool MCP")[0][-10:]
    assert out["messages"][-1].content.startswith("Tổng kết.")


def test_parse_calls_limits_and_validates():
    reply = "\n".join([CALL] * 5)
    calls, problems = parse_calls(reply, TOOLS)
    assert len(calls) == 3 and not problems
    calls, problems = parse_calls("```mcp\nnot json\n```", TOOLS)
    assert not calls and problems


def test_tool_question_answers_and_routing(server_file):
    assert cancel_answer(TOOL) == "n" and looks_like_answer(TOOL, "a") and not looks_like_answer(TOOL, "/code thêm hàm")
    from hub.interfaces.telegram.buttons import buttons_for
    labels = [answer for row in buttons_for("🔌 Agent muốn dùng tool MCP:\n• a · b") for _, answer in row]
    assert labels == ["y", "a", "n"]
    names = ["chat", "qa", "code", "research"]
    assert keyword_route("xem các issue mới trên github giúp mình", names) == "chat"
    assert keyword_route("dùng mcp để đọc database", names) == "chat"


FAKE_SERVER = r'''
import json, sys
for line in sys.stdin:
    msg = json.loads(line)
    method, rid = msg.get("method"), msg.get("id")
    if method == "initialize":
        result = {"protocolVersion": "2025-03-26", "capabilities": {}, "serverInfo": {"name": "fake", "version": "1"}}
    elif method == "tools/list":
        result = {"tools": [{"name": "add", "description": "Add", "inputSchema": {"type": "object",
                  "properties": {"a": {"type": "number"}, "b": {"type": "number"}}}}]}
    elif method == "tools/call":
        args = msg["params"]["arguments"]
        result = {"content": [{"type": "text", "text": str(args["a"] + args["b"])}]}
    else:
        continue
    print(json.dumps({"jsonrpc": "2.0", "id": rid, "result": result}), flush=True)
'''


def test_real_stdio_client_lists_caches_and_calls(tmp_path):
    script = tmp_path / "server.py"
    script.write_text(FAKE_SERVER, encoding="utf-8")
    save_mcp_servers({"calc": {"command": sys.executable, "args": [str(script)]},
                      "off": {"command": sys.executable, "args": [str(script)], "enabled": False}})
    try:
        tools = mcp_client.available_tools()
        assert list(tools) == ["calc"] and tools["calc"][0]["name"] == "add"
        assert "calc" in json.loads(mcp_client._cache_path().read_text(encoding="utf-8"))
        assert mcp_client.call_tool("calc", "add", {"a": 2, "b": 3}) == "5"
        assert mcp_client.call_tool("calc", "add", {"a": 1, "b": 1}) == "2"      # same session reused
        with pytest.raises(mcp_client.McpError):
            mcp_client.call_tool("off", "add", {"a": 1, "b": 1})
    finally:
        mcp_client.close_all()


def test_render_result_marks_errors_and_cuts_long_output():
    assert mcp_client.render_result({"content": [{"type": "text", "text": "nope"}], "isError": True}) == "LỖI từ tool: nope"
    long = mcp_client.render_result({"content": [{"type": "text", "text": "x" * 10000}]})
    assert len(long) < 6100 and "cắt bớt" in long
    assert "image" in mcp_client.render_result({"content": [{"type": "image", "data": "..."}]})


def test_a_server_with_many_tools_does_not_hide_the_next_one():
    from hub.agents.chat.graph import MAX_CATALOG_CHARS, render_catalog
    many = [{"name": f"t{n}", "description": "x" * 200} for n in range(200)]
    text = render_catalog({"big": many, "small": [{"name": "only", "description": "d"}]})
    assert "small · only" in text and "lược bớt" in text and len(text) < MAX_CATALOG_CHARS + 500
    assert render_catalog({"small": [{"name": "only", "description": "d"}]}).count("\n") == 0 and render_catalog({}) == ""
