"""The answer while it is written: what may be shown, how the gateway reads it, and that it ends with its turn."""
import http.server
import json
import threading

import pytest
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage

from hub import cancel, draft, progress
from hub.model_router import ModelRouter, UsageTracker


@pytest.fixture(autouse=True)
def every_piece(monkeypatch):
    monkeypatch.setattr(draft, "EVERY", 0)


class Model:
    """Writes `pieces` one after the other; an exception among them is raised there."""

    def __init__(self, *pieces, name="gemini-x", before=lambda piece: None):
        self.model, self.pieces, self.before, self.prompts, self.ways = name, pieces, before, [], []

    def stream(self, data, **_):
        self.ways.append("stream")
        self.prompts.append(data)
        for piece in self.pieces:
            self.before(piece)
            if isinstance(piece, Exception):
                raise piece
            yield AIMessageChunk(content=[{"type": "text", "text": piece, "index": 0}])
        yield AIMessageChunk(content="", usage_metadata={"input_tokens": 7, "output_tokens": 3, "total_tokens": 10}, response_metadata={"finish_reason": "STOP"})

    def invoke(self, data, **_):
        self.ways.append("invoke")
        return AIMessage("".join(p for p in self.pieces if isinstance(p, str)))


def ask(*models, prompt="hỏi", clean=draft.answer, agent="chat"):
    """(answer, what was shown on the way)"""
    seen = []
    with progress.listening(lambda _t: None, seen.append), cancel.turn("t"), draft.showing(clean):
        reply = ModelRouter(list(models), tracker=UsageTracker(), agent=agent).invoke([HumanMessage(prompt)])
    return reply, seen


# --------------------------------------------------------------------------- what may be shown
@pytest.mark.parametrize("raw, shown", [
    ("Xin chào", "Xin chào"),
    ("Dùng `sum` nhé", "Dùng `sum` nhé"),
    ("Để tôi mở.\n```do\n/open youtube", "Để tôi mở."),
    ("Để tôi mở.\n``", "Để tôi mở."),
    ("```handoff\n{\"agent\": \"code\"}\n```", ""),
    ('```json\n{\n  "agent": "code",\n  "task": "x"\n}', ""),
    ("```research\ntask: laptop 15 triệu\n```\n\n", ""),
    ('{"need_file": "a.py"}', ""),
    ('Xem file:\n```json\n{"need_file": "a.py"}', "Xem file:"),
    ("/research giá vàng", ""),
    ("```python\nprint(1)", ""),
    ("```python\na = 1\nb = 2\nprint(a + b)", "```python\na = 1\nb = 2\nprint(a + b)"),
    ("Code:\n```python\nprint(1)", "Code:\n```python\nprint(1)"),
])
def test_only_the_part_for_the_user_is_shown(raw, shown):
    assert draft.answer(raw) == shown


@pytest.mark.parametrize("raw, shown", [
    ("```json\n{", ""),
    ('{"answer": "Giá là 5', "Giá là 5"),
    ('{"answer": "Dòng 1\\nDòng 2 [1][3], xong [1', "Dòng 1\nDòng 2, xong"),
    ('{"answer": "Anh nói \\"được\\"\\', 'Anh nói "được"'),
    ('{"answer": "D:\\Projects", "items": [{"i": 1', "D:\\Projects"),
    ('{"answer": "a\\u00e', "a"),
])
def test_the_answer_of_a_research_is_read_out_of_its_json(raw, shown):
    assert draft.field("answer")(raw) == shown


# --------------------------------------------------------------------------- the gateway
def test_the_answer_grows_and_is_the_same_as_without(monkeypatch):
    model = Model("Xin ", "chào ", "bạn.")
    reply, seen = ask(model)
    assert reply.content == "Xin chào bạn." and seen == ["Xin", "Xin chào", "Xin chào bạn."] and model.ways == ["stream"]
    assert reply.usage_metadata["output_tokens"] == 3 and type(reply) is AIMessage
    monkeypatch.setenv("HUB_STREAM", "false")
    assert ask(model)[1] == [] and model.ways[-1] == "invoke"


def test_calls_that_are_no_answer_or_that_nobody_watches_are_as_before():
    model = Model("a")
    router = ModelRouter([model], tracker=UsageTracker(), agent="chat")
    with progress.listening(lambda _t: None, lambda _t: None):
        router.invoke("x")                                          # not marked as an answer
    with progress.listening(lambda _t: None), draft.showing():
        router.invoke("x")                                          # this interface shows no drafts
    assert model.ways == ["invoke", "invoke"]


def test_what_was_hidden_from_the_model_is_never_shown_half():
    secret = "AIza" + "Sy" + "B" * 33
    reply, seen = ask(Model("Khoá là ⟦KE", "Y_1", "⟧ nhé"), prompt=f"khoá của tôi: {secret}")
    assert reply.content == f"Khoá là {secret} nhé" and seen == ["Khoá là", f"Khoá là {secret} nhé"]


def test_a_model_that_breaks_off_gives_way_to_the_next():
    reply, seen = ask(Model("Nửa câu", RuntimeError("503 unavailable")), Model("Trọn câu.", name="gemini-y"))
    assert reply.content == "Trọn câu." and seen == ["Nửa câu", "", "Trọn câu."]


