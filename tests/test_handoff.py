"""No routing request: ambiguous messages go to chat, which answers itself or hands the turn to another agent."""
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import MemorySaver

from hub import build_hub
from hub.agents.base import AgentSpec
from hub.agents.chat.graph import build_chat_graph, parse_handoff_block
from hub.supervisor import make_supervisor

AMBIGUOUS = "cái màn hình đăng nhập hơi xấu, làm lại cho đẹp hơn được không"


class ScriptedLLM:
    def __init__(self, replies):
        self.replies, self.prompts = list(replies), []

    def invoke(self, messages):
        self.prompts.append("\n".join(m.content for m in messages))
        return AIMessage(self.replies.pop(0))


def no_router(*_):
    raise AssertionError("routing LLM must not be called")


def make_app(llm, seen):
    def agent(name):
        def node(state):
            seen.append((name, state["messages"][-1].content))
            return {"messages": [AIMessage(f"{name} xong", name=name)]}
        return AgentSpec(name, name, node)
    chat = AgentSpec("chat", "chat", build_chat_graph(llm_factory=lambda key: llm, tools_provider=lambda: {}))
    return build_hub([chat, agent("code"), agent("qa"), agent("research")], llm_factory=no_router,
                     checkpointer=MemorySaver())


def send(app, text, forced=None, thread="t"):
    out = app.invoke({"messages": [HumanMessage(text)], "forced": forced},
                     {"configurable": {"thread_id": thread}})
    return out["messages"][-1]


def test_ambiguous_message_costs_no_routing_request_when_chat_answers():
    llm, seen = ScriptedLLM(["Bạn muốn đổi màu hay bố cục?"]), []
    reply = send(make_app(llm, seen), AMBIGUOUS)
    assert reply.name == "chat" and reply.content.startswith("Bạn muốn") and seen == []
    assert len(llm.prompts) == 1 and "CHUYỂN VIỆC" in llm.prompts[0] and "- code:" in llm.prompts[0]


def test_chat_hands_the_same_message_to_code():
    llm, seen = ScriptedLLM(['```handoff\n{"agent": "code"}\n```']), []
    app = make_app(llm, seen)
    reply = send(app, AMBIGUOUS)
    assert seen == [("code", AMBIGUOUS)] and reply.name == "code" and len(llm.prompts) == 1
    values = app.get_state({"configurable": {"thread_id": "t"}}).values
    assert [m.name for m in values["messages"] if m.type == "ai"] == ["code"]   # chat left no answer behind
    assert values["handoff"] == "code"                       # interfaces label the reply with this, not "chat"
    # next turn: handoff is reset, chat answers normally
    llm.replies.append("Chào bạn!")
    assert send(app, "hmm vậy à").name == "chat" and len(seen) == 1


def test_unknown_or_forced_chat_never_hands_off():
    llm, seen = ScriptedLLM(['```handoff\n{"agent": "deploy"}\n```', "Mình trả lời luôn.", "Chào."]), []
    app = make_app(llm, seen)
    reply = send(app, AMBIGUOUS)                                              # unknown target: no jump, asked for the answer
    assert reply.name == "chat" and reply.content == "Mình trả lời luôn." and seen == []
    send(app, "/chat " + AMBIGUOUS, forced="chat", thread="t2")
    assert "CHUYỂN VIỆC" not in llm.prompts[2] and seen == []                # user picked chat explicitly


def test_keyword_routes_still_skip_chat():
    llm, seen = ScriptedLLM([]), []
    send(make_app(llm, seen), "sửa hàm parse trong cli.py")
    assert seen == [("code", "sửa hàm parse trong cli.py")] and llm.prompts == []


def test_llm_router_can_be_turned_back_on(monkeypatch):
    class Router:
        calls = 0

        def with_structured_output(self, schema):
            outer = self

            class _R:
                def invoke(self, prompt):
                    outer.calls += 1
                    return schema(agent="qa")
            return _R()
    router = Router()
    agents = [AgentSpec(n, n, lambda s: {}) for n in ("chat", "qa", "code")]
    supervisor = make_supervisor(agents, llm_factory=lambda *_: router)
    out = supervisor({"messages": [HumanMessage(AMBIGUOUS)]})
    assert out["next"] == "chat" and out["handoff_targets"] == ["qa", "code"] and router.calls == 0
    monkeypatch.setenv("HUB_LLM_ROUTER", "true")
    out = supervisor({"messages": [HumanMessage(AMBIGUOUS)]})
    assert out["next"] == "qa" and out["handoff_targets"] == [] and router.calls == 1


def agent_of(reply, targets):
    return parse_handoff_block(reply, targets)[0]


def test_parse_handoff():
    targets = ["code", "qa"]
    assert agent_of('```handoff\n{"agent": "qa"}\n```', targets) == "qa"
    assert agent_of('```handoff {"agent":"code"}```', targets) == "code"
    assert agent_of("```handoff\ncode\n```", targets) == "code"
    assert agent_of('```handoff\n{"agent": "rm -rf"}\n```', targets) == ""
    assert agent_of("không có khối nào", targets) == ""


def test_research_handoff_carries_a_standalone_task_for_one_turn():
    llm = ScriptedLLM(['```handoff\n{"agent": "research", "task": "giá iPhone 17 Pro tại Việt Nam"}\n```'])
    tasks = []

    def research(state):
        tasks.append(state.get("handoff_task"))
        return {"messages": [AIMessage("research xong", name="research")]}

    chat = AgentSpec("chat", "chat", build_chat_graph(llm_factory=lambda key: llm, tools_provider=lambda: {}))
    app = build_hub([chat, AgentSpec("research", "research", research)], llm_factory=no_router,
                    checkpointer=MemorySaver())
    assert send(app, "thế còn giá của nó?").name == "research"
    assert send(app, "research giá vàng", forced="research").name == "research"
    assert tasks == ["giá iPhone 17 Pro tại Việt Nam", ""]      # the supervisor clears it every turn


def test_other_spellings_of_the_block_are_read_too():
    from hub.agents.chat.graph import parse_handoff_block
    from hub.draft import answer
    for word in ("handoff", "hand-off", "hand_off", "hand off"):
        block = f'```{word}\n{{"agent": "data", "task": "ban hang | tổng"}}\n```'
        assert parse_handoff_block(block, ["data"])[0] == "data", word
        assert "agent" not in answer(block)
