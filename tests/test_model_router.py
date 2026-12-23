
import time

import httpx
import pytest
from langchain_core.messages import AIMessage

from hub.model_router import ModelRouter, UsageTracker, cooldown_seconds
from hub.usage import seconds_until_quota_reset


class QuotaModel:
    def __init__(self, name, error):
        self.model = name
        self.error = error
        self.calls = 0

    def invoke(self, data, **kwargs):
        self.calls += 1
        raise self.error


def test_shared_input_token_quota_stops_model_failover():
    error = RuntimeError("429 RESOURCE_EXHAUSTED generate_content_free_tier_input_token_count")
    first = QuotaModel("gemini-a", error)
    second = QuotaModel("gemini-b", RuntimeError("should not be called"))
    tracker = UsageTracker()
    router = ModelRouter([first, second], tracker=tracker)

    with pytest.raises(RuntimeError, match="input tokens/phút dùng chung"):
        router.invoke("large prompt")

    assert first.calls == 1
    assert second.calls == 0
    assert tracker.failures["gemini-a"] == 1


class Answers(QuotaModel):
    """Fails with each of ``errors`` in turn, then answers."""

    def __init__(self, name, *errors):
        super().__init__(name, None)
        self.errors = list(errors)

    def invoke(self, data, **kwargs):
        self.calls += 1
        if self.errors:
            raise self.errors.pop(0)
        return AIMessage(self.model)


@pytest.fixture
def no_waiting(monkeypatch):
    monkeypatch.setattr("hub.cancel.sleep", lambda _s: None)


OWN_QUOTA = ("429 RESOURCE_EXHAUSTED Quota exceeded for metric: generate_content_free_tier_input_token_count, limit: 0, model: gemini-3-pro",
             "429 RESOURCE_EXHAUSTED generate_content_free_tier_input_token_count quotaId: GenerateContentInputTokensPerModelPerMinute-FreeTier",
             "429 Quota exceeded for metric: generate_content_free_tier_input_token_count, limit: 250000, model: gemini-2.5-flash\nPlease retry in 20s.")


@pytest.mark.parametrize("message", OWN_QUOTA)
def test_the_quota_of_one_model_does_not_stop_the_others(message):
    first, second = QuotaModel("gemini-a", RuntimeError(message)), Answers("gemini-b")
    tracker = UsageTracker()
    assert ModelRouter([first, second], tracker=tracker).invoke("x").content == "gemini-b"
    assert "dùng chung" not in " ".join(tracker.turn_events)


def wrapped(error):
    try:
        raise RuntimeError("the library says so") from error
    except RuntimeError as exc:
        return exc


DROPS = [httpx.RemoteProtocolError("Server disconnected without sending a response."), httpx.ReadError("[WinError 10054]"), httpx.ConnectError("getaddrinfo failed"),
         httpx.ConnectTimeout("timed out"), ConnectionResetError(10054, "closed"), wrapped(httpx.ReadError("x"))]


@pytest.mark.parametrize("drop", DROPS, ids=lambda e: type(e).__name__)
def test_one_dropped_connection_asks_the_same_model_again(drop, no_waiting):
    best, other = Answers("gemini-a", drop), Answers("gemini-b")
    tracker = UsageTracker()
    assert ModelRouter([best, other], tracker=tracker).invoke("x").content == "gemini-a"
    assert best.calls == 2 and not other.calls and not tracker.is_cooling("gemini-a")


def test_a_connection_that_keeps_dropping_moves_on_and_rests_only_a_moment(no_waiting):
    best, other = Answers("gemini-a", DROPS[1], DROPS[3]), Answers("gemini-b")
    tracker = UsageTracker()
    assert ModelRouter([best, other], tracker=tracker).invoke("x").content == "gemini-b"
    assert 0 < tracker.cooldowns["gemini-a"] - time.time() <= 10


def test_without_a_network_it_says_so_after_a_few_tries(no_waiting):
    models = [QuotaModel(f"gemini-{n}", httpx.ConnectError("getaddrinfo failed")) for n in range(6)]
    tracker = UsageTracker()
    with pytest.raises(RuntimeError, match="mạng"):
        ModelRouter(models, tracker=tracker).invoke("x")
    assert sum(m.calls for m in models) == 3 and not tracker.is_cooling("gemini-5")


@pytest.mark.parametrize("error", [ValueError("bad schema"), RuntimeError("400 INVALID_ARGUMENT")])
def test_other_errors_are_not_repeated(error, no_waiting):
    model = QuotaModel("gemini-a", error)
    with pytest.raises(type(error)):
        ModelRouter([model, Answers("gemini-b")], tracker=UsageTracker()).invoke("x")
    assert model.calls == 1


@pytest.mark.parametrize("said,seconds", [("7m12s", 433), ("1h2m3.5s", 3724), ("14.4s", 15), ("120ms", 5)])
def test_a_provider_that_says_when_to_come_back_is_believed(said, seconds):
    error = RuntimeError(f"429 Too Many Requests: Rate limit reached on tokens per day (TPD): Limit 100000. Please try again in {said}. Need more?")
    assert abs(cooldown_seconds(error) - seconds) <= 1


def test_geminis_short_hint_does_not_shorten_a_used_up_day():
    assert cooldown_seconds(RuntimeError("429 RESOURCE_EXHAUSTED GenerateRequestsPerDayPerProjectPerModel Please retry in 36.5s.")) >= 60
    assert cooldown_seconds(RuntimeError("429 RESOURCE_EXHAUSTED GenerateRequestsPerDayPerProjectPerModel Please retry in 36.5s.")) == pytest.approx(seconds_until_quota_reset(), abs=2)