def test_stop_ends_the_request_and_nothing_is_shown_afterwards():
    going, ended, seen = threading.Event(), threading.Event(), []

    def before(piece):
        if piece == "hai":
            cancel.stop()
            going.wait(5)
    class Watched(Model):
        def stream(self, data, **more):
            try:
                yield from super().stream(data, **more)
            finally:
                ended.set()
    with pytest.raises(cancel.Stopped), progress.listening(lambda _t: None, seen.append), cancel.turn("t"), draft.showing():
        ModelRouter([Watched("một ", "hai", " ba", before=before)], tracker=UsageTracker(), agent="chat").invoke("x")
    with progress.listening(lambda _t: None, seen.append), cancel.turn("another one"):       # it must not get the rest
        going.set()
        assert ended.wait(5)
    assert seen == ["một"]


def test_another_step_takes_the_draft_back():
    seen = []
    with progress.listening(seen.append, lambda t: seen.append(("draft", t))), draft.showing():
        ModelRouter([Model("Để tôi xem file đó.")], tracker=UsageTracker(), agent="qa").invoke("x")
        progress.report("Đọc thêm code")
        progress.report("Đọc nữa")
    assert [s for s in seen if "chờ" not in s] == [("draft", "Để tôi xem file đó."), ("draft", ""), "Đọc thêm code", "Đọc nữa"]


# --------------------------------------------------------------------------- the chat agent
@pytest.mark.parametrize("pieces, seen", [
    (["Paris", " là thủ đô ", "của Pháp."], ["Paris là thủ đô", "Paris là thủ đô của Pháp."]),
    (["Người", " dùng đang hỏi thủ đô. ", "Cần trả lời ngắn gọn.\n", "Paris là thủ đô nước Pháp nhé."], []),
])
def test_the_chat_agent_shows_its_answer_but_not_its_plans(pieces, seen):
    from hub.agents.chat.graph import build_chat_graph
    got = []
    graph = build_chat_graph(llm_factory=lambda _n: ModelRouter([Model(*pieces)], tracker=UsageTracker(), agent="chat"), tools_provider=dict)
    with progress.listening(lambda _t: None, got.append), cancel.turn("t"):
        reply = graph.invoke({"messages": [HumanMessage("thủ đô nước Pháp")]})["messages"][-1].content
    assert got == seen and reply.startswith("Paris là")


def test_the_windows_get_it_as_events(tmp_path, monkeypatch):
    from langgraph.checkpoint.memory import MemorySaver

    from hub import build_hub
    from hub.agents.base import AgentSpec
    from hub.agents.chat.graph import build_chat_graph
    from hub.interfaces.web.session import WebSession
    from hub.memory.store import MemoryStore
    chat = build_chat_graph(llm_factory=lambda _n: ModelRouter([Model("Xin chào bạn, ", "tôi đây.")], tracker=UsageTracker(), agent="chat"), tools_provider=dict)
    session = WebSession(build_hub([AgentSpec("chat", "c", chat)], checkpointer=MemorySaver()), MemoryStore(tmp_path / "h.sqlite3"))
    events = []
    session.send("web-aaaa1111", "chào bạn", events.append)
    assert [(e["type"], e["text"]) for e in events if e["type"] in {"draft", "reply"}] == [("draft", "Xin chào bạn,"), ("draft", "Xin chào bạn, tôi đây."), ("reply", "Xin chào bạn, tôi đây.")]


# --------------------------------------------------------------------------- the other providers
@pytest.fixture
def server(monkeypatch):
    class Handler(http.server.BaseHTTPRequestHandler):
        asked, can_stream, pieces = [], True, []

        def log_message(self, *_):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            self.asked.append(body)
            if body.get("stream") and not self.can_stream:
                self.send_response(400)
                self.end_headers()
                return
            self.send_response(200)
            self.end_headers()
            if body.get("stream"):
                for piece in self.pieces:
                    self.wfile.write(f"data: {json.dumps(piece)}\n\n".encode())
                self.wfile.write(b": ping\n\ndata: [DONE]\n\n")
            else:
                self.wfile.write(json.dumps({"choices": [{"message": {"content": "cả câu"}, "finish_reason": "stop"}]}).encode())
    Handler.asked, Handler.pieces = [], []
    made = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=made.serve_forever, daemon=True).start()
    monkeypatch.setenv("HUB_OPENAI_ENDPOINTS", f"local=http://127.0.0.1:{made.server_address[1]}/v1")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    yield Handler
    made.shutdown()
    made.server_close()


def _piece(text, **more):
    return {"choices": [{"delta": {"content": text}, **more}]}


def test_other_providers_write_piece_by_piece_too(server):
    from hub.providers import OpenAICompatChat
    server.pieces = [_piece("<th"), _piece("ink>hmm</think>"), _piece("Xin "), _piece("chào", finish_reason="stop"),
                     {"choices": [], "usage": {"prompt_tokens": 9, "completion_tokens": 2}}]
    reply, seen = ask(OpenAICompatChat.from_name("local:m"))
    assert reply.content == "Xin chào" and seen == ["Xin", "Xin chào"]
    assert reply.usage_metadata["input_tokens"] == 9 and reply.response_metadata["finish_reason"] == "STOP" and len(server.asked) == 1


def test_a_server_that_cannot_stream_is_asked_for_the_whole_answer(server):
    from hub.providers import OpenAICompatChat
    server.can_stream = False
    try:
        assert ask(OpenAICompatChat.from_name("local:m"))[0].content == "cả câu"
    finally:
        server.can_stream = True
    assert [bool(a.get("stream")) for a in server.asked] == [True, False]


def test_an_answer_cut_off_by_its_length_is_refused_as_before(server):
    from hub.model_router import OutputTruncated
    from hub.providers import OpenAICompatChat
    server.pieces = [_piece("Nửa câu", finish_reason="length")]
    with pytest.raises((OutputTruncated, RuntimeError)):
        ask(OpenAICompatChat.from_name("local:m"))
