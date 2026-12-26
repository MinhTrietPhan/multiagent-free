"""LLM gateway: the single door every Gemini call goes through.

Order of operations for one call::

    redact -> cache lookup -> rate limit -> invoke (with failover) -> count tokens
           -> ledger + egress log -> cache store -> restore placeholders

* Redaction (``hub.privacy.Redactor``) runs before anything leaves the process;
  the answer is restored, so agents keep working with real values.
* Cooldowns follow what Gemini actually said: a per-minute 429 waits for the
  ``retryDelay`` (≈1 min), a per-day 429 waits until the quota resets, a 5xx
  waits 30 s. (Previously every error parked the model for an hour.)
* A dropped connection is nobody's quota: the same model is asked once more, and without a network it says so.
* Optional ``HUB_LIMITS`` make the gateway wait/skip *before* sending a request
  that would be rejected, so failed requests do not eat the free quota.
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
import time
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import lru_cache

from .config import MODEL_POOL, fallback_models
from .llm import get_llm_models
from .privacy import Redactor, redact_text
from .providers import has_audio, has_images, provider_of
from . import allowance, cancel, draft, side
from .faults import swallowed
from .progress import detail as progress_detail
from .usage import (LIMITER, TTLCache, UsageLedger, cache_key, estimate_tokens, llm_cache_ttl, log_egress,
                    max_wait_seconds, seconds_until_quota_reset)

logger = logging.getLogger(__name__)

COOLDOWN_SECONDS = 3600          # upper bound for unknown errors (kept for compatibility)
RATE_COOLDOWN_SECONDS = 60       # 429 without a retry hint
TRANSIENT_COOLDOWN_SECONDS = 30  # 5xx
OVERLOAD_COOLDOWN_SECONDS = 300  # 503 high demand
SLOW_COOLDOWN_SECONDS = 600      # no answer within HUB_MODEL_TIMEOUT: the next model answers for a while
DROPPED_COOLDOWN_SECONDS = 5     # the connection, not the model, was at fault
MAX_DROPS = 3                    # of one call to one provider: then it is the network


def is_retryable_error(error: Exception) -> bool:
    message = str(error).lower()
    patterns = ['429', 'resource_exhausted', 'rate_limit', 'quota exceeded', '500', '502', '503', '504',
                'service unavailable', 'timeout', 'timed out', 'deadline exceeded']
    return any(pattern in message for pattern in patterns) or is_missing_model_error(error) or is_dropped_error(error)


# Names, not classes: httpx, aiohttp, requests and the SDKs each bring their own (httpx: TransportError is the parent of most)
_DROPPED = {"TransportError", "ConnectionError", "APIConnectionError", "ClientConnectionError", "IncompleteRead", "gaierror", "SSLError"}


def is_dropped_error(error: BaseException | None) -> bool:
    """The connection failed or broke off (also when a library wrapped the error); a model that only takes too long is not this."""
    for _ in range(6):
        if error is None:
            return False
        names = {kind.__name__ for kind in type(error).__mro__}
        if names & {"ReadTimeout", "WriteTimeout", "PoolTimeout"}:
            return False
        if names & _DROPPED:
            return True
        error = error.__cause__ or (None if error.__suppress_context__ else error.__context__)
    return False


def is_missing_model_error(error: Exception) -> bool:
    """The key cannot use this model at all: it does not exist for it (404), or its free quota is 0."""
    message = str(error).lower()
    return bool(re.search(r"\b404\b.*(?:model|not.?found)|not_found.*model|models/\S+ is not found", message)) or \
        bool(is_rate_error(error) and re.search(r"\blimit: ?0\b", message))


def is_overloaded_error(error: Exception) -> bool:
    """503 "high demand": the model is busy for minutes, not seconds."""
    message = str(error).lower()
    return "503" in message or "unavailable" in message or "overloaded" in message or "high demand" in message


def is_slow_error(error: Exception) -> bool:
    message = f"{type(error).__name__} {error}".lower()
    return any(k in message for k in ("timeout", "timed out", "deadline exceeded"))


def is_shared_input_quota_error(error: Exception) -> bool:
    """Detect project/API-key input-token quota errors shared across Gemini models. One that names its model, or says that
    this model has no quota at all, is about that model only: the next one can answer."""
    message = str(error).lower()
    if "permodel" in message or re.search(r"\blimit: ?0\b|\bmodel: ?[\w./-]+", message):
        return False
    return any(pattern in message for pattern in (
        "generate_content_free_tier_input_token_count",
        "generate_content_input_token_count",
        "input_token_count_per_minute",
        "input tokens per minute",
    ))


def is_rate_error(error: Exception) -> bool:
    message = str(error).lower()
    return any(k in message for k in ('429', 'resource_exhausted', 'rate_limit', 'quota'))


def is_daily_quota_error(error: Exception) -> bool:
    message = str(error).lower().replace(" ", "")
    return is_rate_error(error) and any(k in message for k in ("perday", "per-day", "requests_per_day", "per_day", "rpd"))


_RETRY_HINTS = (
    re.compile(r"retry in ([\d.]+)\s*s", re.IGNORECASE),
    re.compile(r"retry_delay\s*\{\s*seconds:\s*(\d+)", re.IGNORECASE),
    re.compile(r"\"?retrydelay\"?\s*:\s*\"([\d.]+)s\"", re.IGNORECASE),
)


# Groq and OpenAI: "try again in 7m12s", also about a day's quota (theirs comes back bit by bit, not at midnight)
_COME_BACK = re.compile(r"try again in (?=\d)(?:(\d+)h)?(?:(\d+)m(?!s))?(?:([\d.]*\d)(ms|s))?", re.IGNORECASE)


def come_back_seconds(error: Exception) -> float | None:
    if not (found := _COME_BACK.search(str(error))):
        return None
    try:
        seconds = float(found[3] or 0)
    except ValueError:
        return None
    return int(found[1] or 0) * 3600 + int(found[2] or 0) * 60 + (seconds / 1000 if (found[4] or "").lower() == "ms" else seconds)


def retry_delay_seconds(error: Exception) -> float | None:
    text = str(error)
    for pattern in _RETRY_HINTS:
        match = pattern.search(text)
        if match:
            try:
                return float(match.group(1))
            except ValueError:
                continue
    return None


def cooldown_seconds(error: Exception) -> int:
    """How long a model should rest after this error, based on what its provider reported."""
    if is_dropped_error(error):
        return DROPPED_COOLDOWN_SECONDS
    if is_rate_error(error) and (wait := come_back_seconds(error)) is not None:
        return int(min(86400, max(5.0, wait + 1)))
    if is_daily_quota_error(error) or is_missing_model_error(error):
        return seconds_until_quota_reset()
    if is_slow_error(error):
        return SLOW_COOLDOWN_SECONDS
    if is_overloaded_error(error):
        return OVERLOAD_COOLDOWN_SECONDS
    hint = retry_delay_seconds(error)
    if hint is not None:
        return int(min(COOLDOWN_SECONDS, max(5.0, hint + 1)))
    if is_rate_error(error):
        return RATE_COOLDOWN_SECONDS
    return TRANSIENT_COOLDOWN_SECONDS


def _reason(error: Exception) -> str:
    if is_dropped_error(error):
        return 'mất kết nối mạng'
    if is_daily_quota_error(error):
        return 'hết quota trong ngày'
    if is_rate_error(error):
        return 'chạm giới hạn/phút'
    if is_missing_model_error(error):
        return 'khoá này không dùng được model'
    if is_slow_error(error):
        return 'trả lời quá lâu'
    if is_overloaded_error(error):
        return 'Gemini đang quá tải'
    return 'lỗi tạm thời'


EMPTY = "trả lời rỗng"
PROBLEM_CHARS = 200


def _problem(error: Exception) -> str:
    """One line for the ledger: the reason, then the start of the error itself without secrets."""
    reason = "câu trả lời bị cắt" if isinstance(error, OutputTruncated) else \
        _reason(error) if is_retryable_error(error) else "lỗi không thử lại được"
    detail, _ = redact_text(" ".join(f"{type(error).__name__}: {error}".split()))
    return f"{reason} · {detail[:PROBLEM_CHARS]}"


def _is_empty(result, schema) -> bool:
    """The model answered nothing at all (a tool call without text is an answer)."""
    if result is None:
        return True
    if schema is not None or getattr(result, "tool_calls", None):
        return False
    return not _content_text(getattr(result, "content", result)).strip()


def _fmt_wait(seconds: int) -> str:
    return f"{seconds}s" if seconds < 120 else (f"{seconds // 60} phút" if seconds < 7200 else f"{seconds // 3600} giờ")


class OutputTruncated(Exception):
    """Gemini stopped because it hit the output limit (finish_reason MAX_TOKENS): the answer is cut off mid-way.

    Never retried on another model (the same prompt would run away again) and never applied: a cut-off
    `replace` once wrote a file without its last 70 lines. The code agent asks again once for smaller edits."""

    def __init__(self, model: str, output_tokens: int = 0):
        self.model, self.output_tokens = model, output_tokens
        super().__init__(f"{model}: câu trả lời bị cắt vì chạm giới hạn độ dài ({output_tokens} token)")


def _finish_reason(raw) -> str:
    meta = getattr(raw, "response_metadata", None) or {}
    reason = meta.get("finish_reason") or meta.get("finishReason") or ""
    return str(getattr(reason, "name", reason)).upper()


def _check_truncated(model, raw, usage: dict) -> None:
    if _finish_reason(raw).endswith("MAX_TOKENS"):
        raise OutputTruncated(getattr(model, "model", "?"), int((usage or {}).get("output_tokens") or 0))


@dataclass(eq=False)
class TurnUse:
    """What one turn used."""
    turn_models: list[str] = field(default_factory=list)
    route_models: list[str] = field(default_factory=list)
    turn_events: list[str] = field(default_factory=list)
    turn_calls: int = 0
    turn_cached: int = 0
    turn_input_tokens: int = 0
    turn_output_tokens: int = 0
    # how this turn was routed (for the turns log, see hub.usage.record_turn); "" = not routed = resumed turn
    last_model: str = ""          # model that answered the latest call (code agent: lite models get stricter checks)
    route_source: str = ""
    route_agent: str = ""
    handoff: str = ""
    turn_started: float = field(default_factory=time.time)


@dataclass(eq=False)
class UsageTracker:
    """Per-process counters: requests per model, cooldowns, and what happened in the current turn (``turn_calls`` and the
    other fields of TurnUse; turns that run at the same time do not mix: each thread context has its own).

    Durable per-day accounting lives in ``hub.usage.UsageLedger`` (see ``/usage``).
    """
    calls: dict[str, int] = field(default_factory=dict)
    failures: dict[str, int] = field(default_factory=dict)
    cooldowns: dict[str, float] = field(default_factory=dict)
    _latest: TurnUse = field(default_factory=TurnUse, repr=False)
    _here: ContextVar = field(default_factory=lambda: ContextVar("hub_turn_use", default=None), repr=False)

    @property
    def turn(self) -> TurnUse:
        return self._here.get() or self._latest

    def begin_turn(self):
        self._latest = TurnUse(last_model=self.last_model)
        self._here.set(self._latest)

    def note_route(self, source: str, agent: str):
        """Supervisor: forced | prefix | keyword | follow_up | chat | llm | single."""
        self.route_source, self.route_agent = source, agent
        cancel.working(agent)

    def note_handoff(self, agent: str):
        """The chat agent gave the turn to another agent: its request counts as routing."""
        self.mark_routing()
        self.handoff = agent
        cancel.working(agent)

    def mark_routing(self):
        """Supervisor gọi sau khi route xong: các model đã dùng tới giờ là để điều phối, không phải để trả lời."""
        self.route_models, self.turn_models = self.turn_models, []

    def cooldown_left(self, model: str) -> int:
        return max(0, int(self.cooldowns.get(model, 0) - time.time()))

    def is_cooling(self, model: str) -> bool:
        return self.cooldown_left(model) > 0

    def success(self, model: str, input_tokens: int = 0, output_tokens: int = 0):
        self.calls[model] = self.calls.get(model, 0) + 1
        self.last_model = model
        self.turn_calls += 1
        self.turn_input_tokens += int(input_tokens or 0)
        self.turn_output_tokens += int(output_tokens or 0)
        if model not in self.turn_models:
            self.turn_models.append(model)

    def cached_hit(self):
        self.turn_cached += 1

    def failure(self, model: str, error: Exception):
        self.failures[model] = self.failures.get(model, 0) + 1
        wait = cooldown_seconds(error)
        self.cooldowns[model] = time.time() + wait
        next_step = "dừng do quota input dùng chung" if is_shared_input_quota_error(error) else "chuyển model kế tiếp"
        self.turn_events.append(f'{model}: {_reason(error)} (nghỉ {_fmt_wait(wait)}) → {next_step}')

    def park(self, model: str, seconds: int, reason: str):
        self.cooldowns[model] = time.time() + seconds
        self.turn_events.append(f"{model}: {reason} → chuyển model kế tiếp")

    def next_model(self, pool: list[str]) -> str | None:
        return next((m for m in pool if not self.is_cooling(m)), None)

    def turn_summary(self) -> str:
        """'🔢 2 lần gọi · ~5.1k token' for the current turn ('' when nothing was called)."""
        if not self.turn_calls and not self.turn_cached:
            return ""
        tokens = self.turn_input_tokens + self.turn_output_tokens
        size = f"{tokens / 1000:.1f}k" if tokens >= 1000 else str(tokens)
        text = f"🔢 {self.turn_calls} lần gọi LLM · ~{size} token"
        if self.turn_cached:
            text += f" · {self.turn_cached} lần dùng cache"
        if others := [m for m in self.turn_models + self.route_models if provider_of(m)]:
            text += f" · nhờ {', '.join(dict.fromkeys(others))}"       # the user should know who read the message
        return text


def _of_the_turn(name: str) -> property:
    return property(lambda self: getattr(self.turn, name), lambda self, value: setattr(self.turn, name, value))


for _name in TurnUse.__dataclass_fields__:
    setattr(UsageTracker, _name, _of_the_turn(_name))

TRACKER = UsageTracker()


# --------------------------------------------------------------------------- helpers
def _image_marker(block: dict) -> str:
    """'[ảnh image/png sha256:…]': images are counted and logged by hash, never by their bytes.
    The hash also keeps cache keys distinct for different images with the same question."""
    image = block.get("image_url") if block.get("type") == "image_url" else block.get("url") or block.get("data") or block.get("file_uri")
    url = image.get("url", "") if isinstance(image, dict) else str(image or "")
    mime = url[5:url.find(";")] if url.startswith("data:") and ";" in url else block.get("mime_type", "image")
    part = str(block.get("video_metadata") or "")                  # another part of the same video is another question
    digest = hashlib.sha256((url + part).encode("utf-8", "replace")).hexdigest()[:12]
    kind = {"audio": "âm thanh", "video": "video"}.get(str(mime).split("/")[0], "ảnh")
    return f"[{kind} {mime} sha256:{digest}]"


def _content_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for b in content:
            if isinstance(b, dict) and b.get("type") in {"image_url", "image", "media"}:
                parts.append(_image_marker(b))
            elif isinstance(b, dict):
                parts.append(str(b.get("text", "")))
            else:
                parts.append(str(b))
        return "\n".join(parts)
    return "" if content is None else str(content)


def input_text(data) -> str:
    """Flatten a prompt (string or chat messages) into the text that is actually sent."""
    if isinstance(data, str):
        return data
    if isinstance(data, (list, tuple)):
        return "\n".join(input_text(item) for item in data)
    content = getattr(data, "content", None)
    if content is not None:
        return f"{getattr(data, 'type', 'msg')}: {_content_text(content)}"
    return str(data)


def _usage(message) -> dict:
    usage = getattr(message, "usage_metadata", None) or {}
    return usage if isinstance(usage, dict) else {}


def _output_text(result) -> str:
    if hasattr(result, "model_dump_json"):
        try:
            return result.model_dump_json()
        except Exception:
            swallowed()
            return ""
    content = getattr(result, "content", None)
    return _content_text(content) if content is not None else str(result or "")


def _encode(result) -> dict | None:
    from langchain_core.messages import BaseMessage
    if result is None:
        return None
    if isinstance(result, BaseMessage):
        return {"kind": "text", "content": result.content}
    if hasattr(result, "model_dump"):
        return {"kind": "model", "data": result.model_dump()}
    if isinstance(result, dict):
        return {"kind": "json", "data": result}
    return None


def _decode(payload, schema):
    if not isinstance(payload, dict):
        return None
    kind = payload.get("kind")
    if kind == "model" and schema is not None and hasattr(schema, "model_validate"):
        return schema.model_validate(payload.get("data") or {})
    if kind == "json":
        return payload.get("data")
    if kind == "text":
        from langchain_core.messages import AIMessage
        return AIMessage(content=payload.get("content") or "")
    return None


_STORES: dict[str, object] = {}


def _store(kind: str):
    """Ledger/cache bound to the current HUB_DATA_DIR (tests switch it per test)."""
    from .memory.store import data_dir
    key = f"{kind}:{data_dir()}"
    if key not in _STORES:
        _STORES[key] = UsageLedger() if kind == "ledger" else TTLCache()
    return _STORES[key]


def _quiet(action, *args, **kwargs):
    """Local accounting must never break an LLM call."""
    try:
        return action(*args, **kwargs)
    except Exception as exc:  # pragma: no cover - disk full, locked DB...
        logger.debug("usage accounting skipped: %s", exc)
        return None


def _written(model, data, writer, **kwargs):
    """The answer of a model that is read while it writes (hub.draft); the same message ``invoke`` gives, its text in one piece."""
    from langchain_core.messages import AIMessage
    whole, text = None, ""
    for chunk in model.stream(data, **kwargs):
        whole = chunk if whole is None else whole + chunk
        content = chunk.content
        text += content if isinstance(content, str) else "".join(
            b if isinstance(b, str) else b.get("text") or "" for b in content if isinstance(b, str) or b.get("type", "text") == "text")
        writer.feed(text)
    return AIMessage(content=text, usage_metadata=getattr(whole, "usage_metadata", None), response_metadata=getattr(whole, "response_metadata", None) or {})


class ModelRouter:

    def __init__(self, models, tracker: UsageTracker | None = None, agent: str | None = None, plain_models=None):
        self.models = models
        self.tracker = tracker or TRACKER
        self.agent = agent
        # same models without a thinking budget: used when a model rejects the thinking config (HTTP 400)
        self.plain = {m.model: m for m in (plain_models or [])}

    @staticmethod
    def _call(model, data, schema, writer=None, **kwargs):
        if schema is None:
            result = _written(model, data, writer, **kwargs) if writer and hasattr(model, "stream") else model.invoke(data, **kwargs)
            _check_truncated(model, result, _usage(result))
            return result, _usage(result)
        try:
            runnable = model.with_structured_output(schema, include_raw=True)
        except TypeError:
            runnable = model.with_structured_output(schema)
        out = runnable.invoke(data, **kwargs)
        if isinstance(out, dict) and "parsed" in out and "raw" in out:
            _check_truncated(model, out.get("raw"), _usage(out.get("raw")))
            if out.get("parsed") is None and out.get("parsing_error") is not None:
                error = out["parsing_error"]
                raise error if isinstance(error, Exception) else ValueError(str(error))
            return out.get("parsed"), _usage(out.get("raw"))
        return out, {}

    def _invoke(self, input_data, structured_schema=None, **kwargs):
        redactor = Redactor()
        safe_input = redactor.redact_input(input_data)
        prompt = input_text(safe_input)
        estimate = estimate_tokens(prompt)
        schema_name = getattr(structured_schema, "__name__", str(structured_schema)) if structured_schema else "text"

        ttl = llm_cache_ttl(self.agent) if not kwargs else 0
        key = cache_key("llm", self.agent or "", schema_name, prompt) if ttl else ""
        if ttl:
            hit = _quiet(lambda: _decode(_store("cache").get(key), structured_schema))
            if hit is not None:
                self.tracker.cached_hit()
                _quiet(_store("ledger").record, self.agent, "cache", 0, 0, cached=True)
                return redactor.restore_obj(hit)

        allowance.take()
        writer = draft.writer(redactor.restore) if structured_schema is None else None
        errors = []
        attempted = False
        empty = None                    # (result,) of a model that answered nothing: the next one is asked, once
        images = has_images(safe_input)
        audio = has_audio(safe_input)
        others_only = False             # Gemini's shared input quota is used up: only other providers are left
        drops: dict[str, int] = {}     # provider -> connections that failed in this call
        pool = list(self.models)
        for place, model in enumerate(pool):
            model_name = model.model
            if self.tracker.is_cooling(model_name):
                continue
            if others_only and not provider_of(model_name) or drops.get(provider_of(model_name), 0) >= MAX_DROPS:
                continue
            if images and not getattr(model, "accepts_images", True):
                continue                        # a text-only provider model (see HUB_VISION_MODELS)
            if audio and provider_of(model_name):
                continue                        # voice: only Gemini models take audio
            wait = LIMITER.wait_seconds(model_name, estimate, _quiet(_store, "ledger"))
            if wait is None:
                self.tracker.park(model_name, seconds_until_quota_reset(), "đã dùng hết RPD đặt trong HUB_LIMITS")
                continue
            hurry = side.during() is not None and any(not self.tracker.is_cooling(m.model) for m in pool[place + 1:])
            if wait > (min(1.0, max_wait_seconds()) if hurry else max_wait_seconds()):      # the working agent used up the minute
                self.tracker.turn_events.append(
                    f"{model_name}: cần chờ {wait:.0f}s cho RPM/TPM (> HUB_RATE_MAX_WAIT) → chuyển model kế tiếp")
                continue
            if wait > 0:
                progress_detail(f"chờ lượt RPM/TPM của {model_name} ~{wait:.0f}s")
                cancel.sleep(wait)
            who = provider_of(model_name).capitalize() or "Gemini"
            progress_detail(f"đổi sang {model_name}, chờ {who}" if attempted else f"chờ {who} ({model_name})")
            attempted = True
            started = time.monotonic()
            try:
                logger.info('Trying model: %s', model_name)
                try:
                    result, usage = cancel.waiting(self._call, model, safe_input, structured_schema, writer, **kwargs)
                except Exception as error:
                    plain = self.plain.get(model_name)
                    if plain is None or plain is model or not is_thinking_config_error(error):
                        raise
                    logger.warning('Model %s rejected the thinking budget, retrying without it: %s', model_name, error)
                    self.models = [plain if m is model else m for m in self.models]     # remember for this process
                    model = plain
                    result, usage = cancel.waiting(self._call, model, safe_input, structured_schema, writer, **kwargs)
                logger.info('Model succeeded: %s', model_name)
            except Exception as error:
                if writer:
                    writer.drop()
                _quiet(_store("ledger").record, self.agent, model_name, 0, 0, ok=False,
                       problem=_quiet(_problem, error) or "không rõ", seconds=time.monotonic() - started)
                passed_over = provider_of(model_name) and not isinstance(error, OutputTruncated) and model is not self.models[-1]
                if not is_retryable_error(error) and not passed_over:
                    raise                       # (another provider's model that refuses the request: the next may do it)
                logger.warning('Model %s failed: %s', model_name, error)
                if is_dropped_error(error):
                    drops[provider_of(model_name)] = drops.get(provider_of(model_name), 0) + 1
                    if sum(drops.values()) == 1:                      # the best model that is free, once more
                        pool.insert(place + 1, model)
                        errors.append(error)
                        cancel.sleep(1)
                        continue
                self.tracker.failure(model_name, error)
                errors.append(error)
                if is_shared_input_quota_error(error):
                    if not images and not audio and any(provider_of(m.model) and not self.tracker.is_cooling(m.model) for m in self.models):
                        others_only = True
                        continue
                    raise RuntimeError(
                        "Gemini đang chạm giới hạn input tokens/phút dùng chung cho API key. "
                        "Agent Hub đã dừng failover để tránh gọi thử các model khác vô ích. "
                        "Hãy giảm context đầu vào hoặc chờ quota được làm mới rồi thử lại."
                    ) from error
                continue

            tokens_in = int(usage.get("input_tokens") or estimate)
            tokens_out = int(usage.get("output_tokens") or estimate_tokens(_output_text(result)))
            LIMITER.record(model_name, tokens_in + tokens_out)
            self.tracker.success(model_name, tokens_in, tokens_out)
            nothing = _is_empty(result, structured_schema)
            _quiet(_store("ledger").record, self.agent, model_name, tokens_in, tokens_out,
                   seconds=time.monotonic() - started, problem=EMPTY if nothing else "")
            _quiet(log_egress, agent=self.agent, model=model_name, prompt=prompt, input_tokens=tokens_in,
                   output_tokens=tokens_out, redactions=redactor.counts)
            if nothing:
                logger.warning('Model %s answered nothing', model_name)
                if empty is None:
                    empty = (result,)
                    self.tracker.turn_events.append(f"{model_name}: {EMPTY} → chuyển model kế tiếp")
                    continue
                break
            if ttl:
                payload = _encode(result)
                if payload is not None:
                    _quiet(_store("cache").set, key, payload, ttl)
            return redactor.restore_obj(result)
        if empty is not None:
            return redactor.restore_obj(empty[0])       # the caller says so to the user
        if errors and all(map(is_dropped_error, errors)):
            raise RuntimeError("Không kết nối được tới model. Kiểm tra mạng rồi gửi lại.") from errors[-1]
        if errors:
            raise RuntimeError('Tất cả model trong MODEL_POOL đều không khả dụng.') from errors[-1]
        raise RuntimeError('Không còn model khả dụng trong MODEL_POOL (đang nghỉ do quota/rate limit; xem /models).')

    def invoke(self, input_data, **kwargs):
        return self._invoke(input_data, **kwargs)

    def with_structured_output(self, schema, **kwargs):
        return StructuredOutputRouter(self, schema, kwargs)


class StructuredOutputRouter:

    def __init__(self, router, schema, config):
        self.router = router
        self.schema = schema
        self.config = config

    def invoke(self, input_data, **kwargs):
        return self.router._invoke(input_data, structured_schema=self.schema, **self.config, **kwargs)


# Thinking budget per agent (tokens the model may spend reasoning before it answers: costs tokens, not requests).
# None = model default. Override with HUB_THINKING_<AGENT> (0 = off, -1 = dynamic); HUB_THINKING=false turns it off.
# The supervisor keeps the model default: some models reject 0 ("cannot turn thinking off") with a bare HTTP 400.
THINKING_DEFAULTS = {"chat": 1024, "qa": 1024, "research": 1024, "code": 4096, "code_strong": 8192, "code_alt": 8192,
                     "manager": 2048, "supervisor": 0}
# Every other agent thinks a little: a big model left to its default can think for a minute on a one-line answer.
OTHER_THINKING = 512


def thinking_budget(agent: str | None) -> int | None:
    if os.getenv("HUB_THINKING", "").strip().casefold() in {"0", "false", "off", "no"}:
        return None
    raw = os.getenv(f"HUB_THINKING_{agent.upper()}", "").strip() if agent else ""
    if raw:
        try:
            return max(-1, int(raw))
        except ValueError:
            return THINKING_DEFAULTS.get(agent or "", OTHER_THINKING)
    return THINKING_DEFAULTS.get(agent or "", OTHER_THINKING)


# Output cap per agent (tokens, thinking included). A normal patch is 2-8k tokens; 32k still fits a ~2000-line file
# rewrite, and a model that runs away (repeating itself) stops at half of Gemini's 65k default, saving time and TPM.
MAX_OUTPUT_DEFAULTS = {"code": 32768, "code_strong": 32768, "code_alt": 32768}


def max_output_tokens(agent: str | None) -> int | None:
    """HUB_MAX_OUTPUT_<AGENT> overrides (0 = model default)."""
    raw = os.getenv(f"HUB_MAX_OUTPUT_{agent.upper()}", "").strip() if agent else ""
    if raw:
        try:
            value = int(raw)
        except ValueError:
            return MAX_OUTPUT_DEFAULTS.get(agent or "")
        return value if value > 0 else None
    if agent in {"code_strong", "code_alt"} and os.getenv("HUB_MAX_OUTPUT_CODE", "").strip():
        return max_output_tokens("code")
    return MAX_OUTPUT_DEFAULTS.get(agent or "")


def is_thinking_config_error(error: Exception) -> bool:
    """A 400 from a model called with a thinking budget (Gemini often says only "invalid argument")."""
    text = str(error).casefold()
    return "thinking" in text or "invalid_argument" in text or "400" in text


def _is_lite(model: str) -> bool:
    return "lite" in model.casefold()


def get_model_router(agent: str | None = None):
    """Return a shared router; optional per-agent model preference precedes the common fallback pool.

    `code_strong` without HUB_MODEL_CODE_STRONG puts the non-lite models (flash/pro) first, lite ones last.
    `code_alt` (a second opinion when the Code Agent is stuck) without HUB_MODEL_CODE_ALT starts with the model that
    comes SECOND in that order, so it is a different model from the one that got stuck.
    The pool is worked out on every call, so a `/model` switch applies to the next call (one router per pool)."""
    return _router(agent, tuple(pool_for(agent)))


@lru_cache(maxsize=32)
def _router(agent: str | None, pool: tuple[str, ...]):
    pool = list(pool)
    budget, cap = thinking_budget(agent), max_output_tokens(agent)
    extra = {"timeout": wait} if (wait := answer_timeout(agent)) else {}
    if budget is None:
        return ModelRouter(get_llm_models(pool, max_output_tokens=cap, **extra), agent=agent)
    return ModelRouter(get_llm_models(pool, thinking_budget=budget, max_output_tokens=cap, **extra), agent=agent,
                       plain_models=get_llm_models(pool, max_output_tokens=cap, **extra))


def answer_timeout(agent: str | None) -> float | None:
    """Seconds a model may take before the next one is asked (HUB_MODEL_TIMEOUT, 0 = no limit). The Code Agent writes
    long patches: HUB_MODEL_TIMEOUT_CODE, 150 s. A long video: HUB_MODEL_TIMEOUT_VIDEO, 240 s. A chat answer takes 1-10 s; an overloaded model holds the line until
    the end and then fails (299 s once), so waiting longer only makes the user wait."""
    code = (agent or "").startswith("code")
    raw, default = (os.getenv("HUB_MODEL_TIMEOUT_CODE", "150"), 150.0) if code else \
        (os.getenv("HUB_MODEL_TIMEOUT_VIDEO", "240"), 240.0) if agent == "video" else \
        (os.getenv("HUB_MODEL_TIMEOUT") or ("45" if agent == "chat" else "90"), 90.0)
    try:
        value = float(raw)
    except ValueError:
        value = default
    return value if value > 0 else None


get_model_router.cache_clear = _router.cache_clear


def pool_for(agent: str | None) -> list[str]:
    """Model names in the order the router tries them for this agent: a `/model` choice first, then
    HUB_MODEL_<AGENT>, then the pool, then other providers the user has a key for (config.fallback_models)."""
    from .model_choice import chosen
    preferred = chosen(agent) or (os.getenv(f"HUB_MODEL_{agent.upper()}") if agent else None)
    rest = [m for m in MODEL_POOL if m != preferred]
    if agent in {"code_strong", "code_alt"} and not preferred:
        rest = [m for m in rest if not _is_lite(m)] + [m for m in rest if _is_lite(m)]
        if agent == "code_alt" and len(rest) > 1:
            strong = os.getenv("HUB_MODEL_CODE_STRONG", "").strip() or rest[0]
            rest = [m for m in rest if m != strong] + [strong]
    rest += [m for m in fallback_models(agent) if m != preferred and m not in rest]
    return ([preferred] if preferred else []) + rest


def get_llm(agent: str | None = None):
    """Return the shared ModelRouter, optionally using an agent-specific preferred model."""
    return get_model_router(agent)
