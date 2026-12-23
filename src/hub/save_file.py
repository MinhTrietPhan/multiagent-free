"""Save the code the hub just wrote to a file on this computer (0 requests).

    "tạo file ra desktop" · "lưu đoạn code trên thành gaf.html" · "/code tạo file gaf.html ở desktop với nội dung trên"
    /save [desktop | documents | downloads | <thư mục>] [tên file] · /save mở (mở file vừa lưu)

The code is the last fenced block of a recent answer in this conversation. Nothing is overwritten: an existing name
gets "-2", "-3"… Where: the place the sentence names, else the folder of the project session, else the Desktop.
"""
from __future__ import annotations

import json
import os
import re
import sys
import unicodedata
from pathlib import Path

from .faults import swallowed
from .guard import Ask, blocks, needs_pin
from .memory.store import data_dir
from .schedules import fold

_FENCE = re.compile(r"```([\w+#.-]*)[^\n]*\n(.*?)```", re.DOTALL)
EXTENSIONS = {"html": ".html", "htm": ".html", "xml": ".xml", "svg": ".svg", "css": ".css", "js": ".js", "javascript": ".js",
              "jsx": ".jsx", "ts": ".ts", "typescript": ".ts", "tsx": ".tsx", "json": ".json", "py": ".py", "python": ".py",
              "java": ".java", "c": ".c", "cpp": ".cpp", "c++": ".cpp", "cs": ".cs", "csharp": ".cs", "go": ".go", "rust": ".rs",
              "rs": ".rs", "php": ".php", "rb": ".rb", "ruby": ".rb", "kotlin": ".kt", "swift": ".swift", "sql": ".sql",
              "sh": ".sh", "bash": ".sh", "powershell": ".ps1", "ps1": ".ps1", "bat": ".bat", "cmd": ".bat", "yaml": ".yaml",
              "yml": ".yaml", "toml": ".toml", "ini": ".ini", "md": ".md", "markdown": ".md", "csv": ".csv", "txt": ".txt",
              "text": ".txt", "r": ".r", "dart": ".dart", "vue": ".vue", "lua": ".lua", "tex": ".tex", "latex": ".tex"}
PLACES = {"desktop": "Desktop", "man hinh chinh": "Desktop", "man hinh desktop": "Desktop", "ngoai man hinh": "Desktop",
          "documents": "Documents", "document": "Documents", "tai lieu": "Documents", "downloads": "Downloads",
          "download": "Downloads", "tai ve": "Downloads", "tai xuong": "Downloads"}
_NAME = re.compile(r"(?<![\w/\\.])([\w\-. ]{0,60}?[\w\-]\.([A-Za-z0-9]{1,5}))(?![\w])")
_SAVE = re.compile(r"\b(?:tao|luu|ghi|xuat|save|dua|bo|cho)(?: lai| ra| thanh| giup| gium| dum| ho| no| cai nay| doan nay| code nay)*"
                   r" (?:(?:thanh |vao |ra )?(?:1 |mot |cai )?(?:file|tep|tap tin)|(?:doan |cai )?code (?:tren|nay|do|vua roi)|"
                   r"(?:noi dung|doan) (?:tren|nay|do|vua roi))\b")
_POINTS_BACK = re.compile(r"\b(?:tren|vua roi|vua viet|vua tao|nay|do|cai nay|noi dung|o tren|luc nay|ban nay)\b")
MIN_LINES = 3


def _blocks(text: str) -> list[tuple[str, str]]:
    return [(lang.casefold(), body) for lang, body in _FENCE.findall(text or "") if body.strip()]


def last_code(messages: list) -> tuple[str, str] | None:
    """(language, code) of the last fenced block in the hub's recent answers; messages are dicts or chat messages."""
    seen = 0
    for message in reversed(messages or []):
        role = message.get("role") if isinstance(message, dict) else getattr(message, "type", "")
        if role not in {"assistant", "ai"}:
            continue
        seen += 1
        content = message.get("content") if isinstance(message, dict) else message.content
        found = [b for b in _blocks(str(content)) if len(b[1].strip().splitlines()) >= MIN_LINES or b[0] in EXTENSIONS]
        if found:
            return max(found, key=lambda b: len(b[1])) if len(found) > 1 and found[-1][0] in {"", "bash", "sh"} else found[-1]
        if seen >= 4:
            return None
    return None


def wanted(text: str) -> bool:
    """The sentence asks to put earlier code into a file (not to write new code)."""
    folded = fold(" ".join((text or "").split()))
    if not folded or len(folded.split()) > 30 or "?" in text:
        return False
    if not _SAVE.search(folded):
        return False
    return bool(place_of(text) or _POINTS_BACK.search(folded) or re.fullmatch(r"(?:/save|luu|save)( .*)?", folded))


def place_of(text: str) -> str:
    folded = fold(" ".join((text or "").split()))
    for key in sorted(PLACES, key=len, reverse=True):
        if re.search(rf"\b{key}\b", folded):
            return PLACES[key]
    return ""


def name_of(text: str) -> str:
    """A file name the user wrote ("gaf.html"), else ''."""
    for match in _NAME.finditer(unicodedata.normalize("NFC", text or "")):
        name = match.group(1).strip().split(" ")[-1]
        if match.group(2).casefold() in {ext.lstrip(".") for ext in EXTENSIONS.values()} | {"htm", "txt"}:
            return name
    return ""


def _slug(text: str) -> str:
    words = re.findall(r"[a-z0-9]+", fold(text))[:6]
    return "-".join(words)[:50]


