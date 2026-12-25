"""Everyday work on files and folders of this computer, by code (0 requests).

    trong download có gì · file tải về gần nhất là gì · đọc file lời chúc ngoài desktop
    tạo thư mục ảnh gia đình ngoài desktop · đổi tên nó thành hop-dong.pdf · chuyển file đó ra desktop
    xoá hết file zip trong download · xoá folder mới tạo đi

"nó", "file đó", "folder mới tạo": the file or folder this chat last made, moved, found or sent (``remember``). Nothing is
overwritten (a free name is taken), renaming and moving have a button back, and throwing away asks first and only moves to
the recycle bin. A sentence is taken only when the whole of it is one of these and the file is really there; the rest is
for the Task Agent, which writes a script.
"""
from __future__ import annotations

import json
import re
import time
import unicodedata
import uuid
from datetime import datetime
from pathlib import Path

from . import activity, find_files, intent
from .agents.task.helper import free
from .agents.task.helper import move as move_file
from .agents.task.helper import trash as to_bin
from .guard import needs_pin
from .memory.store import data_dir
from .privacy import is_secret_path
from .schedules import fold

FRESH, SHOW, READ_MOST, READ_FIRST = 2 * 3600, 30, 3000, 1800
TEXTS = {".txt", ".md", ".csv", ".log", ".json", ".ini", ".yaml", ".yml", ".srt", ".pdf", ".docx"}

# --------------------------------------------------------------------------- the words
_LEAD = r"(?:(?:hay|ban|giup toi|giup minh|lam on|ok|oke|roi|u|gio|bay gio|the)[ ,]+)*"
_TAIL = r"(?: (?:di|nhe|nha|voi|luon|giup|gium|dum|ho|cho toi|cho minh|toi|minh|em|a|ngay|duoc khong|vay|the))*"
_IN = r"(?:ngoai|trong|tren|o|ben|vao|ra|sang|qua|toi|len|tu)"
_KNOWN = {**{k: v for k, v in find_files._PLACES.items()}, "man hinh nen": "Desktop", "man hinh desktop": "Desktop"}
_FOLDER = r"(?:thu muc|folder|muc)"
_TYPE = r"(?:file|tep|tap tin|thu muc|folder|anh|hinh|video|tai lieu)"
_ALL = r"(?:het|tat ca|toan bo|sach|cac|may|nhung)"
_REF = re.compile(rf"(?:luon |ca |cai )*(?:no|(?:cai |{_TYPE} )(?:do|nay|kia|ay|vua roi|(?:moi|vua) (?:tao|doi|chuyen|gui|tai|luu|lam|tim)(?: (?:xong|ra|ve|do))?))")
_SPLIT_MORE = re.compile(r"[,;]| (?:roi|xong|sau do|dong thoi) | (?:va|voi) (?:doi|chuyen|xoa|tao|gui|copy|nen|bo|dua)\b")


def _p(pattern: str) -> re.Pattern:
    return re.compile(rf"{_LEAD}{pattern}{_TAIL}")


_NEWEST = _p(r"(?:(?:cai )?(?:file|tep|cai)(?: (?:nao|gi))? (?:(?:moi |vua )?(?:tai(?: ve| xuong)?)(?: (?:gan nhat|moi nhat|gan day))?|(?:gan nhat|moi nhat) (?:trong (?:downloads?|tai ve)|(?:toi )?(?:vua )?tai(?: ve)?))"
             r"(?: (?:la|ten|cai|file|cua toi))*(?: (?:gi|nao|dau))?|(?:toi |minh )?(?:vua|moi) tai(?: ve)? (?:file|cai) (?:gi|nao))")
