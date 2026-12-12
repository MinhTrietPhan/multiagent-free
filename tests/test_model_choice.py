"""/model switches the model from the chat (no restart), and any OpenAI-compatible endpoint can be used."""
import json

import pytest

from hub import model_choice, providers
from hub.model_router import get_model_router, pool_for


@pytest.fixture(autouse=True)
def env(monkeypatch):
    monkeypatch.setenv("GOOGLE_API_KEY", "test-key")
    for name in ("HUB_MODEL_CODE", "HUB_MODEL_QA", "HUB_OPENAI_ENDPOINTS", "OPENAI_BASE_URL", "OPENAI_API_KEY",
                 "GROQ_API_KEY", "TOGETHER_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    get_model_router.cache_clear()
    yield
    get_model_router.cache_clear()


def test_switching_applies_to_the_next_call_without_restart():
    base = pool_for("qa")
    assert "Từ giờ mọi agent dùng `gemini-2.5-flash`" in model_choice.model_command("gemini-2.5-flash")
    assert pool_for("qa")[0] == "gemini-2.5-flash" and pool_for("code_strong")[0] == "gemini-2.5-flash"
    assert set(pool_for("qa")) == set(base) | {"gemini-2.5-flash"}            # the pool stays as fallback
    assert get_model_router("qa").models[0].model.endswith("gemini-2.5-flash")
    model_choice.model_command("reset")
    assert pool_for("qa") == base


def test_one_agent_only_and_its_variants(monkeypatch):
    monkeypatch.setenv("HUB_MODEL_CODE", "gemini-2.5-flash-lite")
    model_choice.model_command("code gemini-2.5-pro")
    assert pool_for("code")[0] == "gemini-2.5-pro" and pool_for("code_strong")[0] == "gemini-2.5-pro"
    assert pool_for("qa")[0] != "gemini-2.5-pro"
    assert "code: `gemini-2.5-pro`" in model_choice.model_command("code")
    model_choice.model_command("code reset")
    assert pool_for("code")[0] == "gemini-2.5-flash-lite"                     # back to .env


def test_pick_by_number_and_the_report():
    report = model_choice.model_command("")
    first = model_choice.candidates()[1]
    assert f"2. `{first}`" in report and "Agent dùng trước tiên" in report
    model_choice.model_command("2")
    assert pool_for("chat")[0] == first
    assert "← đang chọn cho mọi agent" in model_choice.model_command("")
    assert "Không có số 99" in model_choice.model_command("99")


def test_bad_names_and_missing_keys():
    assert "Không có provider `foo`" in model_choice.model_command("foo:bar")
    assert "không hợp lệ" in model_choice.model_command("a b;c")
    reply = model_choice.model_command("groq:llama-3.3-70b-versatile")
    assert "cần GROQ_API_KEY" in reply and pool_for("qa")[0] == "groq:llama-3.3-70b-versatile"   # saved, warned


def test_choice_is_shared_through_the_data_dir(tmp_path):
    model_choice.model_command("research gemini-2.5-flash")
    saved = json.loads((model_choice._path()).read_text(encoding="utf-8"))
    assert saved == {"research": "gemini-2.5-flash"}


def test_openai_compatible_endpoints(monkeypatch):
    assert providers.provider_of("openai:gpt-4o-mini") == "openai"
    assert providers.base_url("openai") == "https://api.openai.com/v1"
    assert providers.missing_key("openai:gpt-4o-mini") == "OPENAI_API_KEY"
    monkeypatch.setenv("OPENAI_BASE_URL", "http://localhost:8000/v1")         # vLLM / LM Studio: no key needed
    assert providers.missing_key("openai:qwen") == "" and providers.base_url("openai") == "http://localhost:8000/v1"
    monkeypatch.setenv("HUB_OPENAI_ENDPOINTS", "lmstudio=http://localhost:1234/v1; together=https://api.together.xyz/v1"
                       "|TOGETHER_API_KEY; bad name=http://x; groq=http://evil; ftp=ftp://x")
    assert set(providers.endpoints()) == {"lmstudio", "together"}            # built-ins cannot be shadowed
    assert providers.provider_of("lmstudio:qwen2.5-7b") == "lmstudio"
    assert providers.missing_key("together:meta-llama/Llama-3-70b") == "TOGETHER_API_KEY"
    assert "✅" in model_choice.model_command("lmstudio:qwen2.5-7b")


def test_an_endpoint_model_is_called_through_the_openai_api(monkeypatch):
    monkeypatch.setenv("HUB_OPENAI_ENDPOINTS", "mine=http://localhost:9999/v1|MINE_KEY")
    monkeypatch.setenv("MINE_KEY", "k-123")
    sent = {}

    def fake_post(url, payload, key, timeout):
        sent.update(url=url, model=payload["model"], key=key)
        return {"choices": [{"message": {"content": "xin chào"}, "finish_reason": "stop"}]}

    monkeypatch.setattr(providers, "_post", fake_post)
    chat = providers.OpenAICompatChat.from_name("mine:my-model")
    from langchain_core.messages import HumanMessage
    assert chat.invoke([HumanMessage("hi")]).content == "xin chào"
    assert sent == {"url": "http://localhost:9999/v1/chat/completions", "model": "my-model", "key": "k-123"}


def test_commands_exist_in_every_interface():
    from hub.cli import help_text
    from hub.interfaces.vscode.commands import SERVER_COMMANDS, run_command
    assert "/model" in help_text() and "model" in SERVER_COMMANDS
    assert "Agent dùng trước tiên" in run_command("model", "", None, None, "t")