def guess_name(lang: str, code: str) -> str:
    ext = EXTENSIONS.get(lang, "")
    if not ext:
        ext = ".html" if re.search(r"<html|<!doctype html", code, re.I) else ".py" if re.search(r"^\s*(?:def |import |from \w+ import )", code, re.M) else ".txt"
    title = re.search(r"<title>(.*?)</title>", code, re.I | re.S)
    stem = _slug(title.group(1)) if title else ""
    return f"{stem or 'code'}{ext}"


def folder_for(text: str, bound: str | None) -> Path:
    from .find_files import roots
    place = place_of(text)
    if place:
        found = roots().get(place)
        if found:
            return found[0]
    if bound and Path(bound).is_dir():
        return Path(bound)
    found = roots().get("Desktop")
    return found[0] if found else Path.home()


def free_path(folder: Path, name: str) -> Path:
    target = folder / name
    stem, suffix, n = target.stem, target.suffix, 2
    while target.exists():
        target = folder / f"{stem}-{n}{suffix}"
        n += 1
    return target


TO_LOOK_AT = {".html", ".htm", ".svg", ".txt", ".md", ".csv"}      # opening any other file may run it (.bat, .py, .js)


def _last_path() -> Path:
    return data_dir() / "saved_last.json"


def already_there(text: str, messages: list):
    """"tạo file ra desktop" after the Code Agent wrote the files itself: say where they are. None: it did not."""
    from .agents.qa.project import registered_roots
    from .quick import Reply
    said = "\n".join(str(m.get("content") if isinstance(m, dict) else m.content) for m in (messages or [])[-6:]
                     if (m.get("role") if isinstance(m, dict) else getattr(m, "type", "")) in {"assistant", "ai"})
    place = place_of(text)
    for root in reversed([Path(r) for r in registered_roots()]):
        if root.name not in said or not root.is_dir() or place and place.casefold() not in (p.casefold() for p in root.parts):
            continue
        files = [f for f in sorted(root.iterdir()) if f.is_file() and not f.name.startswith(".") and f.suffix in EXTENSIONS.values()]
        if not files:
            continue
        main = next((f for f in files if f.name in {"index.html", "main.py"}), files[0])
        page = main.suffix.lower() in TO_LOOK_AT
        if page:
            _last_path().write_text(json.dumps({"path": str(main)}, ensure_ascii=False), encoding="utf-8")
        return Reply(f"📁 File đã có sẵn trên máy rồi, tôi tạo ở lượt trước: `{main}`" + (f" (và {len(files) - 1} file khác cùng thư mục)." if len(files) > 1 else "."),
                     files=[str(main)], buttons=[[("🌐 Mở file", "/save mở")]] if page else [])
    return None


def save(text: str, messages: list, bound: str | None = None):
    """Write the code; a quick.Reply (with the file to send) or a plain reason why not."""
    from .quick import Reply
    found = last_code(messages)
    if found is None:
        return already_there(text, messages) or Reply("Chưa thấy đoạn code nào trong các câu trả lời gần đây để lưu. Nhờ tôi viết code trước, rồi nhắn «lưu ra desktop».", ok=False)
    lang, code = found
    name = name_of(text) or guess_name(lang, code)
    if os.sep in name or "/" in name or name.startswith("."):
        name = guess_name(lang, code)
    folder = folder_for(text, bound)
    target = free_path(folder, name)
    target.write_text(code if code.endswith("\n") else code + "\n", encoding="utf-8", newline="\n")
    _last_path().write_text(json.dumps({"path": str(target)}, ensure_ascii=False), encoding="utf-8")
    lines = len(code.splitlines())
    open_button = [[("🌐 Mở file", "/save mở")]] if target.suffix.lower() in TO_LOOK_AT else []
    return Reply(f"💾 Đã lưu `{target}` ({lines} dòng).", files=[str(target)], buttons=open_button)


def _history(ctx) -> list:
    store, thread = getattr(ctx, "store", None), getattr(ctx, "thread", "")
    if store is None or not thread:
        return []
    try:
        return store.load_history(thread, 8)
    except Exception:
        swallowed()
        return []


def _open_last() -> str:
    try:
        path = Path(json.loads(_last_path().read_text(encoding="utf-8"))["path"])
    except (OSError, ValueError, KeyError):
        return "Chưa lưu file nào."
    if not path.exists():
        return f"File `{path}` không còn nữa."
    from . import pc
    if not pc.enabled():
        return "Điều khiển máy đang tắt (HUB_PC=0 trong .env)."
    if path.suffix.lower() not in TO_LOOK_AT:
        return f"Mở `{path}` có thể là chạy nó, nên tôi không tự làm. Bạn xem lại nội dung rồi tự mở file trên máy."
    _start(path)
    return f"🌐 Đã mở `{path.name}`."


def _start(path: Path) -> None:
    if os.name == "nt":
        os.startfile(str(path))          # noqa: S606 - a file the hub itself wrote, opened with its usual program
    else:
        import subprocess
        subprocess.Popen(["xdg-open" if sys.platform != "darwin" else "open", str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


@needs_pin("save")
def save_command(arg: str, ctx):
    """/save [nơi] [tên file] · /save mở"""
    from .projects import bound_root
    if fold(arg or "").strip() in {"mo", "open", "mo file"}:
        return _open_last()
    return save(f"lưu {arg}", _history(ctx), bound_root())


def natural(text: str, ctx):
    if not wanted(text):
        return None
    history = _history(ctx)
    if last_code(history) is None:
        return already_there(text, history)      # None: nothing to save: maybe a request to write a new file, the agents take it
    if blocks(ctx):
        return Ask(text)
    from .projects import bound_root
    return save(text, history, bound_root())