_LIST = [_p(rf"(?:trong|ngoai|tren|o)(?: {_FOLDER})* (?P<place>.+?) (?:dang )?(?:co|gom|chua)(?: (?:nhung|cac|may|bao nhieu))?(?: (?:file|tep|thu muc|folder|thu|cai|anh))?(?: (?:gi|nao))*(?: (?:trong do|vay|the))*"),
         _p(rf"(?:{_FOLDER} )?(?P<place>downloads?|desktop|documents?|tai ve) (?:dang )?(?:co|gom|chua)(?: (?:nhung|cac))?(?: (?:file|tep|thu|cai))? (?:gi|nao)"),
         _p(rf"{_FOLDER} (?P<place>.+?) (?:dang )?(?:co|gom|chua)(?: (?:nhung|cac))?(?: (?:file|tep|thu|cai))? (?:gi|nao)"),
         _p(rf"(?:xem|coi|liet ke|cho (?:toi|minh) xem)(?: (?:{_ALL}|danh sach))* (?:file|tep|thu muc|folder|anh)(?: (?:co|nam|dang co))? (?:trong|ngoai|tren|o)(?: {_FOLDER})? (?P<place>.+?)")]
_MAKE = _p(rf"(?:(?:{_IN} )(?:{_FOLDER} )?(?P<first>[\w .-]+?),? )?(?:tao|lam|them)(?: (?:ra|giup|cho|toi|minh|mot|1|cai|them|san))* (?:thu muc|folder)(?: moi)?(?: (?:ten la|co ten la|co ten|dat ten la|dat ten|ten|la))?(?: (?P<name>.+?))?")
_RENAME = [_p(rf"(?:doi|sua|dat)(?: lai)? ten(?: lai)?(?: (?:cua|cho))*(?: (?P<type>{_TYPE}))?(?: (?P<what>.+?))?(?: lai)? (?:thanh|sang) (?P<new>.+?)"),
           _p(r"(?:doi|sua|chuyen)(?: ten)? lai (?:thanh|la) (?P<new>.+?)")]
_MOVE = _p(rf"(?P<verb>chuyen|di chuyen|doi|dua|keo|bo|cat|copy|sao chep|chep)(?: (?P<all>{_ALL}))*(?: (?P<type>{_TYPE}))?(?: (?P<what>.+?))? (?:ra|vao|sang|qua|len|ve)(?: (?:ngoai|trong|cai|o|tren))*(?: {_FOLDER})? (?P<place>.+?)")
_TRASH = _p(rf"(?:xoa(?: bo)?|bo|vut|delete)(?: (?P<all>{_ALL}))*(?: (?P<type>{_TYPE}))?(?: (?P<what>.+?))?(?: (?:vao|sang) thung rac)?")
_WRITE = re.compile(r"(?:(?:hay|ban|giup toi) )*(?:(?:sua|doi|thay)(?: lai)? (?:noi dung|chu)(?: (?:cua|trong))?(?: (?:no|file do|file nay|file|trong do))? (?:lai )?thanh (?P<new>.+)|(?:them|ghi them|viet them)(?: (?:dong|cau|chu))? (?P<more>.+?) vao (?:no|file do|file nay|cuoi file|cuoi file do|trong do))(?: (?:di|nhe|nha|giup toi))?")
_READ = [_p(r"(?:doc|xem|mo xem|cho (?:toi|minh) (?:xem|doc))(?: (?:noi dung|giup toi|cho toi|cua|trong))*(?: (?P<type>file|tep|tai lieu))(?: (?P<what>.+?))?(?: (?:viet|noi|ghi|co) gi)?"),
         _p(r"(?:trong )?(?P<type>file|tep|tai lieu) (?P<what>.+?) (?:viet|noi|ghi|co|chua)(?: (?:noi dung|nhung))? gi")]
_SEND = _p(r"(?:gui|dua|cho)(?: (?:luon|cho toi|cho minh|toi|minh|qua|lai))* (?P<what>.+?)(?: (?:cho (?:toi|minh)|qua day|vao day|len day|qua (?:tele(?:gram)?|zalo)?))?")


class _Said:
    """The sentence twice, letter for letter: without accents to understand it, as typed for the names in it."""

    def __init__(self, text: str):
        self.raw = unicodedata.normalize("NFC", " ".join((text or "").split())).strip(" .!?")
        self.folded = fold(self.raw).casefold()
        if len(self.raw) != len(self.folded):
            self.raw = self.folded

    def part(self, found: re.Match, name: str) -> str:
        return self.raw[found.start(name):found.end(name)].strip(" \"'«»“”.,") if found.groupdict().get(name) else ""


