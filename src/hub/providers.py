"""Other model providers next to Gemini, through their OpenAI-compatible chat API (stdlib HTTP, no extra package).

A model name with a provider prefix in ``HUB_MODELS`` / ``HUB_MODEL_<AGENT>`` goes here; a plain name stays Gemini:

* ``groq:<model>``        — Groq (free tier, very fast; key ``GROQ_API_KEY``), e.g. ``groq:llama-3.3-70b-versatile``
* ``openrouter:<model>``  — OpenRouter (``:free`` models cost nothing; key ``OPENROUTER_API_KEY``)
* ``ollama:<model>``      — Ollama on this machine (0 requests to the internet; ``OLLAMA_BASE_URL``,
                             default http://localhost:11434/v1), e.g. ``ollama:qwen2.5-coder:7b``
* ``openai:<model>``      — any OpenAI-compatible endpoint: ``OPENAI_BASE_URL`` (default https://api.openai.com/v1)
                             and ``OPENAI_API_KEY`` (may be empty for a local server)
* ``<name>:<model>``      — endpoints of your own in ``HUB_OPENAI_ENDPOINTS``, ``;``-separated
                             ``name=base_url[|KEY_ENV_VAR]``, e.g.
                             ``lmstudio=http://localhost:1234/v1;together=https://api.together.xyz/v1|TOGETHER_API_KEY``

Every call still goes through the gateway (``model_router.ModelRouter``): redaction, cache, limits, failover,
ledger and egress log work the same. Errors are raised with the words the gateway already understands
(429 / quota / 503 / timeout), so a provider that is down or out of quota simply hands over to the next model.
Images are only sent to models listed in ``HUB_VISION_MODELS``; other models are skipped for those calls.
"""
from __future__ import annotations

import json
import os
import re
import socket
import urllib.error
import urllib.request
from contextlib import contextmanager
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from langchain_core.runnables import RunnableLambda

from .faults import swallowed

PROVIDERS = {
    # name: (base URL or env var holding it, default URL, key env var ("" = no key))
    "groq": ("", "https://api.groq.com/openai/v1", "GROQ_API_KEY"),
    "openrouter": ("", "https://openrouter.ai/api/v1", "OPENROUTER_API_KEY"),
    "ollama": ("OLLAMA_BASE_URL", "http://localhost:11434/v1", ""),
    "openai": ("OPENAI_BASE_URL", "https://api.openai.com/v1", "OPENAI_API_KEY"),
}
_ENDPOINT_NAME = re.compile(r"^[a-z][a-z0-9_-]{1,30}$")


def endpoints(raw: str | None = None) -> dict[str, tuple[str, str, str]]:
    """Named OpenAI-compatible endpoints from ``HUB_OPENAI_ENDPOINTS`` ("name=url[|KEY_ENV]", ";"-separated).
    A name that is not a plain word, or would shadow a built-in provider, is ignored."""
    found = {}
    for entry in (os.getenv("HUB_OPENAI_ENDPOINTS", "") if raw is None else raw).split(";"):
        name, sep, rest = entry.strip().partition("=")
        name = name.strip().casefold()
        url, _, key_env = rest.partition("|")
        if sep and _ENDPOINT_NAME.match(name) and name not in PROVIDERS and url.strip().startswith(("http://",
                                                                                                    "https://")):
            found[name] = ("", url.strip(), key_env.strip())
    return found


def registry() -> dict[str, tuple[str, str, str]]:
    """Built-in providers + the endpoints of HUB_OPENAI_ENDPOINTS."""
    return {**PROVIDERS, **endpoints()}
_THINK = re.compile(r"<think>.*?</think>\s*", re.DOTALL | re.IGNORECASE)
_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


def provider_of(name: str) -> str:
    """'groq' for 'groq:llama-3.3-70b'; '' for a Gemini model."""
    head, sep, _ = str(name or "").partition(":")
    return head.casefold() if sep and head.casefold() in registry() else ""


def base_url(provider: str) -> str:
    env, default, _ = registry()[provider]
    return (os.getenv(env, "").strip() if env else "") or default


def api_key(provider: str) -> str:
    key_env = registry()[provider][2]
    return os.getenv(key_env, "").strip() if key_env else ""


def missing_key(name: str) -> str:
    """The env var a provider model still needs ('' when it is usable)."""
    provider = provider_of(name)
    key_env = registry()[provider][2] if provider else ""
    if provider == "openai" and os.getenv("OPENAI_BASE_URL", "").strip():
        return ""                     # a local / self-hosted OpenAI-compatible server may need no key
    return key_env if key_env and not api_key(provider) else ""


def vision_models() -> set[str]:
    return {m.strip() for m in os.getenv("HUB_VISION_MODELS", "").split(",") if m.strip()}


def has_images(data) -> bool:
    if isinstance(data, (list, tuple)):
        return any(has_images(item) for item in data)
    content = getattr(data, "content", None)
    return isinstance(content, list) and any(
        isinstance(b, dict) and b.get("type") in {"image_url", "image", "media"} for b in content)



