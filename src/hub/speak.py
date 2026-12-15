"""Spoken replies (0 requests of the Gemini quota).

    /voice on      every reply of this chat also comes as a voice message
    /voice auto    only replies to voice messages
    /voice off     the default
    /say <text>    read this text · /say alone reads the last answer again

Engine: ``edge-tts`` (Microsoft's online voices, free, no key). The text is sent to Microsoft, so it is off until the
user turns it on, secrets and personal data are redacted first, and code, links and tables are left out of the speech.
HUB_TTS=off disables it, HUB_TTS_VOICE picks the voice (vi-VN-HoaiMyNeural, vi-VN-NamMinhNeural).
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import uuid
from pathlib import Path

from .memory.store import data_dir
from .schedules import fold

DEFAULT_VOICE = "vi-VN-HoaiMyNeural"
MAX_CHARS = 900                      # about a minute; the whole answer is in the text message
KEEP_FILES = 10
NOTE = "Chữ được gửi lên Microsoft (edge-tts) để đọc; key, email, số điện thoại được che trước."
INSTALL = "Chưa cài giọng nói: pip install edge-tts"
HELP = "`/voice on` đọc mọi câu trả lời · `/voice auto` chỉ khi bạn nhắn thoại · `/voice off` · `/say <chữ>` đọc một đoạn"
MODES = {"on": "on", "bat": "on", "auto": "auto", "tu dong": "auto", "off": "off", "tat": "off"}


class SpeakError(RuntimeError):
    pass


def available() -> bool:
    from importlib.util import find_spec
    return os.getenv("HUB_TTS", "").strip().casefold() not in {"off", "0", "false", "no"} and find_spec("edge_tts") is not None


# --------------------------------------------------------------------------- what is read aloud
_EMOJI = re.compile("[\U0001F000-\U0001FAFF⌀-⏿─-➿⬀-⯿️‍]")


def spoken(text: str, limit: int = MAX_CHARS) -> str:
    """The part of a reply worth hearing: no code, links, tables, markdown or cost line; cut at a sentence."""
    from .privacy import PLACEHOLDER, redact_text
    text = str(text or "")
    text = re.sub(r"```.*?(?:```|$)", " (đoạn mã trong tin nhắn). ", text, flags=re.DOTALL)
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"https?://\S+|[A-Za-z]:\\\S+", " ", text)
    lines = []
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("|") or re.fullmatch(r"[-=_*\s|:]*", line) or re.match(r"_?\W*\d+ request", line):
            continue
        line = re.sub(r"^(?:#+|>|[-*+•])\s+|^\d+[.)]\s+", "", line)
        line = " ".join(_EMOJI.sub(" ", re.sub(r"[*_`~#]+", "", line)).split())
        if line:
            lines.append(line if line[-1] in ".!?:,;…" else line + ".")
    said = PLACEHOLDER.sub("thông tin đã ẩn", redact_text(" ".join(lines))[0])
    if len(said) <= limit:
        return said
    cut = max(said.rfind(mark, 0, limit) for mark in (". ", "! ", "? "))
    return (said[:cut + 1] if cut > limit // 3 else said[:limit].rsplit(" ", 1)[0] + ".") + " Phần còn lại xem trong tin nhắn."


# --------------------------------------------------------------------------- making the file
def folder() -> Path:
    return data_dir() / "speech"


def _edge(text: str, target: Path) -> None:
    import edge_tts
    voice = os.getenv("HUB_TTS_VOICE", "").strip() or DEFAULT_VOICE
    asyncio.run(asyncio.wait_for(edge_tts.Communicate(text, voice).save(str(target)), 45))


def make(text: str, engine=None) -> Path:
    """An .mp3 with the spoken form of ``text``."""
    if engine is None and not available():
        raise SpeakError(INSTALL if os.getenv("HUB_TTS", "").strip().casefold() != "off" else "Giọng nói đang tắt (HUB_TTS=off).")
    said = spoken(text)
    if not re.search(r"\w", said):
        raise SpeakError("Không có chữ nào để đọc.")
    folder().mkdir(parents=True, exist_ok=True)
    target = folder() / f"doc-{uuid.uuid4().hex[:8]}.mp3"
    try:
        (engine or _edge)(said, target)
    except Exception as exc:
        target.unlink(missing_ok=True)
        raise SpeakError(f"Không tạo được giọng nói ({type(exc).__name__}). Thử lại sau.") from exc
    if not target.is_file() or not target.stat().st_size:
        target.unlink(missing_ok=True)
        raise SpeakError("Dịch vụ giọng nói không trả về âm thanh.")
    for old in sorted(folder().glob("doc-*.mp3"), key=lambda p: p.stat().st_mtime)[:-KEEP_FILES]:
        old.unlink(missing_ok=True)
    return target


def is_speech(path: Path) -> bool:
    return path.suffix == ".mp3" and path.parent.name == "speech"


# --------------------------------------------------------------------------- per chat setting
def _path() -> Path:
    return data_dir() / "voice_mode.json"


def _modes() -> dict[str, str]:
    try:
        saved = json.loads(_path().read_text(encoding="utf-8"))
        return saved if isinstance(saved, dict) else {}
    except (OSError, ValueError):
        return {}


def mode(chat_id: int) -> str:
    return _modes().get(str(chat_id), "off")


def wanted(chat_id: int, from_voice: bool = False) -> bool:
    current = mode(chat_id)
    return (current == "on" or current == "auto" and from_voice) and available()


def voice_command(arg: str, ctx) -> str:
    from .quick import Reply
    if ctx.interface != "telegram":
        return "Trả lời bằng giọng nói dùng trong Telegram. Ở đây dùng `/say <chữ>` để máy tính đọc."
    chosen = MODES.get(fold(arg))
    if not arg.strip():
        names = {"on": "đọc mọi câu trả lời", "auto": "đọc khi bạn nhắn thoại", "off": "đang tắt"}
        return Reply(f"🔊 Giọng nói: {names[mode(ctx.chat_id)]}.\n{NOTE}",
                     buttons=[[("Đọc mọi câu", "/voice on"), ("Khi nhắn thoại", "/voice auto"), ("Tắt", "/voice off")]])
    if chosen is None:
        return HELP
    if chosen != "off" and not available():
        return INSTALL
    _path().parent.mkdir(parents=True, exist_ok=True)
    _path().write_text(json.dumps({**_modes(), str(ctx.chat_id): chosen}), encoding="utf-8")
    return {"on": f"🔊 Từ giờ tôi đọc mọi câu trả lời. {NOTE}", "auto": f"🔊 Tôi sẽ đọc khi bạn nhắn bằng giọng nói. {NOTE}",
            "off": "🔇 Đã tắt giọng nói."}[chosen]


def _play(path: Path) -> None:
    if os.name == "nt":
        os.startfile(path)  # noqa: S606 - a file this module has just made


def say_command(arg: str, ctx, engine=None, play=_play) -> str:
    from .quick import Reply
    text = arg.strip()
    if not text and ctx.store is not None and ctx.thread:
        text = next((m["content"] for m in reversed(ctx.store.load_history(ctx.thread, 6)) if m["role"] == "assistant"), "")
    if not text:
        return HELP
    try:
        path = make(text, engine)
    except SpeakError as exc:
        return f"🔇 {exc}"
    if ctx.interface in {"cli", "vscode"}:
        play(path)
    return Reply("🔊", files=[path])