# --------------------------------------------------------------------------- the last one: "nó"
def _last_path() -> Path:
    return data_dir() / "file_last.json"


def _read_json(path: Path) -> dict:
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
        return saved if isinstance(saved, dict) else {}
    except (OSError, ValueError):
        return {}


def _key(ctx) -> str:
    from .opener import chat_key
    return chat_key(ctx)


def remember(ctx, path: Path, how: str = "") -> None:
    """This chat now talks about ``path``."""
    if ctx is None:
        return
    saved = {k: v for k, v in _read_json(_last_path()).items() if time.time() - v.get("at", 0) < FRESH}
    saved[_key(ctx)] = {"path": str(path), "how": how, "at": time.time()}
    _last_path().write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")


def last(ctx) -> tuple[Path, str] | None:
    """(the file or folder of "nó", how it came up), unless the chat did something else on the computer since."""
    from .filework import sent
    item = _read_json(_last_path()).get(_key(ctx)) or {}
    path, at = Path(item["path"]) if item.get("path") else None, item.get("at", 0)
    if (new := sent(ctx, set())[:1]) and new[0].stat().st_mtime > at:
        path, at, item = new[0], new[0].stat().st_mtime, {"how": "sent"}
    acts = activity.recent(ctx)
    if path is None or not path.exists() or time.time() - at > FRESH or acts and acts[-1]["at"] >= at:
        return None
    return path, item.get("how", "")


# --------------------------------------------------------------------------- which files
def _place(name: str, ctx) -> Path | None:
    """A folder by what people call it, else None."""
    from .filework import _folders
    folded = re.sub(rf"^(?:(?:{_IN}|{_FOLDER}|cai) )+(?=\S)", "", fold(name).casefold().strip())
    if re.fullmatch(r"(?:no|do|nay|thu muc do|(?:moi|vua) tao)", folded):
        now = last(ctx)
        return now[0] if now and now[0].is_dir() else None
    if folded in _KNOWN:
        return next(iter(find_files.roots().get(_KNOWN[folded], [])), None)
    found = [p for p in _folders(folded.split()) if fold(p.name).casefold() == folded] if folded else []
    return found[0] if found else None


def mentioned(text: str) -> Path | None:
    """The folder of the user a longer sentence names: "tìm file python trong thư mục DuAn ngoài desktop"."""
    from .filework import _folders
    folded = " ".join(fold(text).casefold().split())
    top = next((p for key, name in _KNOWN.items() if re.search(rf"\b{re.escape(key)}\b", folded) for p in find_files.roots().get(name, [])), None)
    for found in re.finditer(rf"\b{_FOLDER} (?:ten |la |co ten )*[\"'«“]?(?=\S)", folded):
        words = folded[found.end():].split()[:6]
        for count in range(len(words), 0, -1):
            name = " ".join(words[:count]).strip(" \"'«»“”.,;:")
            if not name or name in _KNOWN:
                continue
            same = [p for p in _folders(name.split()) if fold(p.name).casefold() == name]
            if same:
                return next((p for p in same if top and p.is_relative_to(top)), same[0])
    return None


def _cut_place(phrase: str, ctx) -> tuple[str, Path | None]:
    """"ảnh ở đà lạt trên desktop" → ("ảnh ở đà lạt", the desktop)"""
    folded = fold(phrase).casefold()
    if len(folded) != len(phrase):
        phrase = folded
    for found in re.finditer(rf"(?:^|\s)(?:{_IN}) (?:(?:{_IN}|{_FOLDER}|cai|cua) )*", folded):
        if place := _place(phrase[found.end():], ctx):
            return phrase[:found.start()].strip(), place
    return phrase, None


def _inside(path: Path) -> bool:
    """In one of the user's own places, and not such a place itself."""
    tops = [p.resolve() for paths in find_files.roots().values() for p in paths] + [data_dir().resolve() / "uploads", data_dir().resolve() / "files"]
    path = path.resolve()
    return path not in tops and any(path.is_relative_to(top) for top in tops)


