"""Find a file by name in the user's own folders and send it to the chat (0 requests, nothing goes to a model).

    /find hợp đồng · "gửi tôi file hợp đồng trong Downloads" · "gửi tôi file mới nhất trong Downloads"

Looked at: Downloads, Desktop, Documents, Pictures, Videos (where Windows really keeps them) and HUB_FILE_ROOTS
(; separated). Only names are read. Hidden and system folders are skipped, and files that look like secrets (.env,
keys, password stores) are neither listed nor sent.
"""
from __future__ import annotations

import json
import os
import re
import time
import uuid
from datetime import datetime
from pathlib import Path

from .guard import needs_pin
from .memory.store import data_dir
from .privacy import is_secret_path
from .schedules import fold

MAX_RESULTS = 8
MAX_SEND = 49 * 1024 * 1024                # Telegram's limit for a bot upload is 50 MB
MAX_ENTRIES, MAX_SECONDS, MAX_DEPTH = 80_000, 10, 7
_SKIP = {"node_modules", "appdata", "venv", "__pycache__", "site-packages", "$recycle.bin", "system volume information"}
_PLACES = {"downloads": "Downloads", "download": "Downloads", "tai ve": "Downloads", "tai xuong": "Downloads",
           "desktop": "Desktop", "man hinh chinh": "Desktop", "documents": "Documents", "document": "Documents",
           "tai lieu": "Documents", "pictures": "Pictures", "thu muc anh": "Pictures", "videos": "Videos"}
_KINDS = {"pdf": {".pdf"}, "word": {".doc", ".docx"}, "excel": {".xls", ".xlsx", ".xlsm", ".csv"},
          "powerpoint": {".ppt", ".pptx"}, "anh": {".jpg", ".jpeg", ".png", ".webp", ".heic", ".gif"},
          "hinh": {".jpg", ".jpeg", ".png", ".webp", ".heic", ".gif"}, "video": {".mp4", ".mov", ".mkv", ".avi", ".webm"},
          "python": {".py", ".ipynb"}, "javascript": {".js", ".mjs", ".jsx"}, "typescript": {".ts", ".tsx"}, "java": {".java"}, "html": {".html", ".htm"}, "css": {".css"},
          "json": {".json"}, "csv": {".csv"}, "txt": {".txt"}, "zip": {".zip", ".rar", ".7z"}, "nhac": {".mp3", ".wav", ".flac", ".m4a"}, "mp3": {".mp3"}, "mp4": {".mp4"},
          "jpg": {".jpg", ".jpeg"}, "png": {".png"}, "docx": {".docx"}, "xlsx": {".xlsx"}, "pptx": {".pptx"}}
MAX_LISTED = 40                            # "tìm tất cả …": every one is told, the first ones have a button
_SHELL_NAMES = {"Desktop": "Desktop", "Personal": "Documents", "My Pictures": "Pictures", "My Video": "Videos",
                "{374DE290-123F-4565-9164-39C4925E467B}": "Downloads"}


def roots() -> dict[str, list[Path]]:
    """{"Downloads": [paths], ...}; on Windows the real locations (they may have been moved to D: or OneDrive)."""
    found: dict[str, list[Path]] = {name: [Path.home() / name] for name in
                                    ("Downloads", "Desktop", "Documents", "Pictures", "Videos")}
    if os.name == "nt":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as key:
                for value, name in _SHELL_NAMES.items():
                    try:
                        found[name].insert(0, Path(os.path.expandvars(winreg.QueryValueEx(key, value)[0])))
                    except OSError:
                        continue
        except OSError:
            pass
    for extra in os.getenv("HUB_FILE_ROOTS", "").split(";"):
        if extra.strip():
            found.setdefault("HUB_FILE_ROOTS", []).append(Path(extra.strip()).expanduser())
    out = {}
    for name, paths in found.items():
        kept = list(dict.fromkeys(p for p in paths if p.is_dir()))
        if kept:
            out[name] = kept
    return out


def _walk(root: Path, deadline: float, budget: list[int]):
    stack = [(root, 0)]
    while stack:
        folder, depth = stack.pop()
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    budget[0] -= 1
                    if budget[0] < 0 or time.monotonic() > deadline:
                        return
                    name = entry.name
                    if name.startswith((".", "~$")) or name.casefold() in _SKIP:
                        continue
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if depth < MAX_DEPTH:
                                stack.append((Path(entry.path), depth + 1))
                        elif entry.is_file():
                            yield Path(entry.path), entry.stat()
                    except OSError:
                        continue
        except OSError:
            continue


