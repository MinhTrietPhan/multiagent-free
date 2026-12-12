"""Voice messages (Telegram): speech -> text, then the text is handled like a typed message.

Engines (``HUB_VOICE``):
* ``auto`` (default): ``local`` when faster-whisper is installed, otherwise ``gemini``.
* ``local``: faster-whisper on this machine (0 requests, audio never leaves the machine). Model from
  ``HUB_WHISPER_MODEL`` (default ``small``; ``base`` is faster, ``medium`` better for Vietnamese).
* ``gemini``: one Gemini request with the audio attached. The audio itself cannot be redacted; it is logged
  in the egress log by hash only.
* ``off``: voice messages are refused.

Messages longer than ``HUB_VOICE_MAX_SECONDS`` (default 180) are refused before download.
"""
from __future__ import annotations

import base64
import importlib.util
import os
import re
from pathlib import Path

from .progress import report

AUDIO_MIME = {".ogg": "audio/ogg", ".oga": "audio/ogg", ".opus": "audio/ogg", ".mp3": "audio/mp3",
              ".wav": "audio/wav", ".m4a": "audio/aac", ".aac": "audio/aac", ".flac": "audio/flac",
              ".webm": "audio/webm"}
MAX_BYTES = 20 * 1024 * 1024
PRIVACY_NOTE = "⚠ Giọng nói được gửi lên Gemini để chuyển thành chữ (âm thanh không che được thông tin nhạy cảm)."
PROMPT = ("Chép lại NGUYÊN VĂN lời nói trong đoạn ghi âm (thường là tiếng Việt, có thể lẫn thuật ngữ tiếng Anh, "
          "tên file, lệnh). Viết đúng chính tả, thêm dấu câu. Tên file/lệnh/code viết đúng dạng kỹ thuật "
          "(vd `main.py`, `pytest`). Chỉ trả về lời nói, không giải thích, không trả lời câu hỏi trong đó. "
          "Không nghe được lời nào: trả về chuỗi rỗng.")
_WHISPER = None


class VoiceError(RuntimeError):
    pass


def mode() -> str:
    value = os.getenv("HUB_VOICE", "auto").strip().casefold()
    if value in {"0", "false", "no", "off"}:
        return "off"
    if value == "auto":
        try:
            installed = importlib.util.find_spec("faster_whisper") is not None
        except (ImportError, ValueError):
            installed = False
        return "local" if installed else "gemini"
    return value if value in {"local", "gemini"} else "gemini"


def max_seconds() -> int:
    try:
        return max(5, min(900, int(os.getenv("HUB_VOICE_MAX_SECONDS", "180"))))
    except ValueError:
        return 180


def mime_of(path: Path, fallback: str = "audio/ogg") -> str:
    return AUDIO_MIME.get(path.suffix.lower(), fallback)


def check(duration: int | None, size: int | None) -> None:
    if mode() == "off":
        raise VoiceError("Tin nhắn thoại đang tắt (HUB_VOICE=off).")
    if duration and duration > max_seconds():
        raise VoiceError(f"Tin nhắn thoại dài {duration}s, giới hạn {max_seconds()}s (HUB_VOICE_MAX_SECONDS).")
    if size and size > MAX_BYTES:
        raise VoiceError("File âm thanh quá lớn (tối đa 20 MB).")


def clean(text: str) -> str:
    text = str(text or "").strip()
    text = re.sub(r"^```\w*\s*|\s*```$", "", text).strip()
    text = re.sub(r"^(?:transcript|bản chép|lời nói)\s*:\s*", "", text, flags=re.IGNORECASE)
    return text.strip().strip('"“”').strip()


def _local(path: Path) -> str:
    global _WHISPER
    try:
        from faster_whisper import WhisperModel
    except ImportError as exc:
        raise VoiceError("HUB_VOICE=local cần `pip install faster-whisper`.") from exc
    if _WHISPER is None:
        report("Nạp model Whisper (lần đầu hơi lâu)…")
        _WHISPER = WhisperModel(os.getenv("HUB_WHISPER_MODEL", "small"), device="auto", compute_type="int8")
    segments, _ = _WHISPER.transcribe(str(path), language=os.getenv("HUB_WHISPER_LANGUAGE") or None, vad_filter=True)
    return " ".join(s.text.strip() for s in segments)


def _gemini(path: Path, mime: str, llm_factory=None) -> str:
    from langchain_core.messages import HumanMessage
    if llm_factory is None:
        from .model_router import get_llm as llm_factory
    data = base64.b64encode(path.read_bytes()).decode("ascii")
    message = HumanMessage(content=[{"type": "text", "text": PROMPT},
                                    {"type": "media", "mime_type": mime, "data": data}])
    response = llm_factory("voice").invoke([message])
    content = getattr(response, "content", response)
    if isinstance(content, list):
        content = "\n".join(b if isinstance(b, str) else str(b.get("text", "")) for b in content if b)
    return str(content or "")


def transcribe(path: str | Path, mime: str = "", llm_factory=None) -> tuple[str, str]:
    """(text, engine). Raises VoiceError when nothing usable was heard."""
    path = Path(path)
    engine = mode()
    if engine == "off":
        raise VoiceError("Tin nhắn thoại đang tắt (HUB_VOICE=off).")
    if not path.is_file() or path.stat().st_size == 0:
        raise VoiceError("File âm thanh rỗng.")
    if path.stat().st_size > MAX_BYTES:
        raise VoiceError("File âm thanh quá lớn (tối đa 20 MB).")
    report("Chuyển giọng nói thành chữ" + (" trên máy…" if engine == "local" else " (Gemini)…"))
    text = clean(_local(path) if engine == "local" else _gemini(path, mime or mime_of(path), llm_factory))
    if not text:
        raise VoiceError("Không nghe rõ lời nào trong tin nhắn thoại.")
    return text, engine