def _shown(folder: Path) -> list[Path]:
    try:
        return sorted((p for p in folder.iterdir() if not p.name.startswith((".", "~$")) and p.name.casefold() not in {"desktop.ini", "thumbs.db"} and not is_secret_path(p.name)),
                      key=lambda p: (not p.is_dir(), p.name.casefold()))
    except OSError:
        return []


def _candidates(what: str, kind: str, place: Path | None, ctx, many: bool = False) -> list[Path]:
    """The files or folders a phrase names, best first; only real, not secret, in the user's own places."""
    from .filework import _folders, _path_in, candidates
    folded = fold(what).casefold().strip()
    if path := _path_in(what):
        return [path] if _inside(path) and not is_secret_path(path.name) else []
    if not folded or _REF.fullmatch(f"{kind} {folded}".strip()) or _REF.fullmatch(folded):
        now = last(ctx) if folded else None
        return [now[0]] if now and _inside(now[0]) and (kind not in {"thu muc", "folder"} or now[0].is_dir()) else []
    if kind in {"thu muc", "folder"}:
        pool = [p for p in _shown(place) if p.is_dir()] if place else _folders(folded.split())
        exact = [p for p in pool if fold(p.name).casefold() == folded]
        return exact or [p for p in pool if all(w in fold(p.name).casefold() for w in folded.split())]
    wanted = find_files.parse(folded)
    if place is not None:
        pool = [p for p in _shown(place) if p.is_file() or not kind]
        exact = [p for p in pool if folded in {fold(p.name).casefold(), fold(p.stem).casefold()}]
        words = [w for w in wanted["words"] if f".{w}" not in _endings(pool) or not many]
        ends = wanted["kinds"] | {f".{w}" for w in wanted["words"] if f".{w}" in _endings(pool) and many}
        return exact or [p for p in pool if (words or ends) and all(w in re.sub(r"[_\-.]+", " ", fold(p.name).casefold()) for w in words) and (not ends or p.suffix.casefold() in ends)]
    return [p for p in candidates(folded, set(), ctx) if _inside(p)]


def _endings(pool: list[Path]) -> set[str]:
    return {p.suffix.casefold() for p in pool if p.suffix}


# --------------------------------------------------------------------------- telling
def _size(path: Path) -> str:
    from .filework import _size as text
    return text(path.stat().st_size)


def _where(folder: Path) -> str:
    for name, paths in find_files.roots().items():
        for top in paths:
            if folder.resolve() == top.resolve():
                return name
            if folder.resolve().is_relative_to(top.resolve()):
                return f"{name} › {' › '.join(folder.resolve().relative_to(top.resolve()).parts)}"
    return str(folder)


def _reply(text: str, buttons=(), ok: bool = True, files=()):
    from .quick import Reply
    return Reply(text, files=files, buttons=buttons, ok=ok)


def _pending() -> Path:
    return data_dir() / "folder_pending.json"


def _keep(**what) -> str:
    token = uuid.uuid4().hex[:6]
    _pending().write_text(json.dumps({"id": token, "at": time.time(), **what}, ensure_ascii=False), encoding="utf-8")
    return token


def _taken(token: str) -> dict:
    saved = _read_json(_pending())
    if saved.get("id") != token or time.time() - saved.get("at", 0) > FRESH:
        return {}
    _pending().unlink(missing_ok=True)
    return saved


def _which(found: list[Path], op: dict, ctx):
    shown = found[:8]
    token = _keep(files=[str(p) for p in shown], op=op)
    lines = [f"Có {len(found)} cái khớp, bạn chọn một:", *(f"{i}. {p.name} · {_where(p.parent)}" for i, p in enumerate(shown, 1))]
    return _reply("\n".join(lines) + ("" if ctx.shows_buttons else f"\nGõ `/folder chon {token} <số>`"),
                  [[(f"{i}. {p.name}"[:40], f"/folder chon {token} {i}")] for i, p in enumerate(shown, 1)], ok=False)


