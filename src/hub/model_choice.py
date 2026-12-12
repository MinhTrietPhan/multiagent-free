"""`/model`: switch the model from the chat (CLI, Telegram, VS Code), no restart.

* ``/model``                     the models, which one each agent uses first, and how to switch
* ``/model <tên>`` / ``/model <số>``  every agent tries this model first (the usual pool stays behind it as fallback)
* ``/model <agent> <tên>``       only that agent (chat, qa, code, research, supervisor, git, data, browse, vision)
* ``/model reset`` · ``/model <agent> reset``   back to the .env setting

The choice is saved in ``<data dir>/model_choice.json`` and read on every model call (cheap: mtime cache), so a
switch in Telegram also applies to the VS Code panel and the CLI. It comes before ``HUB_MODEL_<AGENT>``.
Names: Gemini as is (``gemini-2.5-flash``); other providers with a prefix: ``groq:``, ``openrouter:``, ``ollama:``,
``openai:`` and the endpoints of ``HUB_OPENAI_ENDPOINTS`` (see providers.py).
"""
from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path

ALL = "*"
AGENTS = ("chat", "qa", "code", "research", "supervisor", "git", "data", "browse", "vision", "context")
_NAME = re.compile(r"^[\w.\-/:@]+$")
_RESET = {"reset", "default", "mặc định", "mac dinh", "bỏ", "bo", "off"}
_LOCK = threading.Lock()
_cache: dict[str, tuple[float, dict]] = {}


def _path() -> Path:
    from .memory.store import data_dir
    return data_dir() / "model_choice.json"


def load() -> dict[str, str]:
    path = _path()
    try:
        stamp = path.stat().st_mtime
    except OSError:
        return {}
    cached = _cache.get(str(path))
    if cached and cached[0] == stamp:
        return dict(cached[1])
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        data = {str(k): str(v) for k, v in data.items() if v} if isinstance(data, dict) else {}
    except (OSError, ValueError):
        data = {}
    _cache[str(path)] = (stamp, data)
    return dict(data)


def _save(data: dict[str, str]) -> None:
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)
    _cache.pop(str(path), None)


def _scope(agent: str | None) -> str | None:
    """The /model scope a router key belongs to: code_strong / code_alt follow `code`."""
    if not agent:
        return None
    base = agent.split("_", 1)[0]
    return base if base in AGENTS else agent


def chosen(agent: str | None) -> str | None:
    """Model picked with /model for this router key (agent first, then the all-agents choice)."""
    data = load()
    if not data:
        return None
    scope = _scope(agent)
    return (data.get(scope) if scope else None) or data.get(ALL)


def set_choice(scope: str, model: str | None) -> None:
    with _LOCK:
        data = load()
        if model:
            data[scope] = model
        else:
            data.pop(scope, None)
        _save(data)


def candidates() -> list[str]:
    """Models worth offering by number: the pool, the per-agent .env models, what was chosen before."""
    from .config import MODEL_POOL
    names = list(MODEL_POOL)
    names += [os.getenv(f"HUB_MODEL_{a.upper()}", "").strip() for a in (*AGENTS, "code_strong")]
    names += list(load().values())
    return list(dict.fromkeys(n for n in names if n))


def check(model: str) -> str:
    """'' when the name can be used, else why not."""
    from .providers import missing_key, provider_of, registry
    if not _NAME.match(model):
        return f"Tên model không hợp lệ: {model!r}"
    head, sep, _ = model.partition(":")
    if sep and not provider_of(model) and not model.startswith(("gemini", "models/")):
        names = ", ".join(sorted(registry()))
        return f"Không có provider `{head}`. Dùng: {names} (thêm endpoint riêng bằng HUB_OPENAI_ENDPOINTS)."
    if not sep and not (os.getenv("GOOGLE_API_KEY") or os.getenv("GEMINI_API_KEY")):
        return "Model Gemini cần GOOGLE_API_KEY trong .env."
    if need := missing_key(model):
        return f"`{model}` cần {need} trong .env."
    return ""


def report() -> str:
    from .model_router import pool_for
    data = load()
    names = candidates()
    lines = ["**Model** (đổi ngay, không cần khởi động lại):"]
    for number, name in enumerate(names, 1):
        mark = " ← đang chọn cho mọi agent" if data.get(ALL) == name else ""
        problem = check(name)
        lines.append(f"{number}. `{name}`{mark}" + (f" — ⚠️ {problem}" if problem else ""))
    lines += ["", "Agent dùng trước tiên:"]
    for agent in ("chat", "qa", "code", "research", "supervisor"):
        source = "/model" if data.get(agent) or data.get(ALL) else (".env" if os.getenv(f"HUB_MODEL_{agent.upper()}")
                                                                      else "pool")
        lines.append(f"- {agent}: `{pool_for(agent)[0]}` ({source})")
    lines += ["", "Đổi: `/model <số | tên>` (mọi agent) · `/model code <số | tên>` (một agent) · `/model reset`.",
              "Provider khác: `groq:…`, `openrouter:…`, `ollama:…`, `openai:…` (OPENAI_BASE_URL) hoặc endpoint trong "
              "HUB_OPENAI_ENDPOINTS. Model chọn hết quota thì tự chuyển sang model kế tiếp trong pool."]
    return "\n".join(lines)


def model_command(arg: str) -> str:
    """Reply of `/model [agent] [name | number | reset]`."""
    words = " ".join((arg or "").split()).split(" ") if (arg or "").strip() else []
    if not words or words[0].casefold() in {"list", "ls", "?"}:
        return report()
    scope = ALL
    if words[0].casefold() in AGENTS and (len(words) > 1 or words[0].casefold() not in candidates()):
        scope, words = words[0].casefold(), words[1:]
        if not words:
            current = load().get(scope)
            return f"{scope}: `{current}` (chọn bằng /model)" if current else f"{scope}: chưa chọn riêng. " \
                   f"Dùng `/model {scope} <tên>`."
    value = " ".join(words).strip()
    who = "mọi agent" if scope == ALL else f"agent {scope}"
    if value.casefold() in _RESET:
        if scope == ALL:
            with _LOCK:
                _save({})
            return "Đã bỏ mọi lựa chọn /model: dùng lại model trong .env (HUB_MODELS / HUB_MODEL_<AGENT>)."
        set_choice(scope, None)
        return f"Đã bỏ model riêng của {who}."
    if value.isdigit():
        names = candidates()
        if not 1 <= int(value) <= len(names):
            return f"Không có số {value}. Gõ /model để xem danh sách."
        value = names[int(value) - 1]
    problem = check(value)
    if problem.startswith(("Tên model", "Không có provider")):
        return problem
    set_choice(scope, value)
    note = f"\n⚠️ {problem} Đến khi có, hub dùng model kế tiếp trong pool." if problem else ""
    return f"✅ Từ giờ {who} dùng `{value}` trước (hết quota/lỗi thì tự chuyển sang model khác trong pool).{note}"
