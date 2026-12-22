"""/doctor: check the installation and configuration locally (0 LLM requests by default).

Every line is ✅ (ok), ⚠️ (works, but something is missing or risky), ❌ (broken or unsafe) or
➖ (not configured, optional). Secret values are never printed: only whether they are set.
``/doctor ping`` additionally sends one tiny request through the gateway to prove the key works.
"""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import tempfile
from pathlib import Path

OK, WARN, FAIL, SKIP = "✅", "⚠️", "❌", "➖"


def _has_module(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def _flag(name: str, default: bool = True) -> bool:
    raw = os.getenv(name)
    return default if raw is None else raw.strip().lower() not in {"0", "false", "no", "off"}


def _git(repo: Path, *args: str) -> int | None:
    try:
        # Only the exit code is needed: no pipes, so a hung git can always be killed by the timeout
        # (with captured output a leftover child process keeps the pipe open and run() never returns).
        return subprocess.run(["git", "-C", str(repo), *args], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=10).returncode
    except (OSError, subprocess.TimeoutExpired):
        return None


def _env_files() -> list[Path]:
    """The .env next to the working directory and the one of the hub checkout (deduplicated)."""
    seen, found = set(), []
    for base in (Path.cwd(), Path(__file__).resolve().parents[2]):
        env = (base / ".env").resolve()
        if env.is_file() and str(env).casefold() not in seen:
            seen.add(str(env).casefold())
            found.append(env)
    return found


def check_env_files() -> list[tuple[str, str]]:
    rows = []
    for env in _env_files():
        repo = env.parent
        if _git(repo, "rev-parse", "--is-inside-work-tree") != 0:
            rows.append((OK, f".env ({env}): không nằm trong git repo"))
            continue
        if _git(repo, "ls-files", "--error-unmatch", ".env") == 0:
            rows.append((FAIL, f".env ({env}) ĐANG bị git theo dõi: chạy `git rm --cached .env`, thêm .env vào "
                               ".gitignore và đổi các key đã lộ"))
        elif _git(repo, "check-ignore", "-q", ".env") == 0:
            rows.append((OK, f".env ({env}): git bỏ qua (.gitignore)"))
        else:
            rows.append((WARN, f".env ({env}): chưa có trong .gitignore — dễ bị commit nhầm"))
    return rows


def check_model() -> list[tuple[str, str]]:
    from .config import MODEL_POOL, fallback_models
    from .usage import parse_limits

    from .providers import missing_key, ollama_reachable, provider_of

    rows = []
    gemini = [m for m in MODEL_POOL if not provider_of(m)]
    others = list(dict.fromkeys([*(m for m in MODEL_POOL if provider_of(m)), *fallback_models(), *fallback_models("code")]))
    key_name = next((n for n in ("GOOGLE_API_KEY", "GEMINI_API_KEY") if os.getenv(n, "").strip()), "")
    if key_name:
        rows.append((OK, f"API key Gemini: đã đặt ({key_name})"))
    elif gemini:
        usable_others = [m for m in others if not missing_key(m)]
        rows.append((WARN if usable_others else FAIL,
                     "API key Gemini: thiếu GOOGLE_API_KEY — " + (
                         f"chỉ dùng được {', '.join(usable_others)}" if usable_others else
                         "QA/Code/Supervisor không chạy được (research vẫn chạy với HUB_RESEARCH_LLM=false)")))
    rows.append((OK, "MODEL_POOL: " + ", ".join(MODEL_POOL)) if MODEL_POOL
                else (FAIL, "MODEL_POOL rỗng: đặt HUB_MODELS trong .env"))
    for model in others:
        if need := missing_key(model):
            rows.append((WARN, f"{model}: thiếu {need} trong .env, model này bị bỏ qua"))
        elif provider_of(model) == "ollama":
            rows.append((OK, f"{model}: Ollama đang chạy (máy này, không gửi dữ liệu ra ngoài)") if ollama_reachable()
                        else (WARN, f"{model}: không kết nối được Ollama ({os.getenv('OLLAMA_BASE_URL') or 'localhost:11434'}); "
                                    "mở Ollama hoặc bỏ model này khỏi pool"))
        else:
            rows.append((OK, f"{model}: đã có key ({provider_of(model)}; prompt đã che dữ liệu nhạy cảm được gửi tới đây)"))
    try:
        limits = parse_limits()
    except Exception as exc:
        return rows + [(FAIL, f"HUB_LIMITS không đọc được: {exc}")]
    if not limits:
        rows.append((WARN, "HUB_LIMITS chưa đặt: hub không chặn trước theo RPM/RPD, chỉ xử lý khi Gemini trả 429"))
    else:
        missing = [m for m in MODEL_POOL if m not in limits]
        rows.append((WARN, "HUB_LIMITS thiếu model: " + ", ".join(missing)) if missing
                    else (OK, f"HUB_LIMITS: {len(limits)} model có giới hạn"))
    return rows


def check_packages() -> list[tuple[str, str]]:
    rows = []
    core = [m for m in ("langgraph", "langchain_core", "langchain_google_genai", "pydantic", "dotenv") if not _has_module(m)]
    rows.append((FAIL, "Thiếu thư viện lõi: " + ", ".join(core) + " (pip install -e .)") if core
                else (OK, "Thư viện lõi: đủ"))
    groups = [
        ("research", ("ddgs", "requests", "trafilatura", "bs4"), "Research Agent / tóm tắt link", True),
        ("docs", ("pypdf", "docx"), "đọc PDF/DOCX", True),
        ("research-browser", ("playwright",), "render trang JS", _flag("HUB_RESEARCH_BROWSER_FALLBACK", True)),
        ("telegram", ("telegram",), "Telegram bot", bool(os.getenv("HUB_TELEGRAM_BOT_TOKEN", "").strip())),
    ]
    for extra, modules, purpose, wanted in groups:
        missing = [m for m in modules if not _has_module(m)]
        if not missing:
            rows.append((OK, f"[{extra}] {purpose}: đã cài"))
        elif wanted:
            rows.append((WARN, f"[{extra}] {purpose}: thiếu {', '.join(missing)} → pip install -e \".[{extra}]\""))
        else:
            rows.append((SKIP, f"[{extra}] {purpose}: chưa cài (không bắt buộc)"))
    return rows


def check_storage() -> list[tuple[str, str]]:
    from .checkpoint import checkpoint_mode, checkpoint_path, sqlite_available
    from .memory import MemoryStore
    from .memory.store import data_dir

    rows = []
    try:
        directory = data_dir()
        with tempfile.NamedTemporaryFile(dir=directory, prefix=".doctor-", delete=True):
            pass
        rows.append((OK, f"HUB_DATA_DIR ghi được: {directory}"))
    except OSError as exc:
        return [(FAIL, f"HUB_DATA_DIR không ghi được: {exc}")]
    try:
        rows.append((OK, "Tìm lại hội thoại: SQLite FTS5") if MemoryStore().fts
                    else (WARN, "SQLite không có FTS5: /recall dùng LIKE (chậm hơn, vẫn chạy)"))
    except Exception as exc:
        rows.append((FAIL, f"Không mở được lịch sử hội thoại: {type(exc).__name__}: {exc}"))
    if checkpoint_mode() == "memory":
        rows.append((WARN, "Checkpoint: bộ nhớ tạm (HUB_CHECKPOINT=memory) — yêu cầu đang chờ mất khi tắt"))
    elif sqlite_available():
        rows.append((OK, f"Checkpoint: SQLite ({checkpoint_path()})"))
    else:
        rows.append((WARN, "Checkpoint: thiếu langgraph-checkpoint-sqlite → đang dùng bộ nhớ tạm"))
    return rows


def check_workspace() -> list[tuple[str, str]]:
    from .agents.qa.project import workspace_roots

    raw = os.getenv("HUB_WORKSPACE_ROOTS", "").strip()
    roots = workspace_roots()
    if not raw:
        return [(WARN, f"HUB_WORKSPACE_ROOTS chưa đặt: chỉ dùng thư mục hiện tại ({Path.cwd()})")]
    missing = [part.strip() for part in raw.split(";") if part.strip() and not Path(part.strip()).expanduser().is_dir()]
    rows = [(OK, f"Workspace: {len(roots)} thư mục")]
    if missing:
        rows.append((FAIL, "Workspace không tồn tại: " + "; ".join(missing)))
    return rows


def check_privacy() -> list[tuple[str, str]]:
    from .privacy import redaction_enabled

    rows = [(OK, "Che dữ liệu trước khi gửi Gemini: bật") if redaction_enabled()
            else (FAIL, "HUB_REDACT=false: key/mật khẩu/email trong prompt sẽ được gửi nguyên văn lên Gemini")]
    rows.append((OK, "Nhật ký gửi đi (egress log): bật") if _flag("HUB_EGRESS_LOG", True)
                else (WARN, "HUB_EGRESS_LOG=false: không xem lại được /privacy"))
    if _flag("HUB_EGRESS_LOG_FULL", False):
        rows.append((WARN, "HUB_EGRESS_LOG_FULL=true: egress.jsonl lưu cả prompt (đã che) — tắt khi không cần kiểm tra"))
    return rows


def check_telegram() -> list[tuple[str, str]]:
    if not os.getenv("HUB_TELEGRAM_BOT_TOKEN", "").strip():
        return [(SKIP, "Telegram: chưa cấu hình (không bắt buộc)")]
    raw = os.getenv("HUB_TELEGRAM_ALLOWED_USER_ID", "").strip()
    if not raw:
        return [(FAIL, "Telegram: có token nhưng thiếu HUB_TELEGRAM_ALLOWED_USER_ID — bot sẽ không khởi động")]
    if not raw.lstrip("-").isdigit():
        return [(FAIL, "Telegram: HUB_TELEGRAM_ALLOWED_USER_ID phải là số")]
    from . import guard
    return [(OK, "Telegram: token và user được phép đã đặt"),
            (OK, guard.status()) if guard.has_pin() and not guard.locked() else
            (WARN, guard.status() if guard.locked() else
             "Telegram: chưa có mã PIN, ai cầm điện thoại của bạn cũng ra lệnh được cho máy: gõ /pin set trong cửa sổ Agent Hub")]


def check_ping() -> list[tuple[str, str]]:
    from .model_router import get_llm

    try:
        reply = get_llm("doctor").invoke("Trả lời đúng một từ: OK")
        text = str(getattr(reply, "content", reply)).strip()[:40]
        return [(OK, f"Gọi thử Gemini: thành công ({text or 'trả lời rỗng'})")]
    except Exception as exc:
        return [(FAIL, f"Gọi thử Gemini thất bại: {type(exc).__name__}: {str(exc)[:200]}")]


def _chromium_installed() -> bool:
    folders = [os.getenv("PLAYWRIGHT_BROWSERS_PATH", "")]
    folders += [str(Path(os.getenv("LOCALAPPDATA", "")) / "ms-playwright"), str(Path.home() / ".cache" / "ms-playwright"),
                str(Path.home() / "Library" / "Caches" / "ms-playwright")]
    return any(folder and Path(folder).is_dir() and any(Path(folder).glob("chromium*")) for folder in folders)


def check_tools() -> list[tuple[str, str]]:
    """Programs the newer agents call: gh (/review pr, /git pr), Chromium (/browse), speech (voice), embeddings."""
    import shutil
    from . import voice
    from .code_search import embed_model
    rows = []
    rows.append((OK, "GitHub CLI (gh): có") if shutil.which("gh") else
                (SKIP, "GitHub CLI (gh): chưa cài → cần cho /git pr, /review pr (cli.github.com, rồi `gh auth login`)"))
    if not _has_module("playwright"):
        rows.append((SKIP, "/browse, /web: chưa cài Playwright → pip install -e \".[research-browser]\" && playwright install chromium"))
    elif not _chromium_installed():
        rows.append((WARN, "/browse, /web: đã có Playwright nhưng thiếu Chromium → chạy `playwright install chromium`"))
    else:
        rows.append((OK, "/browse, /web: Playwright + Chromium sẵn sàng"))
    from . import speak
    rows.append((OK, "/say, /voice: edge-tts sẵn sàng (chữ cần đọc gửi tới Microsoft)") if speak.available() else
                (SKIP, "/say, /voice: tắt hoặc chưa cài → pip install -e \".[speech]\""))
    engine = voice.mode()
    rows.append({"off": (SKIP, "Tin nhắn thoại: tắt (HUB_VOICE=off)"),
                 "local": (OK, f"Tin nhắn thoại: Whisper trên máy ({os.getenv('HUB_WHISPER_MODEL', 'small')}), 0 request")
                 if _has_module("faster_whisper") else (WARN, "HUB_VOICE=local nhưng chưa cài faster-whisper → pip install -e \".[voice]\""),
                 "gemini": (OK, "Tin nhắn thoại: Gemini (1 request mỗi tin; cài faster-whisper để chạy trên máy)")}[engine])
    from .agents.code.sandbox import describe_status
    level, text = describe_status()
    rows.append(({"ok": OK, "warn": WARN, "skip": SKIP}[level], text))
    model = embed_model()
    if model:
        from .providers import ollama_reachable
        rows.append((OK, f"Tìm code theo nghĩa: BM25 + embedding Ollama `{model}`") if ollama_reachable() else
                    (WARN, f"HUB_EMBED_MODEL={model} nhưng Ollama không chạy → chỉ dùng BM25 (vẫn chạy được)"))
    else:
        rows.append((OK, "Tìm code theo nghĩa: BM25 trên máy (thêm HUB_EMBED_MODEL=ollama:nomic-embed-text để mạnh hơn)"))
    return rows


def check_daily() -> list[tuple[str, str]]:
    """Optional connections of the everyday commands; never shows an address or a key."""
    from . import calendar_feed, mailbox
    rows = [(OK, "/mail: đã đặt (chỉ đọc)") if mailbox.configured() else (SKIP, "/mail: chưa đặt HUB_MAIL_USER, HUB_MAIL_PASSWORD"),
            (OK, "/calendar: đã đặt (chỉ đọc)") if calendar_feed.configured() else (SKIP, "/calendar: chưa đặt HUB_CALENDAR_ICS")]
    from . import backup
    where, made = backup.folder(), backup.copies()
    rows.append((SKIP, "/backup: đang tắt") if where is None else
                (OK, f"/backup: {len(made)} bản trong {where}, mới nhất {backup._when(made[0])}") if made else
                (WARN, f"/backup: chưa có bản sao lưu nào trong {where}"))
    if where is not None and not os.getenv("HUB_BACKUP_DIR", "").strip():
        rows.append((WARN, "/backup: bản sao lưu vẫn nằm trong máy này; đặt HUB_BACKUP_DIR là thư mục OneDrive, Google Drive hoặc USB"))
    from . import chrome, player, playing
    where = "cửa sổ riêng (HUB_YOUTUBE_WINDOW=1)" if player.enabled() else "một tab Chrome của bạn"
    rows.append((OK, f"YouTube: phát trong {where}") if playing.tv().available() else
                (WARN, "YouTube: không thấy Chrome, chỉ mở được tab trong trình duyệt mặc định"))
    if chrome.wanted_profile() and not player.enabled() and not chrome.profile_folder():
        rows.append((WARN, "YouTube: Chrome không có hồ sơ tên như HUB_CHROME_PROFILE, sẽ dùng hồ sơ gần nhất"))
    command = os.getenv("HUB_VIDEO_COMMAND", "").strip()
    if not command:
        return [*rows, (SKIP, "/video: chưa nối công cụ (HUB_VIDEO_COMMAND)")]
    import shutil
    from .video import build_argv
    try:
        program = build_argv(command, "", Path("x"))[0]
    except (ValueError, IndexError):
        return [*rows, (FAIL, "HUB_VIDEO_COMMAND sai cú pháp (dấu nháy không đóng?)")]
    return [*rows, (OK, "/video: đã nối công cụ") if shutil.which(program) else (FAIL, f"/video: không tìm thấy chương trình {program}")]


SECTIONS = (
    ("Model", check_model), ("Thư viện", check_packages), ("Công cụ", check_tools), ("Lưu trữ", check_storage),
    ("Workspace", check_workspace), ("Bảo mật", check_privacy), ("Bí mật trong git", check_env_files),
    ("Telegram", check_telegram), ("Việc hằng ngày", check_daily),
)


def run_doctor(ping: bool = False) -> str:
    lines = [f"🩺 Agent Hub doctor · Python {sys.version.split()[0]}"
             + ("" if sys.version_info >= (3, 11) else " ❌ cần Python 3.11+")]
    rows_all: list[tuple[str, str]] = []
    sections = list(SECTIONS) + ([("Gemini", check_ping)] if ping else [])
    for title, check in sections:
        try:
            rows = check()
        except Exception as exc:          # one broken check must not hide the others
            rows = [(FAIL, f"Không kiểm tra được: {type(exc).__name__}: {exc}")]
        if not rows:
            continue
        lines.append(f"\n{title}")
        lines += [f"{status} {text}" for status, text in rows]
        rows_all += rows
    fails = sum(1 for status, _ in rows_all if status == FAIL)
    warns = sum(1 for status, _ in rows_all if status == WARN)
    verdict = "mọi thứ ổn" if not fails and not warns else f"{fails} lỗi · {warns} cảnh báo"
    lines.append(f"\nKết luận: {verdict}." + ("" if ping else " Gõ `/doctor ping` để gọi thử Gemini (1 request)."))
    return "\n".join(lines)