def search(words: list[str], *, place: str = "", kinds: set[str] | None = None, where=None, folder: Path | None = None) -> list[Path]:
    """Newest first; every word must be in the (folded) file name. ``folder``: only in there."""
    places = where or roots()
    folders = [folder] if folder else places.get(place) if place else [p for paths in places.values() for p in paths]
    deadline, budget = time.monotonic() + MAX_SECONDS, [MAX_ENTRIES]
    found: dict[Path, float] = {}
    for folder in folders or []:
        for path, info in _walk(folder, deadline, budget):
            if kinds and path.suffix.casefold() not in kinds or is_secret_path(path.relative_to(folder)):
                continue
            name = re.sub(r"[_\-.]+", " ", fold(path.name))
            if all(word in name for word in words):
                found[path] = info.st_mtime
    return sorted(found, key=lambda p: -found[p])


_NOISE = re.compile(r"\b(?:hay|ban|giup|gium|ho|gui|lay|tim|cho|toi|minh|em|anh ay|cai|file|tep|tai lieu|giay to|trong|o|tu|"
                    r"thu muc|may tinh|tren may|may|cua|len|qua|telegram|voi|di|nhe|nha|ten|la|co|nao|day|xem|ve|moi nhat|"
                    r"vua tai|gan day|gan nhat|latest|liet ke|tat ca|toan bo|moi|cac|nhung|het|ngoai|ben|dang|dau|bao nhieu|danh sach|folder|kiem|duoi|loai|dinh dang|anh ay|nhe)\b")


def _without_folder(query: str) -> tuple[str, Path | None]:
    """"file python trong thư mục DuAn ngoài desktop" → ("file python trong  ngoài desktop", …/Desktop/DuAn)"""
    if not re.search(r"\b(?:thu muc|folder)\b", fold(query)):
        return query, None
    from .folders import mentioned
    folder = mentioned(query)
    if folder is None or folder in [p for paths in roots().values() for p in paths]:
        return query, None
    name = r"\s+".join(map(re.escape, fold(folder.name).split()))
    return re.sub(rf"\b(?:trong |o )?(?:thu muc|folder) (?:ten |la |co ten )*[\"'«“]?{name}[\"'»”]?", " ", " ".join(fold(query).split()), count=1), folder


def parse(query: str) -> dict:
    folded = " ".join(fold(query).split()).strip(" .!")
    folded = re.sub(r"\b(gui|cho|lay) (?:anh|chi|em|bo|me)\b(?= (?:file|tep|cai))", r"\1", folded)     # "anh": you, not a picture
    place = next((name for key, name in _PLACES.items()
                  if re.search(rf"\b(?:trong|o|tu|thu muc|muc)(?: thu muc| muc)? {re.escape(key)}\b", folded)
                  or key in {"downloads", "desktop", "documents"} and re.search(rf"\b{key}\b", folded)), "")
    newest = bool(re.search(r"\b(?:moi nhat|vua tai|gan nhat|gan day|latest)\b", folded))
    rest = folded
    for key in sorted(_PLACES, key=len, reverse=True):
        if _PLACES[key] == place:
            rest = re.sub(rf"\b{re.escape(key)}\b", " ", rest)
    kinds: set[str] = set()
    words = []
    for word in _NOISE.sub(" ", rest).split():
        extension = word if word.startswith(".") else ""
        if word in _KINDS:
            kinds |= _KINDS[word]
        elif extension:
            kinds.add(extension)
        else:
            words += [w for w in re.split(r"[_\-.\s]+", word.strip("\"'«»“”")) if w]
    return {"words": words, "place": place, "kinds": kinds, "newest": newest}


def _size(path: Path) -> str:
    size = path.stat().st_size
    return f"{size / 1048576:.1f} MB" if size >= 1048576 else f"{max(1, size // 1024)} KB"


def _line(path: Path) -> str:
    return f"{path.name} · {_size(path)} · {datetime.fromtimestamp(path.stat().st_mtime):%d/%m/%Y} · {path.parent}"


def _list_file() -> Path:
    return data_dir() / "find_last.json"


def _send(path: Path, ctx) -> str:
    from .quick import Reply
    if not path.is_file():
        return f"File không còn ở đó: {path}"
    if is_secret_path(path.name):
        return f"Từ chối gửi {path.name}: tên file giống file bí mật."
    if ctx.interface in {"telegram", "schedule"} and path.stat().st_size > MAX_SEND:
        return f"{path.name} nặng {_size(path)}, quá giới hạn 49 MB của bot Telegram.\n{path}"
    from .folders import remember
    remember(ctx, path, "sent")
    return Reply(f"📎 {_line(path)}", files=[path])


