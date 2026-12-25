"""Settings page backend (UI-agnostic): read everything the page shows, validate and save what it edits.

Sections:
* overview  — versions, paths, workspace roots, agents and the model each one uses, optional packages;
* env       — a curated set of `.env` keys (models, privacy, research, Telegram...). Secrets are never
              returned, only "set / not set" plus the last 4 characters; an empty secret field keeps the value;
* code      — Code Agent settings (`code-agent.json`, same validation as `/code config`; `auto` stays hand-only);
* mcp       — MCP servers the hub connects to (`mcp.json`) + a connection test, and how to use the hub AS a server.
              Keys in them go out masked, and a masked value that comes back means "as it was";
* reports   — /usage, /privacy, /doctor text.

Writing `.env` keeps comments and unknown keys, backs the old file up to `.env.bak`, and refuses values with
newlines. A changed `.env` needs a backend restart (the VS Code extension does it right after saving).
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import sys
import threading
from dataclasses import asdict, fields
from pathlib import Path

HUB_DIR = Path(__file__).resolve().parents[2]

# (key, label, type, section, help). Types: text, secret, bool, int, select:<a|b>, list (; separated)
ENV_FIELDS: list[tuple[str, str, str, str, str]] = [
    ("GOOGLE_API_KEY", "Khoá Gemini (API key)", "secret", "model", "Lấy ở aistudio.google.com/apikey"),
    ("HUB_MODELS", "Pool model (thứ tự thử)", "text", "model",
     "Cách nhau bằng dấu phẩy; model đầu được thử trước. Model khác: groq:<model>, openrouter:<model>, ollama:<model>"),
    ("GROQ_API_KEY", "Khoá Groq (API key)", "secret", "model", "Tuỳ chọn, cho model groq:… (gói free ở console.groq.com)"),
    ("OPENROUTER_API_KEY", "Khoá OpenRouter (API key)", "secret", "model", "Tuỳ chọn, cho model openrouter:… (model :free)"),
    ("OLLAMA_BASE_URL", "Địa chỉ Ollama", "text", "model", "Trống = http://localhost:11434/v1 (model chạy trên máy)"),
    ("HUB_VISION_MODELS", "Model khác Gemini đọc được ảnh", "text", "model", "Cách nhau bằng dấu phẩy"),
    ("HUB_EMBED_MODEL", "Embedding tìm code theo nghĩa", "text", "model",
     "Tuỳ chọn, vd ollama:nomic-embed-text (chạy trên máy); trống = chỉ BM25"),
    ("HUB_VOICE", "Tin nhắn thoại", "text", "model", "auto · local (faster-whisper trên máy) · gemini · off"),
    ("HUB_MODEL_CHAT", "Model cho Chat", "model", "model", "Trống = dùng pool"),
    ("HUB_MODEL_QA", "Model cho QA", "model", "model", "Trống = dùng pool"),
    ("HUB_MODEL_SUPERVISOR", "Model định tuyến", "model", "model", "Trống = dùng pool"),
    ("HUB_MODEL_CODE", "Model Code Agent", "model", "model", "Trống = dùng pool"),
    ("HUB_MODEL_CODE_STRONG", "Model Code Agent (mạnh)", "model", "model", "Dùng khi sửa lỗi lần 2, refactor, dự án mới"),
    ("HUB_MODEL_RESEARCH", "Model Research", "model", "model", "Trống = dùng pool"),
    ("HUB_LIMITS", "Giới hạn free tier", "text", "model", "model:15rpm,250000tpm,1000rpd;model2:..."),
    ("HUB_THINKING", "Cho model suy nghĩ trước khi trả lời (thinking)", "bool", "model",
     "Tốn thêm token, KHÔNG tốn thêm request. Mặc định bật"),
    ("HUB_THINKING_CODE", "Thinking cho Code Agent (token)", "int", "model", "Mặc định 4096; -1 = model tự quyết; 0 = tắt"),
    ("HUB_THINKING_CODE_STRONG", "Thinking cho Code Agent mạnh (token)", "int", "model", "Mặc định 8192"),
    ("HUB_THINKING_CHAT", "Thinking cho Chat (token)", "int", "model", "Mặc định 1024"),
    ("HUB_THINKING_QA", "Thinking cho QA (token)", "int", "model", "Mặc định 1024"),
    ("HUB_MAX_OUTPUT_CODE", "Độ dài trả lời tối đa của Code Agent (token)", "int", "model",
     "Mặc định 32768; 0 = mặc định của model (65536). Bị cắt thì không áp dụng, agent hỏi lại ngắn gọn"),
    ("HUB_STREAM", "Hiện câu trả lời ngay khi đang viết", "bool", "model", ""),
    ("HUB_LLM_CACHE", "Dùng lại câu trả lời giống hệt (cache)", "bool", "model", ""),
    ("HUB_KEYWORD_ROUTER", "Định tuyến bằng từ khoá (tiết kiệm request)", "bool", "model", ""),
    ("HUB_LLM_ROUTER", "Tốn 1 request LLM để điều phối câu mơ hồ (tắt: Chat trả lời hoặc tự chuyển việc)", "bool",
     "model", ""),
    ("HUB_WORKSPACE_ROOTS", "Workspace (CLI/Telegram)", "list", "workspace",
     "Không bắt buộc: khai sẵn thư mục (cách nhau bằng ;). Thư mục mới được hỏi một lần khi bạn nhắc tới, "
     "folder mở trong VS Code được tự nhớ"),
    ("HUB_PROJECT_SCAN_DEPTH", "Độ sâu tìm dự án", "int", "workspace", "Mặc định 4"),
    ("HUB_CHECKPOINT", "Lưu câu hỏi đang chờ", "select:sqlite|memory", "workspace", "sqlite = còn sau khi khởi động lại"),
    ("HUB_REDACT", "Che dữ liệu nhạy cảm trước khi gửi", "bool", "privacy", "Không nên tắt"),
    ("HUB_REDACT_EMAIL", "Che email", "bool", "privacy", ""),
    ("HUB_REDACT_PHONE", "Che số điện thoại", "bool", "privacy", ""),
    ("HUB_REDACT_ENTROPY", "Che chuỗi ngẫu nhiên dài (có thể là secret)", "bool", "privacy", ""),
    ("HUB_REDACT_TERMS", "Từ riêng cần che", "text", "privacy", "Tên công ty/khách hàng…, cách nhau bằng ; hoặc ,"),
    ("HUB_PRIVATE_GLOBS", "File không bao giờ đọc/gửi", "text", "privacy", "Glob, cách nhau bằng ;"),
    ("HUB_EGRESS_LOG", "Ghi nhật ký dữ liệu gửi đi", "bool", "privacy", ""),
    ("HUB_EGRESS_LOG_FULL", "Lưu cả nội dung prompt (đã che) vào nhật ký", "bool", "privacy", ""),
    ("HUB_RESEARCH_LLM", "Research dùng Gemini", "bool", "research", "Tắt = chỉ Python, không cần key"),
    ("HUB_RESEARCH_LANGUAGE", "Ngôn ngữ research", "text", "research", "vd vi"),
    ("HUB_RESEARCH_REGION", "Khu vực research", "text", "research", "vd vn-vi"),
    ("HUB_RESEARCH_TOP_ITEMS", "Số tin trong bản tin", "int", "research", ""),
    ("BRAVE_API_KEY", "Khoá Brave Search (API key)", "secret", "research",
     "Tuỳ chọn, gói free ở api-dashboard.search.brave.com; kết quả web ổn định hơn DuckDuckGo"),
    ("TAVILY_API_KEY", "Khoá Tavily (API key)", "secret", "research", "Tuỳ chọn, gói free ở app.tavily.com"),
    ("HUB_RESEARCH_WIKI", "Tra Wikipedia cho câu hỏi", "bool", "research", ""),
    ("HUB_RESEARCH_HN", "Tra Hacker News cho câu hỏi kỹ thuật (tiếng Anh)", "bool", "research", ""),
    ("HUB_RESEARCH_GITHUB", "Tìm và đọc repo trên GitHub", "bool", "research", ""),
    ("HUB_RESEARCH_PACKAGES", "Lấy địa chỉ tài liệu thư viện từ PyPI, npm", "bool", "research", ""),
    ("HUB_RESEARCH_DEBUG", "Hiện chi tiết truy vấn/đọc trong báo cáo", "bool", "research", ""),
    ("HUB_IMAGES", "Cho phép gửi ảnh", "bool", "media", ""),
    ("HUB_IMAGE_MAX_MB", "Dung lượng ảnh tối đa (MB)", "int", "media", ""),
    ("HUB_DOC_MAX_MB", "Dung lượng tài liệu tối đa (MB)", "int", "media", ""),
    ("HUB_VIDEO", "Cho phép xem video (gửi video hoặc link YouTube lên Gemini)", "bool", "media", ""),
    ("HUB_VIDEO_MAX_MINUTES", "Xem tối đa mấy phút mỗi lần", "int", "media", "Mặc định 60. Video dài hơn thì xem từng đoạn"),
    ("HUB_TELEGRAM_BOT_TOKEN", "Khoá của bot Telegram (token)", "secret", "telegram", "Từ @BotFather"),
    ("HUB_TELEGRAM_ALLOWED_USER_ID", "Telegram user id được dùng bot", "text", "telegram", "Chỉ tài khoản này dùng được bot"),
    ("HUB_OPEN", "Cho phép mở trang web / YouTube trên máy này", "bool", "daily", "/open, /youtube"),
    ("HUB_YOUTUBE_WINDOW", "Phát YouTube trong cửa sổ riêng", "bool", "daily", "Tắt (mặc định): phát trong một tab Chrome của bạn. Bật: một cửa sổ tách riêng, không dùng tài khoản của bạn"),
    ("HUB_CHROME_PROFILE", "Hồ sơ Chrome để phát YouTube", "text", "daily", "Tên trong menu hồ sơ của Chrome, vd hồ sơ có adblock. Trống: hồ sơ dùng gần nhất"),
    ("HUB_YOUTUBE_KIDS", "Yêu cầu cho bé mở YouTube Kids", "bool", "daily", "Thay vì phát video đầu tiên tìm được"),
    ("HUB_PC", "Cho phép điều khiển máy này", "bool", "daily", "/timer, /screen, /app, /show, /close, /media, /find, /pc"),
    ("HUB_FILE_ROOTS", "Thư mục thêm cho /find và /docs", "list", "daily", "Cách nhau bằng dấu chấm phẩy; mặc định: Desktop, Documents, Downloads…"),
    ("HUB_DOCS_CHARS", "Số ký tự tối đa /docs gửi cho model", "int", "daily", "Mặc định 40000; tăng khi thư mục có nhiều tài liệu"),
    ("HUB_BACKUP_DIR", "Thư mục sao lưu dữ liệu hub", "text", "daily",
     "Trống: AgentHubBackup ở ổ khác. Nên chọn thư mục OneDrive, Google Drive hoặc USB. off: tắt"),
    ("HUB_TTS", "Giọng đọc", "select:edge|off", "daily", "edge: gửi chữ cần đọc tới dịch vụ giọng nói của Microsoft"),
    ("HUB_TTS_VOICE", "Tên giọng đọc", "text", "daily", "Trống = vi-VN-HoaiMyNeural; giọng nam: vi-VN-NamMinhNeural"),
    ("HUB_WEB_STEPS", "Số request tối đa một việc của /web", "int", "daily", "Mặc định 12"),
    ("HUB_SCRIPT_MINUTES", "Số phút tối đa một script chạy theo lịch", "int", "daily", "Mặc định 30"),
    ("HUB_PC_STEPS", "Số request tối đa một việc của /pc", "int", "daily", "Mặc định 15"),
]
ENV_SECTIONS = {"model": "Model & API", "workspace": "Workspace", "privacy": "Quyền riêng tư", "research": "Research",
                "media": "Ảnh & tài liệu", "telegram": "Telegram", "daily": "Việc hằng ngày"}
_ENV_KEYS = {f[0]: f for f in ENV_FIELDS}
# The switches that are off until the user turns them on (the code that reads each one says the same)
OFF_BY_DEFAULT = {"HUB_LLM_ROUTER", "HUB_EGRESS_LOG_FULL", "HUB_RESEARCH_DEBUG", "HUB_YOUTUBE_WINDOW", "HUB_YOUTUBE_KIDS"}
_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=")


# --------------------------------------------------------------------------- .env
def env_path() -> Path:
    """The .env this process loaded (VS Code starts the backend in the hub folder)."""
    for candidate in (Path.cwd() / ".env", HUB_DIR / ".env"):
        if candidate.is_file():
            return candidate
    return Path.cwd() / ".env"


def _read_env_file(path: Path) -> dict[str, str]:
    from dotenv import dotenv_values
    try:
        return {k: v or "" for k, v in dotenv_values(path, encoding="utf-8-sig").items()} if path.is_file() else {}
    except OSError:
        return {}


def _mask(value: str) -> str:
    return f"••••{value[-4:]}" if len(value) >= 8 else "••••"


def env_fields() -> list[dict]:
    values = _read_env_file(env_path())
    out = []
    for key, label, kind, section, help_text in ENV_FIELDS:
        raw = values.get(key, "")
        item = {"key": key, "label": label, "type": kind, "section": section, "help": help_text,
                "in_file": key in values}
        if kind == "secret":
            effective = raw or os.getenv(key, "")
            item.update(value="", set=bool(effective), hint=_mask(effective) if effective else "")
        else:
            item["value"] = raw
            if kind == "bool":
                item["default"] = key not in OFF_BY_DEFAULT
            effective = os.getenv(key)
            if effective is not None and effective != raw:
                item["effective"] = effective         # e.g. HUB_WORKSPACE_ROOTS set by VS Code
        out.append(item)
    return out


def _validate_env(key: str, value: str) -> str:
    kind = _ENV_KEYS[key][2]
    value = str(value if value is not None else "").strip()
    if "\n" in value or "\r" in value:
        raise ValueError(f"{key}: không được xuống dòng")
    if not value:
        return ""
    if kind == "bool":
        lowered = value.casefold()
        if lowered in {"true", "1", "yes", "on"}:
            return "true"
        if lowered in {"false", "0", "no", "off"}:
            return "false"
        raise ValueError(f"{key}: phải là true/false")
    if kind == "int":
        if key.startswith("HUB_THINKING_"):
            if not re.fullmatch(r"-1|\d{1,5}", value) or int(value) > 32768:
                raise ValueError(f"{key}: -1 (tự quyết), 0 (tắt) hoặc số token tới 32768")
            return value
        if not re.fullmatch(r"\d{1,7}", value):
            raise ValueError(f"{key}: phải là số nguyên dương")
        return value
    if kind.startswith("select:"):
        options = kind.split(":", 1)[1].split("|")
        if value not in options:
            raise ValueError(f"{key}: phải là một trong {', '.join(options)}")
    if kind in {"model", "text"} and key.startswith("HUB_MODEL_") and not re.fullmatch(r"[\w.\-]+", value):
        raise ValueError(f"{key}: tên model không hợp lệ")
    if kind == "list":
        parts = [p.strip().strip('"') for p in value.split(";") if p.strip()]
        missing = [p for p in parts if not Path(p).expanduser().is_dir()]
        if missing:
            raise ValueError(f"{key}: không tìm thấy thư mục {', '.join(missing)}")
        return ";".join(parts)
    return value


def _quote(value: str) -> str:
    if value == "" or re.fullmatch(r"[\w.,:;/\\@%+=\-]+", value):
        return value
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


_env_lock = threading.Lock()


def save_env(changes: dict[str, str | None]) -> dict:
    """Update only the given keys. None/"" removes a key (default applies); for a secret "" means unchanged, None removes it."""
    from .memory.store import data_dir
    from .schedules import _FileLock
    with _env_lock, _FileLock(data_dir() / "env.lock"):              # VS Code and the window may save at the same time
        return _save_env(changes)


def _save_env(changes: dict[str, str | None]) -> dict:
    clean: dict[str, str] = {}
    for key, value in changes.items():
        if key not in _ENV_KEYS:
            raise ValueError(f"{key}: không chỉnh được từ trang cài đặt")
        if _ENV_KEYS[key][2] == "secret" and value is not None and not str(value).strip():
            continue
        clean[key] = _validate_env(key, value)
    if not clean:
        return {"changed": [], "path": str(env_path())}
    path = env_path()
    lines = path.read_text(encoding="utf-8-sig").splitlines() if path.is_file() else []
    if path.is_file():
        shutil.copy2(path, path.with_name(".env.bak"))
    done: set[str] = set()
    out: list[str] = []
    for line in lines:
        match = _LINE.match(line)
        key = match.group(1) if match else None
        if key in clean:
            if key in done:
                continue                            # duplicate definition: keep only the updated one
            done.add(key)
            if clean[key]:
                out.append(f"{key}={_quote(clean[key])}")
            continue
        out.append(line)
    for key, value in clean.items():
        if key not in done and value:
            out.append(f"{key}={_quote(value)}")
    tmp = path.with_name(".env.tmp")
    tmp.write_text("\n".join(out).rstrip("\n") + "\n", encoding="utf-8")
    os.replace(tmp, path)
    for key, value in clean.items():                # this process too (the UI restarts the backend anyway)
        if value:
            os.environ[key] = value
        else:
            os.environ.pop(key, None)
    return {"changed": sorted(clean), "path": str(path), "restart": True}


# --------------------------------------------------------------------------- code agent
def code_settings() -> dict:
    from .agents.code.settings import BOOL_FIELDS, INT_BOUNDS, MODEL_STRATEGIES, load_settings_checked, settings_path
    settings, warnings = load_settings_checked()
    items = []
    for f in fields(settings):
        item = {"key": f.name, "value": getattr(settings, f.name)}
        if f.name in INT_BOUNDS:
            item.update(type="int", min=INT_BOUNDS[f.name][0], max=INT_BOUNDS[f.name][1])
        elif f.name in BOOL_FIELDS:
            item["type"] = "bool"
        elif f.name == "model_strategy":
            item.update(type="select", options=list(MODEL_STRATEGIES))
        elif f.name == "approval_mode":
            item.update(type="readonly", help="`auto` chỉ bật được bằng cách sửa tay file JSON")
        else:
            item["type"] = "text"
        items.append(item)
    return {"fields": items, "path": str(settings_path()), "warnings": warnings}


def save_code_settings(values: dict) -> dict:
    from .agents.code.settings import _coerce, load_settings, save_settings
    current = asdict(load_settings())
    for key, value in values.items():
        if key not in current:
            raise ValueError(f"{key}: không có khoá này")
        if key == "approval_mode":
            continue                                    # never from the UI (same rule as /code config)
        current[key] = _coerce(key, value)
    from .agents.code.settings import CodeSettings
    path = save_settings(CodeSettings(**current))
    return {"path": str(path), "changed": sorted(values)}


# --------------------------------------------------------------------------- overview
def _version() -> str:
    try:
        text = (HUB_DIR / "pyproject.toml").read_text(encoding="utf-8")
        match = re.search(r'^version\s*=\s*"([^"]+)"', text, re.MULTILINE)
        return match.group(1) if match else "?"
    except OSError:
        return "?"


def _has(module: str) -> bool:
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return False


def overview() -> dict:
    from .agents.qa.project import registered_roots, workspace_roots
    from .config import MODEL_POOL
    from .memory.store import data_dir
    from .registry import AGENTS
    agents = []
    for agent in AGENTS:
        preferred = os.getenv(f"HUB_MODEL_{agent.name.upper()}", "").strip()
        agents.append({"name": agent.name, "description": agent.description.split(":", 1)[0],
                       "model": preferred or (MODEL_POOL[0] if MODEL_POOL else "?"), "pinned": bool(preferred)})
    extras = {"telegram": "telegram", "mcp (server hub-mcp)": "mcp",
              "research": "ddgs", "pdf": "pypdf", "docx": "docx", "tokens": "tiktoken"}
    return {
        "version": _version(), "python": sys.executable, "python_version": sys.version.split()[0],
        "hub_dir": str(HUB_DIR), "env_file": str(env_path()), "env_exists": env_path().is_file(),
        "data_dir": str(data_dir()), "workspaces": [str(p) for p in workspace_roots()],
        "created_projects": registered_roots(), "models": MODEL_POOL, "agents": agents,
        "api_key": bool(os.getenv("GOOGLE_API_KEY")), "telegram": bool(os.getenv("HUB_TELEGRAM_BOT_TOKEN")),
        "packages": {label: _has(module) for label, module in extras.items()},
        "user_memory": str(data_dir() / "user_memory.md"),
    }


def remove_created_project(path: str) -> dict:
    """Forget a project the Code Agent created (the folder itself is not touched)."""
    from .agents.qa.project import _registry_path, registered_roots
    roots = [r for r in registered_roots() if r.casefold() != str(path).casefold()]
    _registry_path().write_text(json.dumps({"roots": roots}, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"created_projects": roots}


# --------------------------------------------------------------------------- mcp
HIDDEN = "•"
_WORD = r"[\w-]*(?:key|token|secret|passw(?:or)?d|pwd|authorization|credential)[\w-]*"
_NAMED_KEY = re.compile(rf"(?i)(\b{_WORD}\s*[=:]\s*(?:(?:bearer|basic|token)\s+)?)([^\s&\"']+)")
_KEY_FLAG = re.compile(rf"(?i)-{{1,2}}{_WORD}")
_IN_ADDRESS = re.compile(r"(?i)(?<=://)([^\s:/@]+:)([^\s@/]+)(?=@)")
_LONG_PART = re.compile(r"(?<=/)(?=[^/?#]*\d)(?=[^/?#]*[A-Za-z])[\w~.-]{24,}(?=[/?#]|$)")          # …/s/<a key as part of the path>/mcp


def _hide(text: str) -> str:
    """An argument or an address without the keys in it."""
    from .privacy import _KEY_PATTERNS
    text = _IN_ADDRESS.sub(lambda m: m[1] + _mask(m[2]), text)
    text = _NAMED_KEY.sub(lambda m: m[1] + (m[2] if HIDDEN in m[2] else _mask(m[2])), text)
    if re.match(r"https?://", text):
        text = _LONG_PART.sub(lambda m: _mask(m[0]), text)
    for pattern in _KEY_PATTERNS:
        text = pattern.sub(lambda m: _mask(m[0]), text)
    return text


def _hide_args(args: list[str]) -> list[str]:
    return [_mask(a) if n and _KEY_FLAG.fullmatch(args[n - 1]) else _hide(a) for n, a in enumerate(args)]


def shown_mcp(state: dict) -> dict:
    """``mcp_state`` for a page: no key in it."""
    servers = {}
    for name, entry in state["servers"].items():
        entry = servers[name] = dict(entry)
        for part in ("env", "headers"):
            if part in entry:
                entry[part] = {k: _mask(v) if v else "" for k, v in entry[part].items()}
        if entry.get("args"):
            entry["args"] = _hide_args(entry["args"])
        if entry.get("url"):
            entry["url"] = _hide(entry["url"])
    return {**state, "servers": servers}


def unmask(entry: dict, old: dict) -> dict:
    """The entry a page sends back, with the keys it was not shown. A key is only put back where it was: not at a new address."""
    from .tools.mcp_http import origin
    entry = dict(entry)

    def real(value: str, kept: dict, what: str) -> str:
        if HIDDEN not in str(value):
            return value
        if value not in kept:
            raise ValueError(f"{what}: hãy nhập lại giá trị.")
        return kept[value]
    if entry.get("url"):
        entry["url"] = real(entry["url"], {_hide(old["url"]): old["url"]} if old.get("url") else {}, "Địa chỉ")
    if isinstance(entry.get("args"), list):
        was = old.get("args") or []
        kept = dict(zip(_hide_args(was), was))
        entry["args"] = [real(a, kept, "Lệnh chạy") for a in entry["args"]]
    moved = bool(entry.get("url")) and origin(entry["url"]) != origin(old.get("url"))
    for part in ("env", "headers"):
        if isinstance(entry.get(part), dict):
            before = {} if moved else old.get(part) or {}
            entry[part] = {k: real(v, {_mask(before[k]): before[k]} if before.get(k) else {}, k) for k, v in entry[part].items()}
    return entry


def mcp_state() -> dict:
    from .tools.mcp import file_warning, load_mcp_servers, mcp_config_path
    python = sys.executable.replace("\\", "/")
    hub = str(HUB_DIR).replace("\\", "/")
    from .tools.mcp_client import _read_cache, config_hash
    cache = _read_cache()
    servers = load_mcp_servers()
    for name, entry in servers.items():
        cached = cache.get(name) or {}
        fresh = cached.get("hash") == config_hash(entry)
        entry["tools"] = [t["name"] for t in cached.get("tools") or []] if fresh else None   # None: not listed yet
    return {
        "servers": servers, "warning": file_warning(), "path": str(mcp_config_path()), "server_ready": _has("mcp"),
        "install": f'"{python}" -m pip install -e "{hub}[mcp]"',
        "as_server": {
            "claude_code": f'claude mcp add agent-hub -- "{python}" -m hub.mcp_server',
            "json": {"mcpServers": {"agent-hub": {"command": python, "args": ["-m", "hub.mcp_server"], "cwd": hub}}},
        },
        "imports": [name for name, path in _import_sources().items() if path.is_file()],
    }


def save_mcp_server(name: str, entry: dict, old_name: str = "") -> dict:
    from .tools.mcp import _clean, editing
    with editing() as servers:
        before = servers.get(old_name or name) or {}
        if "allowed_tools" not in entry:                                    # the form does not edit this list
            entry = {**entry, "allowed_tools": before.get("allowed_tools") or []}
        if before and any(_clean(name, entry).get(k) != before.get(k) for k in ("url", "command", "args")):
            entry = {**entry, "allowed_tools": []}                          # "always" was said about another server
        if "plugin" in before:                                              # nor where it came from, nor how it signs in
            entry = {**entry, "plugin": before["plugin"]}
        if "auth" in before and entry.get("url") == before.get("url"):
            entry = {**entry, "auth": before["auth"]}
        if old_name and old_name != name:
            servers.pop(old_name, None)
        servers[name] = entry
    return mcp_state()


def delete_mcp_server(name: str) -> dict:
    from .tools.mcp import editing
    with editing() as servers:
        gone = (servers.pop(name, None) or {}).get("url")
        still = {v.get("url") for v in servers.values()}
    if gone and gone not in still:
        from .tools import mcp_oauth
        mcp_oauth.forget(gone)
    return mcp_state()


def test_mcp_server(name: str = "", entry: dict | None = None) -> dict:
    from .tools.mcp import _clean, load_mcp_servers
    from .tools.mcp_client import remember_tools
    from .tools.mcp_probe import probe
    saved = entry is None
    if saved:
        entry = load_mcp_servers().get(name)
        if entry is None:
            return {"ok": False, "error": f"Không có server {name}", "tools": []}
    else:
        entry = _clean(name or "test", entry)
    result = probe(entry)
    if saved and result["ok"]:                   # agents see this tool list (no server start to build a prompt)
        remember_tools(name, entry, result.get("full_tools") or [])
    result.pop("full_tools", None)
    return result


def _import_sources() -> dict[str, Path]:
    appdata = Path(os.getenv("APPDATA", Path.home() / "AppData" / "Roaming"))
    return {"Claude Desktop": appdata / "Claude" / "claude_desktop_config.json",
            "Cursor": Path.home() / ".cursor" / "mcp.json"}


def import_mcp(source: str) -> dict:
    """Copy servers from another app's MCP config (only names the hub does not have yet); ``skipped``: those it cannot use."""
    from .tools.mcp import _clean, editing, load_mcp_servers
    path = _import_sources().get(source)
    if path is None or not path.is_file():
        raise ValueError(f"Không tìm thấy cấu hình MCP của {source}")
    try:
        found = json.loads(path.read_text(encoding="utf-8-sig")).get("mcpServers") or {}
        listed = list(found.items())
    except (OSError, ValueError, AttributeError) as exc:
        raise ValueError(f"Không đọc được cấu hình MCP của {source}.") from exc
    added, skipped, taken = [], [], load_mcp_servers()
    with editing() as servers:
        for label, raw in listed:
            name = re.sub(r"[^\w.-]+", "-", str(label)).strip("-._")[:64]
            if name in servers or name in taken or name == "agent-hub":
                continue
            try:
                servers[name] = _clean(name, {**raw, "enabled": False} if isinstance(raw, dict) else raw)      # the user turns them on
                added.append(name)
            except ValueError:
                skipped.append(str(label))
    return {**mcp_state(), "added": added, "skipped": skipped}