def has_audio(data) -> bool:
    """Audio blocks ({"type": "media", "mime_type": "audio/..."}): only Gemini models take them."""
    if isinstance(data, (list, tuple)):
        return any(has_audio(item) for item in data)
    content = getattr(data, "content", None)
    return isinstance(content, list) and any(
        isinstance(b, dict) and str(b.get("mime_type", "")).startswith(("audio/", "video/")) for b in content)


# --------------------------------------------------------------------------- message conversion
_ROLES = {"system": "system", "human": "user", "ai": "assistant", "tool": "user", "function": "user"}


def _content(content) -> Any:
    if isinstance(content, str):
        return content
    parts = []
    for block in content or []:
        if isinstance(block, str):
            parts.append({"type": "text", "text": block})
        elif isinstance(block, dict) and block.get("type") == "image_url":
            image = block.get("image_url")
            parts.append({"type": "image_url", "image_url": image if isinstance(image, dict) else {"url": image}})
        elif isinstance(block, dict) and block.get("type") in {"image", "media"}:
            url = block.get("url") or f"data:{block.get('mime_type', 'image/png')};base64,{block.get('data', '')}"
            parts.append({"type": "image_url", "image_url": {"url": url}})
        elif isinstance(block, dict):
            parts.append({"type": "text", "text": str(block.get("text", ""))})
    if all(p["type"] == "text" for p in parts):
        return "\n".join(p["text"] for p in parts)
    return parts


def to_openai(messages: list[BaseMessage]) -> list[dict]:
    out = []
    for message in messages:
        role = _ROLES.get(getattr(message, "type", "human"), "user")
        content = _content(message.content)
        if getattr(message, "type", "") == "tool":
            content = f"Kết quả tool:\n{content}"
        if out and out[-1]["role"] == role and isinstance(content, str) and isinstance(out[-1]["content"], str):
            out[-1]["content"] += "\n\n" + content        # some servers reject two messages of the same role
        else:
            out.append({"role": role, "content": content})
    return out