@needs_pin("find")
def find_command(arg: str, ctx, where=None, send: bool = False) -> str:
    """``/find <tên>`` lists; a button (``/find gui <số> <mã>``) or ``send`` with one clear match sends."""
    from .quick import Reply
    arg = " ".join((arg or "").split())
    picked = re.fullmatch(r"gui (\d+) ([0-9a-f]{6})", arg)
    if picked:
        try:
            saved = json.loads(_list_file().read_text(encoding="utf-8"))
            assert saved["id"] == picked.group(2)
            return _send(Path(saved["files"][int(picked.group(1)) - 1]), ctx)
        except (OSError, ValueError, KeyError, IndexError, AssertionError):
            return "Danh sách đó đã cũ, hãy tìm lại bằng /find."
    if re.match(r"[\"“]?(?:[A-Za-z]:[\\/]|/\w)", arg) and (path := Path(arg.strip("\"“” "))).is_file():
        return f"Từ chối gửi {path.name}: tên file giống file bí mật." if is_secret_path(path.relative_to(path.anchor)) else _send(path, ctx)
    rest, folder = _without_folder(arg) if where is None else (arg, None)
    wanted = parse(rest)
    if not wanted["words"] and not wanted["newest"] and not wanted["kinds"]:
        return "Dùng: `/find <tên file> [trong downloads | desktop | documents]`, ví dụ `/find hợp đồng pdf`."
    found = search(wanted["words"], place=wanted["place"], kinds=wanted["kinds"], where=where, folder=folder)
    if not found:
        places = str(folder) if folder else wanted["place"] or ", ".join(where or roots())
        return f"Không thấy file nào khớp «{arg}» (đã tìm trong {places}; thêm thư mục bằng HUB_FILE_ROOTS)."
    if send and (len(found) == 1 or wanted["newest"]):
        return _send(found[0], ctx)
    token, shown = uuid.uuid4().hex[:6], found[:MAX_RESULTS]
    _list_file().write_text(json.dumps({"id": token, "files": [str(p) for p in shown]}, ensure_ascii=False), encoding="utf-8")
    told = found[:MAX_LISTED] if _EVERY.search(fold(arg)) else shown
    more = f" (hiện {len(told)} file mới nhất)" if len(found) > len(told) else ""
    lines = [f"🔎 {len(found)} file khớp{more}" + (f" trong {folder}" if folder else "") + ":", *(f"{i}. {_line(p)}" for i, p in enumerate(told, 1))]
    buttons = [[(f"{i}. {p.name}"[:40], f"/find gui {i} {token}")] for i, p in enumerate(shown, 1)]
    return Reply("\n".join(lines), buttons=buttons if ctx.shows_buttons else [])


_EVERY = re.compile(r"\b(?:tat ca|toan bo|het|liet ke|danh sach|cac|nhung|moi file)\b")
_ASK = re.compile(r"^(?:(?:hay|ban|giup toi) )?(?:gui|lay)(?: (?:giup|gium|ho))?(?: cho)? (?:toi|minh|em|anh|chi)\b.*"
                  r"\b(?:file|tep|anh chup|pdf|word|excel|powerpoint)\b")
_LOOK = re.compile(r"^(?:(?:hay|ban|giup toi) )?(?:gui|lay|tim|liet ke|kiem)\b.*\b(?:file|tep|pdf|word|excel|anh|video|nhac)\b")
# "tìm file báo cáo tháng 11": a document, wherever it is; "tìm file xử lý đăng nhập" is about code
_PAPER = re.compile(r"\b(?:bao cao|hop dong|hoa don|bang (?:luong|diem|gia)|bao gia|don (?:xin|hang)|giay (?:to|phep|khai sinh)|cv|so yeu|ho so|bai (?:tap|giang|viet|thuyet trinh)"
                    r"|luan van|do an|tai lieu|sach|de thi|de cuong|thoi khoa bieu|lich hoc|danh sach|ke hoach|anh|hinh|video|nhac|excel|word|powerpoint|pdf|slide)\b")
_CODE = re.compile(r"\b(?:du an|project|source|code|repo|ham|class|module|git|commit|diff)\b|\.(?:py|js|ts|java|cpp|go|rs)\b")


_THEN = re.compile(r"\b(?:roi|sau do|va) (?:doc|tom tat|tong hop|gop|xoa|chuyen|nen|doi|sua|lam|viet|tinh|in|dem|copy|chep|bo|gui email)\b")       # more than a search


def natural(text: str, ctx) -> str | None:
    folded = " ".join(fold(text or "").split()).strip(" .!")
    if "?" in text or len(folded) > 140:
        return None
    rest, folder = _without_folder(text)
    if folder is None and _CODE.search(folded) or _THEN.search(folded):
        return None
    from .agents.task.words import wants_task
    if wants_task(text):                                              # "tìm ảnh trùng nhau trong pictures rồi bỏ bớt": work, not a search
        return None
    wanted = parse(rest)
    if not (_ASK.match(folded) or _LOOK.match(folded) and (wanted["place"] or folder or re.search(r"\btren may\b|\bmay tinh\b", folded)
                                                                or not (ctx.extra or {}).get("bound") and _PAPER.search(folded))):
        return None
    if not wanted["words"] and not wanted["newest"] and not (wanted["kinds"] and (wanted["place"] or folder)):
        return None
    return find_command(text, ctx, send=folded.startswith("gui") or " gui " in f" {folded} " or "lay" in folded.split()[:3])