# --------------------------------------------------------------------------- doing
def _list(folder: Path, ctx) -> str:
    items = _shown(folder)
    remember(ctx, folder, "listed")
    if not items:
        return f"📂 {_where(folder)} đang trống."
    folders, files = [p for p in items if p.is_dir()], sorted((p for p in items if p.is_file()), key=lambda p: -p.stat().st_mtime)
    lines = [f"📂 {_where(folder)}: {len(items)} mục" + (f" (hiện {SHOW}, file mới trước)" if len(items) > SHOW else "") + "."]
    lines += [f"- 📁 {p.name}" for p in folders[:SHOW]]
    lines += [f"- {p.name} · {_size(p)} · {datetime.fromtimestamp(p.stat().st_mtime):%d/%m}" for p in files[:max(0, SHOW - len(folders))]]
    return "\n".join(lines)


def _newest(ctx) -> str:
    folder = _place("downloads", ctx)
    files = sorted((p for p in _shown(folder) if p.is_file() and p.suffix.casefold() not in {".crdownload", ".part", ".tmp"}), key=lambda p: -p.stat().st_mtime) if folder else []
    if not files:
        return "📂 Downloads chưa có file nào."
    remember(ctx, files[0], "found")
    token = _keep(files=[str(files[0])], op={"do": "send"})
    return _reply(f"📥 Mới nhất trong Downloads: **{files[0].name}** · {_size(files[0])} · {datetime.fromtimestamp(files[0].stat().st_mtime):%H:%M %d/%m}.", [[("📎 Gửi file này", f"/folder chon {token} 1")]])


_BAD_NAME = re.compile(r'[\\/:*?"<>|\x00-\x1f]|^\.|[. ]$|^(?:con|prn|aux|nul|com\d|lpt\d)(?:\.|$)', re.IGNORECASE)


def _make(name: str, place: Path | None, ctx) -> str:
    folder = place or _place("desktop", ctx)
    if folder is None:
        return _reply("Không thấy Desktop của máy.", ok=False)
    if _BAD_NAME.search(name) or len(name) > 120:
        return _reply(f"«{name[:60]}» không đặt làm tên thư mục được (không dùng \\ / : * ? \" < > |).", ok=False)
    target = folder / name
    if target.exists():
        remember(ctx, target, "found")
        return f"📁 «{name}» đã có sẵn trong {_where(folder)}."
    target.mkdir()
    remember(ctx, target, "made")
    return f"📁 Đã tạo thư mục «{name}» trong {_where(folder)}."


def _rename(source: Path, new: str, ctx) -> str:
    if source.is_file() and not (Path(new).suffix and re.fullmatch(r"\.[A-Za-z0-9]{1,5}", Path(new).suffix)):
        new += source.suffix
    if _BAD_NAME.search(new) or len(new) > 160:
        return _reply(f"«{new[:60]}» không đặt làm tên được (không dùng \\ / : * ? \" < > |).", ok=False)
    return _went(source, move_file(source, source.with_name(new)), "✏️ Đã đổi tên", ctx, note=f"«{source.name}» → «{{}}»")


def _went(source: Path, target: Path, icon: str, ctx, note: str = "") -> str:
    remember(ctx, target, "renamed" if note else "moved")
    if source == target:
        return f"«{target.name}» đã đúng như vậy rồi."
    token = _keep(back=[[str(target), str(source)]])
    text = note.format(target.name) if note else f"«{target.name}» sang {_where(target.parent)}"
    return _reply(f"{icon} {text}.", [[("↩ Trả lại như cũ", f"/folder lai {token}")]])


def _move(source: Path, place: Path, copy: bool, ctx) -> str:
    if source.resolve() == place.resolve() or place.resolve().is_relative_to(source.resolve()):
        return _reply("Không thể chuyển một thư mục vào trong chính nó.", ok=False)
    if copy:
        import shutil
        target = free(place / source.name)
        shutil.copytree(source, target) if source.is_dir() else shutil.copy2(source, target)
        remember(ctx, target, "copied")
        return f"📄 Đã chép «{target.name}» sang {_where(place)}; bản gốc vẫn còn."
    if source.parent.resolve() == place.resolve():
        return f"«{source.name}» đang ở {_where(place)} sẵn rồi."
    return _went(source, move_file(source, free(place / source.name)), "📦 Đã chuyển", ctx)