# --------------------------------------------------------------------------- HTTP
@contextmanager
def _posted(url: str, payload: dict, key: str, timeout: int):
    """The open answer of a POST. Errors, also while it is read, come with the words the gateway knows."""
    headers = {"Content-Type": "application/json", "User-Agent": "agent-hub"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    request = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            yield response
    except urllib.error.HTTPError as error:
        body = error.read().decode("utf-8", "replace")[:600]
        retry = error.headers.get("retry-after") if error.headers else None
        hint = f" retry in {retry}s" if retry and retry.replace(".", "", 1).isdigit() else ""
        if error.code in {401, 403, 404}:
            # wrong key, no access, model renamed/retired: this model is unusable, the next one may work
            raise RuntimeError(f"service unavailable ({error.code}: sai key, không có quyền hoặc model không còn): "
                               f"{body}") from None
        raise RuntimeError(f"{error.code} {error.reason}: {body}{hint}") from None
    except (TimeoutError, socket.timeout) as error:
        raise RuntimeError(f"timeout sau {timeout}s") from error
    except urllib.error.URLError as error:
        # nothing listening (Ollama not started) / DNS / offline: let the gateway move on to the next model
        raise RuntimeError(f"503 service unavailable: không kết nối được {url} ({error.reason})") from None


def _post(url: str, payload: dict, key: str, timeout: int) -> dict:
    with _posted(url, payload, key, timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def _pieces(url: str, payload: dict, key: str, timeout: int):
    """The parts of a streamed answer (server-sent events, "data: {...}" lines)."""
    with _posted(url, payload, key, timeout) as response:
        for line in response:
            data = line.decode("utf-8", "replace").strip()
            if data.startswith("data:") and data != "data: [DONE]":
                yield json.loads(data[5:])


def _spoken(text: str) -> str:
    """An unfinished answer without the thinking some models write in front of it."""
    text = _THINK.sub("", text)
    begun = text.rfind("<")
    if begun >= 0 and "<think>".startswith(text[begun:begun + 7].lower()):
        text = text[:begun]
    return text.lstrip()


class OpenAICompatChat(BaseChatModel):
    """Chat model for an OpenAI-compatible endpoint. ``model`` keeps the prefixed name the gateway logs."""

    model: str
    api_model: str
    provider: str
    temperature: float = 0.2
    max_output_tokens: int | None = None
    timeout: int = 180
    accepts_images: bool = False

    @property
    def _llm_type(self) -> str:
        return f"openai-compatible:{self.provider}"

    @classmethod
    def from_name(cls, name: str, temperature: float = 0.2, max_output_tokens: int | None = None):
        provider = provider_of(name)
        return cls(model=name, api_model=name.split(":", 1)[1], provider=provider, temperature=temperature,
                   max_output_tokens=max_output_tokens, accepts_images=name in vision_models())

    def _payload(self, messages: list[BaseMessage], stop=None) -> dict[str, Any]:
        if missing_key(self.model):
            raise RuntimeError(f"{self.model}: thiếu {registry()[self.provider][2]} trong .env")
        payload: dict[str, Any] = {"model": self.api_model, "messages": to_openai(messages),
                                   "temperature": self.temperature}
        if self.max_output_tokens:
            payload["max_tokens"] = self.max_output_tokens
        if stop:
            payload["stop"] = stop
        return payload

    @property
    def _url(self) -> str:
        return f"{base_url(self.provider).rstrip('/')}/chat/completions"

    def _request(self, messages: list[BaseMessage], json_mode: bool = False, stop=None) -> dict:
        payload = self._payload(messages, stop)
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        key = api_key(self.provider)
        try:
            return _post(self._url, payload, key, self.timeout)
        except RuntimeError as error:
            if json_mode and str(error).startswith("400"):
                payload.pop("response_format")      # a model without JSON mode: ask in words only
                return _post(self._url, payload, key, self.timeout)
            raise

    def _message(self, data: dict) -> AIMessage:
        choice = (data.get("choices") or [{}])[0]
        if "error" in data and not data.get("choices"):
            raise RuntimeError(f"{self.model}: {json.dumps(data['error'], ensure_ascii=False)[:400]}")
        text = _THINK.sub("", str((choice.get("message") or {}).get("content") or "")).strip()
        usage = data.get("usage") or {}
        finish = str(choice.get("finish_reason") or "")
        meta = {"finish_reason": "MAX_TOKENS" if finish == "length" else finish.upper(), "model_name": self.model}
        message = AIMessage(content=text, response_metadata=meta)
        if usage:
            tokens_in, tokens_out = int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0)
            message.usage_metadata = {"input_tokens": tokens_in, "output_tokens": tokens_out,
                                      "total_tokens": tokens_in + tokens_out}
        return message

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        return ChatResult(generations=[ChatGeneration(message=self._message(self._request(messages, stop=stop)))])

    def _stream(self, messages, stop=None, run_manager=None, **kwargs):
        payload = {**self._payload(messages, stop), "stream": True, "stream_options": {"include_usage": True}}
        written, given, last = "", "", {}
        try:
            for piece in _pieces(self._url, payload, api_key(self.provider), self.timeout):
                if piece.get("error") and not piece.get("choices"):
                    raise RuntimeError(f"{self.model}: {json.dumps(piece['error'], ensure_ascii=False)[:400]}")
                last["usage"] = piece.get("usage") or last.get("usage")
                choice = (piece.get("choices") or [{}])[0]
                last["finish"] = choice.get("finish_reason") or last.get("finish")
                written += str((choice.get("delta") or {}).get("content") or "")
                if len(shown := _spoken(written)) > len(given):
                    yield ChatGenerationChunk(message=AIMessageChunk(content=shown[len(given):]))
                    given = shown
        except RuntimeError as error:
            if given or not str(error).startswith("400"):
                raise
            whole = self._message(self._request(messages, stop=stop))           # a server that cannot stream
        else:
            whole = self._message({"choices": [{"message": {"content": ""}, "finish_reason": last.get("finish")}], "usage": last.get("usage")})
        yield ChatGenerationChunk(message=AIMessageChunk(content=whole.content, usage_metadata=whole.usage_metadata, response_metadata=whole.response_metadata))

    def with_structured_output(self, schema, *, include_raw: bool = False, **kwargs):
        """JSON mode + the schema in the prompt, validated with pydantic (no tool calling needed)."""
        def run(data):
            messages = self._convert_input(data).to_messages()
            instruction = ("Trả lời CHỈ bằng một đối tượng JSON hợp lệ (không markdown, không lời dẫn) theo đúng "
                           f"JSON schema sau:\n{json.dumps(_json_schema(schema), ensure_ascii=False)}")
            raw = self._message(self._request([*messages, _human(instruction)], json_mode=True))
            try:
                parsed, error = _parse(schema, str(raw.content)), None
            except Exception as exc:     # the gateway decides: a parsing error is not retried on this model
                parsed, error = None, exc
                if not include_raw:
                    raise
            return {"raw": raw, "parsed": parsed, "parsing_error": error} if include_raw else parsed
        return RunnableLambda(run)


def _human(text: str):
    from langchain_core.messages import HumanMessage
    return HumanMessage(content=text)


def _json_schema(schema) -> dict:
    if isinstance(schema, dict):
        return schema
    if hasattr(schema, "model_json_schema"):
        return schema.model_json_schema()
    from pydantic import TypeAdapter
    return TypeAdapter(schema).json_schema()


def _parse(schema, text: str):
    text = _FENCE.sub("", _THINK.sub("", text).strip()).strip()
    start, end = text.find("{"), text.rfind("}")
    if start > 0 or (end != -1 and end < len(text) - 1):
        text = text[start:end + 1] if start != -1 and end > start else text
    if hasattr(schema, "model_validate_json"):
        return schema.model_validate_json(text)
    data = json.loads(text)
    if isinstance(schema, dict):
        return data
    from pydantic import TypeAdapter
    return TypeAdapter(schema).validate_python(data)


def ollama_reachable(timeout: float = 1.5) -> bool:
    url = base_url("ollama").rstrip("/") + "/models"
    try:
        with urllib.request.urlopen(url, timeout=timeout):
            return True
    except Exception:
        swallowed()
        return False