# --------------------------------------------------------------------------- reports
def report(name: str) -> str:
    if name == "usage":
        from .usage import usage_report
        return usage_report()
    if name == "privacy":
        from .usage import privacy_report
        return privacy_report()
    if name == "doctor":
        from .doctor import run_doctor
        return run_doctor()
    raise ValueError(f"Không có báo cáo {name}")


def telegram_state() -> dict:
    """Background bot + start-at-login, for Cài đặt > Telegram."""
    from dataclasses import asdict as as_dict

    from .interfaces.telegram import service
    try:
        return {**as_dict(service.status()), "error": ""}
    except Exception as exc:                 # the settings page must open even if this check fails
        return {"running": False, "background": False, "autostart": False, "supported": False,
                "error": f"{type(exc).__name__}: {exc}"}


def telegram_action(action: str, params: dict) -> dict:
    from .interfaces.telegram import service
    if action == "autostart":
        on = bool(params.get("on"))
        message = service.set_autostart(on)
        if on and service.autostart_enabled() and not service.status().running:
            message += "\n" + service.start()
    elif action == "start":
        message = service.start()
    elif action == "stop":
        message = service.stop()
    elif action == "restart":
        message = service.restart()
    elif action == "state":
        return {"telegram": telegram_state()}
    elif action == "log":
        return {"text": service._tail(service.log_path(), int(params.get("lines") or 60)),
                "telegram": telegram_state()}
    else:
        raise ValueError(f"Không có thao tác {action}")
    return {"message": message, "telegram": telegram_state()}