def _ask_trash(found: list[Path], ctx) -> str:
    from .controls import _confirm
    token, first = _keep(trash=[str(p) for p in found]), found[0]
    if len(found) == 1 and first.is_dir():
        inside = [p for p in first.rglob("*") if p.is_file()]
        text = f"🗑 Bỏ thư mục «{first.name}» ({_where(first.parent)}, có {len(inside)} file) vào thùng rác?"
    elif len(found) == 1:
        text = f"🗑 Bỏ «{first.name}» ({_where(first.parent)}, {_size(first)}) vào thùng rác?"
    else:
        text = f"🗑 Bỏ {len(found)} mục trong {_where(first.parent)} vào thùng rác?\n" + "\n".join(f"- {p.name}" for p in found[:15]) + (f"\n… và {len(found) - 15} mục nữa" if len(found) > 15 else "")
    return _confirm(ctx, text + " Lấy lại được trong Thùng rác của Windows.", "Xoá", f"/folder ok {token}")


def _throw(paths: list[Path]) -> str:
    gone, stuck = [], []
    for path in paths:
        try:
            to_bin(path)
            gone.append(path.name)
        except OSError:
            stuck.append(path.name)
    lines = [f"🗑 Đã bỏ {len(gone)} mục vào thùng rác: {', '.join(gone[:10])}{'…' if len(gone) > 10 else ''}." if gone else "",
             f"⚠️ Chưa xoá được (đang mở hoặc không còn ở đó): {', '.join(stuck[:10])}." if stuck else ""]
    return _reply("\n".join(filter(None, lines)), ok=not stuck)


def _read(path: Path, ctx) -> str:
    from .documents import extract_text
    try:
        text = extract_text(path).strip()
    except Exception as exc:
        return _reply(f"Chưa đọc được {path.name}: {exc}", ok=False)
    remember(ctx, path, "read")
    if not text:
        return f"📄 {path.name} không có chữ nào."
    if len(text) <= READ_MOST:
        return f"📄 **{path.name}** ({_where(path.parent)}):\n\n{text}"
    token = _keep(files=[str(path)], op={"do": "send"})
    return _reply(f"📄 **{path.name}** ({_where(path.parent)}), phần đầu:\n\n{text[:READ_FIRST]}\n\n… còn {len(text) - READ_FIRST} ký tự.", [[("📎 Gửi cả file", f"/folder chon {token} 1")]])


def _writable(path: Path) -> bool:
    """A small plain note: nothing with a layout, no code, no settings, and inside the user's own folders."""
    return path.is_file() and path.suffix.casefold() in {".txt", ".md"} and path.stat().st_size <= 4 * READ_MOST and _inside(path)


