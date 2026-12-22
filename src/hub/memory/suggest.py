"""Memory the agent proposes and the user approves.

After a turn the user's own message is read with plain rules (no LLM call): a sentence that states something
lasting about them or how they want to work ("tôi đang dùng Windows", "từ giờ trả lời ngắn gọn",
"nhớ là dự án này dùng pnpm") becomes ONE suggestion. Nothing is written until the user taps Lưu
(Telegram, VS Code) or answers c (CLI). A suggestion the user turns down is never offered again.

Saved to the same files as /memory add and /remember: ``~/.agent-hub/user_memory.md`` (all projects) or
``<project>/.hub/project_memory.md`` when the sentence is about "dự án này".
Pending and declined suggestions: ``~/.agent-hub/memory_suggestions.json``. Off with ``HUB_MEMORY_SUGGEST=0``.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import threading
import time
import unicodedata
from pathlib import Path

from ..faults import swallowed
from .store import MemoryStore, data_dir

FILE = "memory_suggestions.json"
MAX_PENDING = 30
MAX_DECLINED = 300
MIN_CHARS, MAX_CHARS = 10, 220
_LOCK = threading.Lock()

_ME = r"(?:tôi|mình|em|tớ|tao)"
# "nhớ (giúp tôi) là X" -> X: the user asks for it outright.
# A bare "nhớ X" is usually a one-off reminder ("nhớ lưu file"): it needs "là", "rằng" or ":".
_EXPLICIT = re.compile(
    rf"^(?:hãy |bạn |agent |cậu )?(?:(?:ghi nhớ|lưu ý|note)(?:(?: giúp| giùm| hộ| cho)(?: {_ME})?)?"
    r"(?: (?:là|rằng|điều này|cái này))?\s*[:,]?"
    rf"|nhớ(?:(?: giúp| giùm| hộ| cho)(?: {_ME})?)?(?: (?:là|rằng)\s*[:,]?|\s*:))\s+(?P<fact>.+)$")
_PATTERNS = [
    # who they are
    re.compile(rf"^(?:tên {_ME} là|{_ME} tên là|cứ gọi {_ME} là|gọi {_ME} là) "),
    re.compile(rf"^{_ME} (?:là|đang là|hiện là) (?:một )?(?:sinh viên|học sinh|lập trình viên|developer|dev|kỹ sư|"
               r"giáo viên|giảng viên|nhân viên|nghiên cứu sinh|data|backend|frontend|fullstack|devops|tester|"
               r"designer|bác sĩ|người)"),
    re.compile(rf"^{_ME} (?:đang |hiện )?(?:sống|ở|làm việc|làm|học) (?:ở|tại) "),
    # tools and preferences
    re.compile(rf"^{_ME} (?:rất |khá )?(?:thích|không thích|ghét|ưu tiên|chuộng|hay dùng|thường dùng|đang dùng|"
               r"chỉ dùng|luôn dùng|quen dùng|quen với|làm việc với|code bằng|viết code bằng|lập trình bằng|"
               r"dùng máy|xài) "),
    # standing rules: something that should hold for later turns too
    re.compile(r"^(?:từ (?:giờ|nay|bây giờ|lần sau)|sau này|về sau|lần sau|mỗi lần|lúc nào cũng|bao giờ cũng|"
               r"luôn luôn|đừng bao giờ|không bao giờ|không được bao giờ)\b"),
    re.compile(rf"^(?:{_ME} |bạn |hãy )?luôn (?:luôn )?(?:trả lời|viết|dùng|giữ|chạy|hỏi|kiểm tra|giải thích|"
               r"comment|đặt|gọi|để)"),
    # English
    re.compile(r"^(?:my name is|call me|i am a|i'm a|i work (?:at|as|with)|i live in|i prefer|i always|i never|"
               r"i (?:usually |mostly )?use|from now on|always|never|please always|please never) "),
]
_EN_EXPLICIT = re.compile(r"^(?:please )?(?:remember|note|keep in mind)(?: that)?[:,]?\s+(?P<fact>.+)$")
_QUESTION_START = re.compile(
    r"^(?:có phải|phải không|làm sao|làm thế nào|tại sao|vì sao|bao giờ|khi nào|ở đâu|cái gì|gì|ai|nào|sao|"
    r"liệu|có nên|nên|what|why|how|when|where|who|which|can|could|should|is|are|do|does)\b")
_QUESTION_END = re.compile(r"(?:\?|\b(?:không|chưa|nhỉ|hả|à|ạ không|đúng không|được không|phải không))\s*$")
_PROJECT = re.compile(r"\b(?:dự án này|project này|repo này|codebase này|trong dự án|ở dự án|cho dự án|"
                      r"this project|this repo)\b")
_SPLIT = re.compile(r"(?<=[.!;])\s+|\n+")


def enabled() -> bool:
    return os.getenv("HUB_MEMORY_SUGGEST", "1").strip().lower() not in {"0", "false", "no", "off"}


def _fold(text: str) -> str:
    """Lower case, no accents, single spaces: duplicate checks ignore typing differences."""
    text = unicodedata.normalize("NFD", text.casefold().replace("đ", "d"))
    return " ".join("".join(c for c in text if unicodedata.category(c) != "Mn").split()).strip(" .!;:,-")


def _clean(sentence: str) -> str:
    sentence = " ".join(sentence.split()).strip(" .!;:,-")
    return sentence[:1].upper() + sentence[1:] if sentence else ""


def _sensitive(text: str) -> bool:
    try:
        from ..privacy import redact_text
        _redacted, counts = redact_text(text)
        return bool(sum(counts.values()))
    except Exception:              # a privacy check that cannot run keeps the suggestion out
        swallowed()
        return True


def find_fact(message: str) -> str | None:
    """The one sentence of ``message`` worth remembering, or None. Plain rules, no model call."""
    text = (message or "").strip()
    if not text or text.startswith("/") or "```" in text or len(text) > 1200:
        return None
    for raw in _SPLIT.split(text):
        sentence = raw.strip().strip("\"'“”")
        lower = " ".join(sentence.casefold().split())
        if not (MIN_CHARS <= len(lower) <= MAX_CHARS) or "?" in lower:
            continue
        if _QUESTION_START.match(lower) or _QUESTION_END.search(lower):
            continue
        explicit = _EXPLICIT.match(lower) or _EN_EXPLICIT.match(lower)
        if explicit:
            start = explicit.start("fact")
            fact = _clean(" ".join(sentence.split())[start:])
            return fact if len(fact) >= 4 else None
        if any(p.match(lower) for p in _PATTERNS):
            return _clean(sentence)
    return None


class SuggestionStore:
    """Pending suggestions by short id, and the folded text of every one the user declined."""

    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else data_dir() / FILE

    def _load(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        return {"pending": data.get("pending") or {}, "declined": data.get("declined") or []}

    def _save(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.path)

    def known(self, fact: str) -> bool:
        key = _fold(fact)
        data = self._load()
        return key in data["declined"] or any(_fold(p["text"]) == key for p in data["pending"].values())

    def add(self, fact: str, scope: str, root: str | None) -> str:
        with _LOCK:
            data = self._load()
            sid = secrets.token_hex(4)
            data["pending"][sid] = {"text": fact, "scope": scope, "root": root, "at": int(time.time())}
            if len(data["pending"]) > MAX_PENDING:      # oldest first out
                for old in sorted(data["pending"], key=lambda k: data["pending"][k]["at"])[:-MAX_PENDING]:
                    data["pending"].pop(old)
            self._save(data)
            return sid

    def get(self, sid: str) -> dict | None:
        return self._load()["pending"].get(sid)

    def take(self, sid: str, *, declined: bool) -> dict | None:
        with _LOCK:
            data = self._load()
            item = data["pending"].pop(sid, None)
            if item and declined:
                data["declined"] = (data["declined"] + [_fold(item["text"])])[-MAX_DECLINED:]
            if item:
                self._save(data)
            return item


def _already_saved(fact: str, store: MemoryStore, root: str | None) -> bool:
    key = _fold(fact)
    saved = store.read_user_memory() + "\n" + (MemoryStore.read_project_memory(root) if root else "")
    return any(key == _fold(line.lstrip("-* ")) for line in saved.splitlines() if line.strip())


def offer(message: str, store: MemoryStore, root: str | None = None,
          suggestions: SuggestionStore | None = None) -> dict | None:
    """Suggestion for the user's message: {"id", "text", "scope", "where"}; None when nothing new is worth it."""
    if not enabled():
        return None
    fact = find_fact(message)
    if not fact or _sensitive(fact):
        return None
    project = bool(root and Path(root).is_dir() and _PROJECT.search(fact.casefold()))
    root = str(root) if project else None
    suggestions = suggestions or SuggestionStore(store.directory / FILE)
    if suggestions.known(fact) or _already_saved(fact, store, root):
        return None
    scope = "project" if project else "user"
    sid = suggestions.add(fact, scope, root)
    return {"id": sid, "text": fact, "scope": scope, "where": where(scope, root)}


def where(scope: str, root: str | None) -> str:
    return f"memory dự án {Path(root).name}" if scope == "project" and root else "memory chung (mọi dự án)"


def offer_text(item: dict) -> str:
    return f"💡 Có vẻ nên nhớ điều này vào {item['where']}:\n«{item['text']}»"


def decide(sid: str, accept: bool, store: MemoryStore, suggestions: SuggestionStore | None = None) -> str:
    """Save (accept) or drop the suggestion ``sid``; returns the message for the user."""
    suggestions = suggestions or SuggestionStore(store.directory / FILE)
    item = suggestions.take(sid, declined=not accept)
    if item is None:
        return "Đề xuất này đã được xử lý hoặc đã hết hạn."
    if not accept:
        return "Đã bỏ qua, sẽ không đề xuất lại câu này."
    if item["scope"] == "project" and item.get("root") and Path(item["root"]).is_dir():
        path = MemoryStore.append_project_memory(item["root"], item["text"])
    else:
        store.append_user_memory(item["text"])
        path = store.user_memory_path
    return f"💾 Đã lưu vào {path}: «{item['text']}»"
