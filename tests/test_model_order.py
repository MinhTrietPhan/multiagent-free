"""The strongest model first; out of quota it rests and the next one answers; back to the first once it may run."""
from __future__ import annotations

import time
from datetime import datetime

import pytest
from langchain_core.messages import AIMessage

from hub.config import best_first
from hub.model_router import ModelRouter, UsageTracker, cooldown_seconds, is_missing_model_error, is_retryable_error


class Model:
    def __init__(self, name, error=None):
        self.model, self.error, self.calls = name, error, 0

    def invoke(self, data, **kwargs):
        self.calls += 1
        if self.error:
            raise self.error
        return AIMessage(f"từ {self.model}")


def test_best_first():
    listed = ["gemini-3.1-flash-lite", "gemini-2.5-flash-lite", "groq:llama", "gemini-2.5-flash", "gemini-3.8-flash", "gemini-2.5-pro"]
    assert best_first(listed) == ["gemini-3.8-flash", "gemini-2.5-pro", "gemini-2.5-flash", "gemini-3.1-flash-lite",
                                  "gemini-2.5-flash-lite", "groq:llama"]


def test_out_of_quota_goes_down_then_back_up(monkeypatch):
    monkeypatch.setenv("HUB_LIMITS", "")
    daily = RuntimeError("429 RESOURCE_EXHAUSTED Quota exceeded for metric generate_requests_per_day")
    strong, weak, tracker = Model("gemini-3.8-flash", daily), Model("gemini-2.5-flash"), UsageTracker()
    router = ModelRouter([strong, weak], tracker=tracker)
    assert router.invoke("hi").content == "từ gemini-2.5-flash"
    assert router.invoke("hi again").content == "từ gemini-2.5-flash" and strong.calls == 1     # resting: not asked again
    strong.error = None
    tracker.cooldowns["gemini-3.8-flash"] = time.time() - 1                                     # its quota came back
    assert router.invoke("hi once more").content == "từ gemini-3.8-flash"


@pytest.mark.parametrize("now, rest", [(datetime(2026, 1, 5, 12, 0), 12 * 3600 + 5), (datetime(2026, 1, 5, 23, 52), 8 * 60 + 5)])
def test_a_model_the_key_cannot_use_rests_until_the_reset(monkeypatch, now, rest):
    monkeypatch.setattr("hub.usage._pacific_now", lambda: now)             # the quota comes back at midnight in California
    missing = RuntimeError("404 NOT_FOUND. {'error': {'code': 404, 'message': 'This model models/gemini-2.5-pro is not found'}}")
    zero = RuntimeError("429 RESOURCE_EXHAUSTED quota_metric: generate_content_free_tier_requests, limit: 0, model: x")
    assert is_missing_model_error(missing) and is_retryable_error(missing) and is_missing_model_error(zero)
    assert cooldown_seconds(missing) == cooldown_seconds(zero) == rest
    assert not is_missing_model_error(RuntimeError("429 RESOURCE_EXHAUSTED limit: 15, retry in 20s"))
    first, second = Model("gemini-2.5-pro", missing), Model("gemini-2.5-flash")
    assert ModelRouter([first, second], tracker=UsageTracker()).invoke("hi").content == "từ gemini-2.5-flash"


def test_a_slow_model_rests_and_the_next_one_answers(monkeypatch):
    from hub.model_router import SLOW_COOLDOWN_SECONDS, answer_timeout
    slow = Model("gemini-3.8-flash", TimeoutError("The read operation timed out"))
    tracker = UsageTracker()
    assert ModelRouter([slow, Model("gemini-2.5-flash")], tracker=tracker).invoke("hi").content == "từ gemini-2.5-flash"
    assert SLOW_COOLDOWN_SECONDS - 5 <= tracker.cooldown_left("gemini-3.8-flash") <= SLOW_COOLDOWN_SECONDS
    monkeypatch.delenv("HUB_MODEL_TIMEOUT", raising=False)
    assert answer_timeout("chat") == 45 and answer_timeout("qa") == 90 and answer_timeout("code_strong") == 150
    monkeypatch.setenv("HUB_MODEL_TIMEOUT", "0")
    assert answer_timeout("chat") is None


def test_the_quick_model_does_not_think(monkeypatch):
    from hub.llm import get_llm_models
    monkeypatch.setenv("GOOGLE_API_KEY", "test-key")
    fast, other = get_llm_models(["gemini-3.8-flash", "gemini-2.5-flash"], thinking_budget=1024, timeout=90)
    assert fast.thinking_budget == 0 and other.thinking_budget == 1024 and fast.timeout == 90 and fast.max_retries == 0


def test_an_overloaded_model_rests_five_minutes():
    busy = RuntimeError("503 UNAVAILABLE. {'error': {'code': 503, 'message': 'This model is currently experiencing high demand.'}}")
    tracker = UsageTracker()
    first, second = Model("gemini-3.8-flash", busy), Model("gemini-2.5-flash")
    router = ModelRouter([first, second], tracker=tracker)
    assert router.invoke("a").content == "từ gemini-2.5-flash" and router.invoke("b").content == "từ gemini-2.5-flash"
    assert first.calls == 1 and 290 <= tracker.cooldown_left("gemini-3.8-flash") <= 300
    assert "quá tải" in tracker.turn_events[0]


def test_sleep_waits_for_the_reply_and_calls_windows_itself(monkeypatch):
    from hub import pc
    started = []
    from types import SimpleNamespace
    monkeypatch.setattr(pc, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(pc.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    monkeypatch.setattr(pc.subprocess, "DETACHED_PROCESS", 0x8, raising=False)
    monkeypatch.setattr(pc.subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200, raising=False)
    assert "ngủ sau 5 giây" in pc.sleep(start=lambda argv, **kw: started.append(argv))
    code = started[0][-1]
    assert "SetSuspendState(0, 0, 0)" in code and "time.sleep(5)" in code and "rundll32" not in " ".join(started[0])


def test_sleep_sentences_and_the_may_command(monkeypatch):
    from hub import act, pc
    from hub.reminders import action_of
    for text in ("ngủ máy đi", "sleep", "đưa máy vào chế độ ngủ", "bật chế độ sleep"):
        assert action_of(text) == "sleep", text
    assert action_of("chế độ ngủ là gì") is None and action_of("tắt chế độ ngủ") is None
    done = []
    monkeypatch.setattr(pc, "do", lambda action: done.append(action) or "ok")
    assert pc.power_command("ngủ") == "ok" and pc.power_command("khoá") == "ok" and done == ["sleep", "lock"]
    assert act.problem("/may ngủ", "cho máy ngủ đi", asked="cho máy ngủ đi") == ("", False)
    assert act.problem("/may tắt", "xem video gì", asked="xem video gì")[1]                 # not asked: a button first