def _ask_write(path: Path, new: str, ctx, more: bool = False):
    """Shows the new words first; the old ones come back with a button."""
    from .controls import _confirm
    try:
        old = path.read_bytes().decode("utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return _reply(f"{path.name} không phải file chữ thường nên tôi chưa sửa được ở đây.", ok=False)
    if fold(new) != new:                                                 # "… có dấu" says how to write it, it is not part of the words
        new = re.sub(r"\s+(?:có|đầy đủ)\s+dấu$", "", new)
    new = new[:1].upper() + new[1:] if old[:1].isupper() or more else new
    whole = f"{old.rstrip()}\n{new}\n" if more and old.strip() else new
    token = _keep(write=str(path), text=whole, old=old)
    return _confirm(ctx, f"✏️ {'Thêm vào cuối' if more else 'Thay toàn bộ chữ trong'} «{path.name}» ({_where(path.parent)}):\n\n{new[:1500]}\n", "Ghi", f"/folder ok {token}")


def _write(saved: dict, ctx) -> str:
    path = Path(saved["write"])
    if not _writable(path) or path.read_bytes().decode("utf-8-sig", "replace") != saved["old"]:
        return _reply(f"«{path.name}» đã đổi từ lúc tôi hỏi nên tôi chưa ghi. Bạn nói lại giúp tôi.", ok=False)
    path.write_bytes(saved["text"].encode("utf-8"))
    remember(ctx, path, "read")
    token = _keep(write=str(path), text=saved["old"], old=saved["text"])
    return _reply(f"✏️ Đã ghi «{path.name}».", [[("↩ Trả lại như cũ", f"/folder ok {token}")]])


def _do(op: dict, path: Path, ctx) -> str:
    if op["do"] == "send":
        return find_files._send(path, ctx)
    if op["do"] == "rename":
        return _rename(path, op["new"], ctx)
    if op["do"] == "move":
        return _move(path, Path(op["to"]), op.get("copy", False), ctx)
    if op["do"] == "read":
        return _read(path, ctx)
    return _ask_trash([path], ctx)


def _one(found: list[Path], op: dict, ctx):
    return _do(op, found[0], ctx) if len(found) == 1 else _which(found, op, ctx)


# --------------------------------------------------------------------------- understanding
def understand(text: str, ctx):
    """What to run for this sentence, or None. Looks at the disk, changes nothing."""
    said = _Said(text)
    folded = said.folded
    if not folded or len(folded) > 200 or "\n" in (text or "").strip() or _SPLIT_MORE.search(folded):
        return None
    bound = bool((getattr(ctx, "extra", None) or {}).get("bound"))
    if _NEWEST.fullmatch(folded):
        return lambda: _newest(ctx)
    for pattern in _LIST:
        if (found := pattern.fullmatch(folded)) and re.search(r"\b(?:gi|nao|xem|coi|liet ke|bao nhieu)\b", folded) and (place := _place(said.part(found, "place"), ctx)):
            if place == next(iter(find_files.roots().get("Documents", [])), None) and "tai lieu" in folded and not re.search(rf"\b{_FOLDER} tai lieu\b", folded):
                continue                                                 # "trong tài liệu có gì" is about a document
            return lambda place=place: _list(place, ctx)
    if intent.refused(text) or intent.asks_or_tells(text):
        return None
    if found := _MAKE.fullmatch(folded):
        name, place = said.part(found, "name"), _place(said.part(found, "first"), ctx) if found["first"] else None
        if not place:
            name, place = _cut_place(name, ctx)
        if found["first"] and not place or not name and not place or bound and not place or re.match(r"(?:theo|cho|gom|la gi|nhu|chua|de)\b|(?:gi|nao|the nao|sao|o dau)$", fold(name)) or re.search(r"\bcho (?:du an|tung|moi)\b", fold(name)):
            return None
        return lambda: _make(name or "Thư mục mới", place, ctx)
    if (found := _WRITE.fullmatch(folded)) and not bound and (now := last(ctx)) and _writable(now[0]):
        new = said.part(found, "new") or said.part(found, "more")
        return lambda: _ask_write(now[0], new, ctx, more=bool(found["more"]))
    for pattern in _RENAME:
        if not (found := pattern.fullmatch(folded)):
            continue
        parts = found.groupdict()
        what, kind, new = said.part(found, "what"), parts.get("type") or "", said.part(found, "new")
        what, place = _cut_place(what, ctx)
        if not what and not kind:                                        # "sửa lại thành X", right after making or renaming one
            now = last(ctx)
            if now and now[1] == "read" and new and _writable(now[0]):   # what it says, not what it is called
                return lambda: _ask_write(now[0], new, ctx)
            if not now or now[1] not in {"made", "renamed", "moved", "copied"} or len(new.split()) > 8 or bound or not _inside(now[0]):
                return None
            source = now[0]
            return lambda: _rename(source, new, ctx)
        if re.match(rf"(?:{_ALL}|hang loat|moi)\b", fold(what)) or not _named(what, kind):
            return None
        files = _candidates(what, kind, place, ctx)
        return (lambda: _one(files, {"do": "rename", "new": new}, ctx)) if files else None
    if found := _TRASH.fullmatch(folded):
        what, kind = said.part(found, "what"), found["type"] or ""
        what, place = _cut_place(what, ctx)
        many = bool(found["all"]) and kind not in {"thu muc", "folder"}
        if folded.startswith("bo ") and not re.search(r"\bthung rac\b", folded) or not _named(what, kind) and not many:
            return None
        if many and place is None or many and not what and not kind:
            return None
        files = _candidates(f"{kind} {what}".strip() if kind in {"anh", "hinh", "video"} else what, kind, place, ctx, many)
        files = [p for p in files if p.is_file()] if many else files
        if not files:
            return None
        return (lambda: _ask_trash(files, ctx)) if many or len(files) == 1 else (lambda: _which(files, {"do": "trash"}, ctx))
    if found := _MOVE.fullmatch(folded):
        what, kind, to = said.part(found, "what"), found["type"] or "", _place(said.part(found, "place"), ctx)
        what, place = _cut_place(what, ctx)
        if to is None or found["all"] or not _named(what, kind):
            return None
        files = _candidates(what, kind, place, ctx)
        op = {"do": "move", "to": str(to), "copy": found["verb"] in {"copy", "sao chep", "chep"}}
        return (lambda: _one(files, op, ctx)) if files else None
    for pattern in _READ:
        if found := pattern.fullmatch(folded):
            what, place = _cut_place(said.part(found, "what"), ctx)
            if bound and not place or not what:
                return None
            files = [p for p in _candidates(what, "file", place, ctx) if p.suffix.casefold() in TEXTS]
            return (lambda files=files: _one(files, {"do": "read"}, ctx)) if files else None
    if (found := _SEND.fullmatch(folded)) and _REF.fullmatch(found["what"]) and (now := last(ctx)) and now[0].is_file() and re.search(r"\bgui\b", folded):
        return lambda: find_files._send(now[0], ctx)
    return None


def _named(what: str, kind: str) -> bool:
    """The words really point at a file: "nó", a file type before it, or a name with an ending."""
    folded = fold(what).casefold()
    return bool(folded) and (bool(kind) or bool(_REF.fullmatch(folded)) or bool(re.search(r"\.[a-z0-9]{2,5}$", folded)))


USAGE = ("Dùng `/folder` rồi nói việc: `trong downloads có gì` · `tạo thư mục Ảnh Tết ngoài desktop` · `đổi tên file a.pdf thành hợp đồng` · `chuyển file a.pdf vào documents` · "
         "`xoá hết file zip trong downloads` · `đọc file ghi chú.txt`.")


@needs_pin("folder")
def folder_command(arg: str, ctx) -> str:
    arg = " ".join((arg or "").split())
    try:
        if picked := re.fullmatch(r"(chon|ok|lai) ([0-9a-f]{6})(?: (\d+))?", arg):
            saved = _taken(picked[2])
            if picked[1] == "ok" and saved.get("trash"):
                return _throw([Path(p) for p in saved["trash"]])
            if picked[1] == "ok" and saved.get("write"):
                return _write(saved, ctx)
            if picked[1] == "lai" and saved.get("back"):
                for now, before in saved["back"]:
                    back = move_file(Path(now), Path(before))
                remember(ctx, back, "moved")
                return f"↩ Đã trả lại: «{back.name}» ở {_where(back.parent)}."
            if picked[1] == "chon" and saved.get("files") and picked[3] and 0 < int(picked[3]) <= len(saved["files"]):
                return _do(saved["op"], Path(saved["files"][int(picked[3]) - 1]), ctx)
            return "Nút đó đã cũ, bạn nói lại yêu cầu giúp tôi."
        go = understand(arg, ctx)
        return go() if go else _reply(USAGE if not arg else f"Không thấy file hay thư mục nào khớp «{arg[:80]}», hoặc việc này cần `/task`.", ok=False)
    except OSError as exc:
        return _reply(f"Chưa làm được: {getattr(exc, 'strerror', None) or exc}. File có thể đang mở ở chương trình khác.", ok=False)


def natural(text: str, ctx) -> str | None:
    return folder_command(text, ctx) if understand(text, ctx) else None