def get_all() -> dict:
    return {"overview": overview(), "env": env_fields(), "env_sections": ENV_SECTIONS, "code": code_settings(),
            "mcp": shown_mcp(mcp_state()), "telegram": telegram_state()}


def _from_page(params: dict, name: str) -> dict:
    from .tools.mcp import load_mcp_servers
    return unmask(params.get("entry") or {}, load_mcp_servers().get(name) or {})


def handle(method: str, params: dict) -> dict:
    """Dispatch of the `settings.*` protocol methods."""
    if method == "settings.get":
        return get_all()
    if method == "settings.saveEnv":
        return save_env(params.get("values") or {})
    if method == "settings.saveCode":
        save_code_settings(params.get("values") or {})
        return {"code": code_settings()}
    if method == "settings.report":
        return {"text": report(str(params.get("name") or ""))}
    if method == "settings.mcpSave":
        name, old_name = str(params.get("name") or ""), str(params.get("old_name") or "")
        return {"mcp": shown_mcp(save_mcp_server(name, _from_page(params, old_name or name), old_name))}
    if method == "settings.mcpDelete":
        return {"mcp": shown_mcp(delete_mcp_server(str(params.get("name") or "")))}
    if method == "settings.mcpTest":
        name = str(params.get("name") or "")
        test = test_mcp_server(name, _from_page(params, str(params.get("old_name") or name)) if params.get("entry") is not None else None)
        return {"test": test, "mcp": shown_mcp(mcp_state())}
    if method == "settings.mcpImport":
        return {"mcp": shown_mcp(import_mcp(str(params.get("source") or "")))}
    if method == "settings.telegram":
        return telegram_action(str(params.get("action") or ""), params)
    if method == "settings.forgetProject":
        return {"overview": {**overview(), **remove_created_project(str(params.get("path") or ""))}}
    raise ValueError(f"Không có lệnh {method}")
