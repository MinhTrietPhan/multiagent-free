"""Other providers next to Gemini (groq:/openrouter:/ollama:) through a local fake OpenAI-compatible server."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel

from hub import providers
from hub.llm import get_llm_models
from hub.model_router import ModelRouter, UsageTracker
from hub.usage import parse_limits


class FakeServer:
    """Answers /chat/completions with queued replies: (status, body dict, headers)."""

    def __init__(self):
        self.replies, self.requests = [], []
        server = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                server.requests.append({"path": self.path, "auth": self.headers.get("Authorization"), "body": body})
                status, payload, headers = server.replies.pop(0) if server.replies else (200, reply("ok"), {})
                data = json.dumps(payload).encode()
                self.send_response(status)
                for k, v in {"Content-Type": "application/json", **headers}.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        self.httpd = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_port}/v1"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()


def reply(text, finish="stop", tokens=(11, 7)):
    return {"choices": [{"message": {"role": "assistant", "content": text}, "finish_reason": finish}],
            "usage": {"prompt_tokens": tokens[0], "completion_tokens": tokens[1]}}


@pytest.fixture
def server(monkeypatch, tmp_path):
    fake = FakeServer()
    monkeypatch.setenv("OLLAMA_BASE_URL", fake.url)
    monkeypatch.setenv("HUB_DATA_DIR", str(tmp_path))
    monkeypatch.setitem(providers.PROVIDERS, "groq", ("GROQ_TEST_URL", "https://unused", "GROQ_API_KEY"))
    monkeypatch.setenv("GROQ_TEST_URL", fake.url)
    yield fake
    fake.httpd.shutdown()


def router(names, **kw):
    return ModelRouter(get_llm_models(names), tracker=UsageTracker(), agent="test", **kw)


def test_prefixes_pick_the_provider_and_plain_names_stay_gemini():
    assert providers.provider_of("groq:llama-3.3-70b-versatile") == "groq"
    assert providers.provider_of("ollama:qwen2.5-coder:7b") == "ollama"
    assert providers.provider_of("gemini-2.5-flash") == "" and providers.provider_of("models/x:y") == ""


def test_a_local_model_answers_through_the_gateway(server):
    server.replies.append((200, reply("<think>hmm</think>Xin chào"), {}))
    out = router(["ollama:qwen2.5:3b"]).invoke([SystemMessage("Bạn là trợ lý"), HumanMessage("chào")])
    assert out.content == "Xin chào" and out.usage_metadata["input_tokens"] == 11
    sent = server.requests[0]
    assert sent["path"] == "/v1/chat/completions" and sent["auth"] is None
    assert sent["body"]["model"] == "qwen2.5:3b"
    assert [m["role"] for m in sent["body"]["messages"]] == ["system", "user"]


def test_secrets_are_redacted_before_they_leave(server):
    secret = "AIza" + "x" * 35
    server.replies.append((200, reply("đã nhận"), {}))
    router(["ollama:m"]).invoke(f"key của tôi là {secret}")
    assert secret not in json.dumps(server.requests[0]["body"])


def test_out_of_quota_hands_over_to_the_next_model(server, monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_test")
    server.replies += [(429, {"error": {"message": "Rate limit reached"}}, {"retry-after": "7"}),
                       (200, reply("từ ollama"), {})]
    tracker = UsageTracker()
    r = ModelRouter(get_llm_models(["groq:llama", "ollama:m"]), tracker=tracker, agent="test")
    assert r.invoke("hỏi").content == "từ ollama"
    assert server.requests[0]["auth"] == "Bearer gsk_test"
    assert 5 <= tracker.cooldown_left("groq:llama") <= 8            # the provider's retry-after is honoured


@pytest.mark.parametrize("status", [401, 404])
def test_a_wrong_key_or_a_retired_model_also_hands_over(server, status):
    server.replies += [(status, {"error": {"message": "nope"}}, {}), (200, reply("model 2"), {})]
    assert router(["ollama:old", "ollama:new"]).invoke("hỏi").content == "model 2"


def test_ollama_not_running_hands_over(monkeypatch, server):
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:9/v1")          # nothing listens on port 9
    monkeypatch.setenv("GROQ_API_KEY", "gsk_test")
    server.replies.append((200, reply("groq trả lời"), {}))
    assert router(["ollama:m", "groq:llama"]).invoke("hỏi").content == "groq trả lời"


def test_models_without_their_key_are_left_out(monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    assert [m.model for m in get_llm_models(["groq:a", "ollama:b"])] == ["ollama:b"]
    with pytest.raises(RuntimeError, match="OPENROUTER_API_KEY"):
        get_llm_models(["openrouter:x:free"])
    with pytest.raises(RuntimeError, match="GOOGLE_API_KEY"):
        get_llm_models(["gemini-2.5-flash"])


class Plan(BaseModel):
    intent: str
    queries: list[str]


def test_structured_output_uses_json_mode_and_validates(server):
    server.replies.append((200, reply('```json\n{"intent": "answer", "queries": ["a", "b"]}\n```'), {}))
    plan = router(["ollama:m"]).with_structured_output(Plan).invoke("lập kế hoạch")
    assert plan == Plan(intent="answer", queries=["a", "b"])
    body = server.requests[0]["body"]
    assert body["response_format"] == {"type": "json_object"} and "JSON schema" in body["messages"][-1]["content"]


def test_a_model_without_json_mode_is_asked_in_words(server):
    server.replies += [(400, {"error": {"message": "response_format not supported"}}, {}),
                       (200, reply('{"intent": "digest", "queries": []}'), {})]
    assert router(["ollama:m"]).with_structured_output(Plan).invoke("x").intent == "digest"
    assert "response_format" not in server.requests[1]["body"]


def test_a_cut_off_answer_is_reported_as_truncated(server):
    from hub.model_router import OutputTruncated
    server.replies.append((200, reply("nửa câu", finish="length"), {}))
    with pytest.raises(OutputTruncated):
        router(["ollama:m"]).invoke("viết dài")


def test_images_skip_text_only_models(server, monkeypatch):
    monkeypatch.setenv("HUB_VISION_MODELS", "ollama:llava")
    server.replies.append((200, reply("một con mèo"), {}))
    image = HumanMessage(content=[{"type": "text", "text": "ảnh gì?"},
                                  {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}])
    assert router(["ollama:text-only", "ollama:llava"]).invoke([image]).content == "một con mèo"
    assert len(server.requests) == 1 and server.requests[0]["body"]["model"] == "llava"
    assert server.requests[0]["body"]["messages"][0]["content"][1]["type"] == "image_url"


def test_limits_accept_model_names_with_colons():
    limits = parse_limits("groq:llama-3.3-70b-versatile:30rpm,1000rpd;gemini-2.5-flash:10rpm")
    assert limits["groq:llama-3.3-70b-versatile"].rpm == 30 and limits["groq:llama-3.3-70b-versatile"].rpd == 1000
    assert limits["gemini-2.5-flash"].rpm == 10


def test_privacy_names_who_receives_the_prompts(monkeypatch):
    from hub import usage
    monkeypatch.setattr("hub.config.MODEL_POOL", ["gemini-2.5-flash", "ollama:m", "groq:x"])
    text = usage.receivers()
    assert "Google Gemini" in text and "Ollama trên máy này" in text and "Groq" in text


# --------------------------------------------------------------------------- behind Gemini (config.fallback_models)
def _keys(monkeypatch, *names):
    monkeypatch.delenv("HUB_MODELS", raising=False)
    for name in names:
        monkeypatch.setenv(name, "k")


def test_other_providers_come_after_every_gemini_model_and_only_with_a_key(monkeypatch):
    from hub.model_router import pool_for
    _keys(monkeypatch)
    assert not [m for m in pool_for("chat") if ":" in m]
    _keys(monkeypatch, "GROQ_API_KEY", "OPENROUTER_API_KEY")
    chat, code = pool_for("chat"), pool_for("code_strong")
    first = next(n for n, m in enumerate(chat) if ":" in m)
    assert first >= 1 and all(":" in m for m in chat[first:]) and chat[first].startswith("groq:")
    assert next(m for m in code if ":" in m).startswith("openrouter:")         # a project does not fit in Groq's free minute
    assert pool_for("code_alt")[0] == [m for m in code if ":" not in m][1]
    monkeypatch.setenv("HUB_FALLBACK", "groq:abc")
    assert [m for m in pool_for("chat") if ":" in m] == ["groq:abc"]
    monkeypatch.setenv("HUB_FALLBACK", "0")
    assert not [m for m in pool_for("chat") if ":" in m]


def test_a_pool_written_by_the_user_is_left_as_it_is(monkeypatch):
    from hub.config import fallback_models
    _keys(monkeypatch, "GROQ_API_KEY")
    monkeypatch.setenv("HUB_MODELS", "gemini-2.5-flash")
    assert fallback_models("chat") == []


def test_a_prompt_larger_than_groqs_free_minute_is_not_sent_there(monkeypatch):
    from hub.usage import LIMITER, max_wait_seconds, privacy_report
    _keys(monkeypatch, "GROQ_API_KEY")
    model = "groq:openai/gpt-oss-120b"
    monkeypatch.setattr(LIMITER, "_windows", {})
    assert LIMITER.wait_seconds(model, 3000) == 0 and LIMITER.wait_seconds(model, 20000) > max_wait_seconds()
    monkeypatch.setenv("HUB_LIMITS", f"{model}:500000tpm")                      # a paid key
    assert LIMITER.wait_seconds(model, 20000) == 0
    assert "khi Gemini hết lượt: Groq" in privacy_report()                      # the user can see who may get the text


def test_a_refused_request_goes_to_the_next_provider(monkeypatch, server):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_test")
    server.replies += [(400, {"error": {"message": "bad request"}}, {}), (200, reply("model 2"), {})]
    tracker = UsageTracker()
    r = ModelRouter(get_llm_models(["groq:a", "ollama:m"]), tracker=tracker, agent="test")
    assert r.invoke("hỏi").content == "model 2" and "nhờ ollama:m" in tracker.turn_summary()


def test_geminis_shared_input_quota_leaves_the_other_providers(monkeypatch, server):
    class Gemini:
        def __init__(self, name):
            self.model, self.asked = name, 0

        def invoke(self, *_a, **_k):
            self.asked += 1
            raise RuntimeError("429 quota generate_content_free_tier_input_token_count")
    one, two = Gemini("gemini-a"), Gemini("gemini-b")
    monkeypatch.setenv("GROQ_API_KEY", "gsk_test")
    server.replies.append((200, reply("groq trả lời"), {}))
    r = ModelRouter([one, two, *get_llm_models(["groq:llama"])], tracker=UsageTracker(), agent="test")
    assert r.invoke("hỏi").content == "groq trả lời" and (one.asked, two.asked) == (1, 0)
