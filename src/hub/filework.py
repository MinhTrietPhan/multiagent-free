"""/file: everyday work on files of this computer (0 requests). It never changes or deletes the file it starts from: the
result is a new file next to it, under a name that is free.

    gộp 2 file pdf trong downloads · tách trang 1-3 của hợp đồng.pdf · đổi ảnh bìa sang jpg · giảm dung lượng ảnh này
    đổi ảnh này thành pdf · nén thư mục báo cáo · giải nén tài liệu.zip · cắt video buổi học từ 1:00 đến 2:30
    tách nhạc từ video này · file nào nặng nhất trong ổ D · đặt ảnh này làm hình nền

"này", "vừa gửi": the file last sent to this chat. A name is looked for like /find does (Downloads, Desktop, Documents…);
when several fit, the user picks one. Everything else about files: the Task Agent (/task).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import time
import uuid
import zipfile
from contextvars import ContextVar
from pathlib import Path

from . import cancel, find_files, pc
from .guard import needs_pin
from .privacy import is_secret_path
from .schedules import fold

IMAGES = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif", ".tif", ".tiff"}
VIDEOS = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v"}
SENT_FRESH, MAX_UNZIPPED = 6 * 3600, 20 * 2**30
MEDIA_SECONDS = 900


made: ContextVar[Path | None] = ContextVar("hub_file_made", default=None)        # what the work of this call made, for "nó"


class FileError(RuntimeError):
    """For the user."""


# --------------------------------------------------------------------------- the words
_THIS = r"(?:nay|do|kia|vua gui|vua roi|moi gui|toi (?:vua )?gui)"
_AT = r"(?:(?P<{0}m>\d{{1,3}}):(?P<{0}s>\d{{2}})(?::(?P<{0}x>\d{{2}}))?|(?:phut (?:thu )?)(?P<{0}p>\d{{1,3}})(?: ?(?:giay )?(?P<{0}q>\d{{1,2}}))?|(?:giay (?:thu )?)(?P<{0}g>\d{{1,5}})|(?P<{0}h>\d{{1,5}}) ?(?P<{0}u>s|giay|phut|p))"
_WHAT = r"(?P<what>.+?)"
_OPS: list[tuple[str, re.Pattern]] = [(name, re.compile(pattern)) for name, pattern in [
    ("gop", rf"(?:gop|ghep|noi|hop nhat|merge)(?: (?:lai|het|tat ca|cac|nhung))* (?:(?P<n>\d{{1,2}}) )?(?:cac )?(?:file |tep )?(?P<type>pdf)(?: (?:nay|lai|thanh (?:mot|1)(?: file)?|moi nhat|vua tai))*(?: {_WHAT})?"),
    ("gop", r"(?:gop|ghep|noi|merge) (?:file |tep )?(?P<what>.+?\.pdf.*?)(?: (?:lai|voi nhau|thanh (?:mot|1)(?: file)?))*"),
    ("tach", rf"(?:tach|cat|lay|trich)(?: rieng)?(?: ra)? (?:cac )?trang (?P<a>\d{{1,4}})(?: ?(?:-|den|toi) ?(?P<b>\d{{1,4}}))?(?: (?:cua|trong|tu|o))? {_WHAT}"),
    ("nho", rf"(?:giam|nen|ha)(?: (?:bot|nho))? (?:dung luong|kich thuoc|do nang)?(?: (?:cua|cho))* ?(?P<type>anh|hinh|buc anh|tam anh){{1}}(?: {_WHAT})?|(?:lam|cho) (?P<type2>anh|hinh) (?P<what2>.+?) (?:nhe|nho)(?: (?:lai|hon|di|bot))*"),
    ("nen", rf"(?:nen|zip)(?: lai)? (?P<type>thu muc|folder|file|tep)? ?{_WHAT}(?: (?:lai|thanh (?:file )?zip|thanh rar))*"),
    ("giai", rf"(?:giai nen|unzip|bung)(?: file| tep)? {_WHAT}"),
    ("doi", rf"(?:doi|chuyen|convert)(?: (?:file|tep|dinh dang|duoi))?(?: (?P<type>anh|hinh))?(?: {_WHAT})?(?: (?:sang|thanh|qua))(?: (?:file|dinh dang|duoi|dang))* \.?(?P<to>jpg|jpeg|png|webp|pdf)"),
    ("cat", rf"cat (?:doan )?(?:video|clip|phim)(?: {_WHAT})?(?: tu)? {_AT.format('a')} ?(?:-|den|toi) ?{_AT.format('b')}|cat (?:video|clip|phim)? ?tu {_AT.format('c')} ?(?:-|den|toi) ?{_AT.format('d')} (?:cua |trong )?(?:video |clip )?(?P<what2>.+?)"),
    ("nhac", rf"(?:tach|lay|trich|xuat)(?: rieng)?(?: ra)? (?:nhac|tieng|am thanh|audio|mp3)(?: ra)?(?: (?:tu|cua|trong|khoi))? (?:video|clip|phim|file)(?: {_WHAT})?|(?:doi|chuyen|convert) (?:video|clip|file) (?P<what2>.+?) (?:sang|thanh) (?:mp3|nhac|audio)"),
    ("mo", rf"(?:mo|open) (?:cai )?(?:file|tep|tai lieu|anh|hinh|video|bai)(?: (?:nhac|word|excel|pdf))? {_WHAT}(?: (?:len|ra|tren may(?: tinh)?))*"),
    ("nang", r"(?:(?:xem|tim|liet ke|kiem tra) )?(?:cac |nhung )?(?:file|tep|thu muc|folder|cai)(?: (?:gi|nao))?(?: (?:dang|la))* (?:nang|to|lon|chiem|ton)(?: (?:nhat|nhieu|dung luong|bo nho|cho|o cung|nhieu cho|nhat|may))*(?: (?:trong|o|tren|cua))*(?: (?P<place>.+?))?"),
    ("nen_may", rf"(?:dat|de|lay|cho|dung|doi) (?:anh|hinh) {_WHAT} (?:lam|thanh) (?:hinh nen|anh nen|nen(?: may(?: tinh)?)?|wallpaper)(?: may(?: tinh)?)?"),
]]
_LEAD = re.compile(r"^(?:(?:hay|ban|giup (?:toi|minh)|lam on|cho (?:toi|minh)|ok) )+")
_TAIL = re.compile(r"(?: (?:di|nhe|nha|voi|luon|giup|gium|dum|ho|cho (?:toi|minh)|toi|minh|em|duoc khong))+$")


def read(text: str) -> tuple[str, dict] | None:
    folded = fold(" ".join((text or "").split())).casefold().strip(" .!?\"")
    if not folded or len(folded) > 240 or "\n" in (text or "").strip():
        return None
    for said in dict.fromkeys((_TAIL.sub("", _LEAD.sub("", folded)), folded)):
        for op, pattern in _OPS:
            if found := pattern.fullmatch(said):
                return op, {k: v.strip() for k, v in found.groupdict().items() if v and v.strip()}
    return None


def _moment(parts: dict, key: str) -> float | None:
    """Seconds: "1:20", "phút 2", "phút 1 giây 30", "giây 45", "90 giây"."""
    get = {k[1:]: int(v) if v.isdigit() else v for k, v in parts.items() if k[0] == key and len(k) == 2}
    if "m" in get:
        return get["m"] * 60 + get["s"] if "x" not in get else get["m"] * 3600 + get["s"] * 60 + get["x"]
    if "p" in get:
        return get["p"] * 60 + get.get("q", 0)
    if "g" in get:
        return get["g"]
    return get["h"] * (60 if get["u"] in {"phut", "p"} else 1) if "h" in get else None


# --------------------------------------------------------------------------- which files
def sent(ctx, kinds: set[str]) -> list[Path]:
    """What this chat sent lately, newest first (Telegram and the chat window keep the last few)."""
    from .memory.store import data_dir
    names = ["web"] if ctx.interface == "web" else [str(ctx.chat_id)] if ctx.chat_id else []
    files = [p for name in names for p in (data_dir() / "uploads" / name).glob("*") if p.is_file()]
    fresh = [p for p in files if time.time() - p.stat().st_mtime < SENT_FRESH and (not kinds or p.suffix.casefold() in kinds)]
    return sorted(fresh, key=lambda p: -p.stat().st_mtime)


def _is_this(phrase: str) -> bool:
    return re.fullmatch(rf"(?:(?:cua|cai|file|tep|anh|hinh|video|clip|buc|tam|thu muc|pdf) )*{_THIS}", phrase) is not None


def _path_in(raw: str) -> Path | None:
    """A full path written in the message."""
    found = re.search(r"[\"“']([A-Za-z]:[\\/][^\"”']+|/[^\"”']+)[\"”']|(?<!\w)([A-Za-z]:[\\/][^\s\"]*)", raw)
    path = Path((found[1] or found[2]).strip()) if found else None
    return path if path is not None and path.exists() else None


def _folders(words: list[str], place: str = "") -> list[Path]:
    places, found = find_files.roots(), []
    for root in places.get(place, []) if place else [p for paths in places.values() for p in paths]:
        level = [root]
        for _depth in range(3):
            below = []
            for folder in level:
                try:
                    below += [p for p in folder.iterdir() if p.is_dir() and not p.name.startswith((".", "$")) and p.name.casefold() not in find_files._SKIP]
                except OSError:
                    continue
            found += [p for p in below if all(w in fold(p.name) for w in words)]
            level = below[:400]
    exact = [p for p in found if fold(p.name).split() == words]
    return sorted(set(exact or found), key=lambda p: -p.stat().st_mtime)


def candidates(phrase: str, kinds: set[str], ctx, raw: str = "", folder: bool = False) -> list[Path]:
    if path := _path_in(raw):
        return [path]
    if not phrase or _is_this(phrase):
        return sent(ctx, kinds)[:1]
    plain = re.findall(r"[^\W_]+", phrase)                          # the name as it was said: "tài liệu.zip" is a name, not only filler words
    if folder and (named := _folders(plain)):
        return named
    if not folder and plain and (named := find_files.search(plain, kinds=kinds or None)):
        exact = [p for p in named if fold(p.name).casefold() == phrase or fold(p.stem).casefold() == phrase]
        return exact or named
    wanted = find_files.parse(phrase)
    if folder:
        return _folders(wanted["words"], wanted["place"]) if wanted["words"] else []
    ends = {w for w in wanted["words"] if f".{w}" in kinds}
    words = [w for w in wanted["words"] if w not in ends]
    if not words and not wanted["newest"] and not wanted["place"]:
        return sent(ctx, {f".{w}" for w in ends})[:1] if ends else []
    return find_files.search(words, place=wanted["place"], kinds=({f".{w}" for w in ends} or kinds or None))


def _free(folder: Path, name: str) -> Path:
    stem, ending = Path(name).stem, Path(name).suffix
    target, number = folder / name, 2
    while target.exists():
        target, number = folder / f"{stem} ({number}){ending}", number + 1
    return target


def _beside(source: Path, name: str) -> Path:
    """Where the result goes: next to the source; a file sent to the chat has no place of its own."""
    from .memory.store import data_dir
    folder = source.parent
    if folder.resolve().is_relative_to(data_dir().resolve()) or not os.access(folder, os.W_OK):
        folder = data_dir() / "files"
        folder.mkdir(parents=True, exist_ok=True)
    return _free(folder, name)


# --------------------------------------------------------------------------- the work: (source, parts) → new file
def _pdf():
    try:
        import pypdf
    except ImportError:
        raise FileError('Làm việc với PDF cần pypdf: pip install -e ".[docs]"') from None
    return pypdf


def _open_pdf(path: Path):
    pdf = _pdf()
    try:
        reader = pdf.PdfReader(str(path))
        if reader.is_encrypted and not reader.decrypt(""):
            raise FileError(f"{path.name} có mật khẩu nên tôi không mở được.")
        return reader, len(reader.pages)
    except FileError:
        raise
    except Exception as exc:
        raise FileError(f"Không đọc được {path.name}: file PDF hỏng ({type(exc).__name__}).") from exc


def merge_pdf(sources: list[Path]) -> tuple[Path, str]:
    writer, pages = _pdf().PdfWriter(), 0
    for path in sources:
        reader, count = _open_pdf(path)
        writer.append(reader)
        pages += count
    target = _beside(sources[0], f"{sources[0].stem} (gộp {len(sources)}).pdf")
    with target.open("xb") as file:
        writer.write(file)
    return target, f"{pages} trang, theo thứ tự: " + ", ".join(p.name for p in sources)


def split_pdf(source: Path, first: int, last: int) -> tuple[Path, str]:
    reader, count = _open_pdf(source)
    if not 1 <= first <= last or first > count:
        raise FileError(f"{source.name} có {count} trang, không có trang {first}-{last}.")
    writer, last = _pdf().PdfWriter(), min(last, count)
    for index in range(first - 1, last):
        writer.add_page(reader.pages[index])
    target = _beside(source, f"{source.stem} (trang {first}-{last}).pdf" if last > first else f"{source.stem} (trang {first}).pdf")
    with target.open("xb") as file:
        writer.write(file)
    return target, f"trang {first} tới {last} trong {count} trang"


def _picture(path: Path):
    try:
        from PIL import Image, ImageOps
    except ImportError:
        raise FileError('Làm việc với ảnh cần Pillow: pip install -e ".[images]"') from None
    try:
        with Image.open(path) as image:
            return ImageOps.exif_transpose(image).copy()
    except (OSError, Image.DecompressionBombError) as exc:
        raise FileError(f"Không mở được ảnh {path.name}: {exc}") from None


def _flat(image):
    """JPEG and PDF have no transparency: on white, not on black."""
    from PIL import Image
    if image.mode in {"RGBA", "LA", "PA"} or "transparency" in image.info:
        image = image.convert("RGBA")
        white = Image.new("RGB", image.size, "white")
        white.paste(image, mask=image.getchannel("A"))
        return white
    return image.convert("RGB")


def convert(source: Path, to: str) -> tuple[Path, str]:
    to = "jpg" if to == "jpeg" else to
    image, target = _picture(source), _beside(source, f"{source.stem}.{to}")
    if to == "pdf":
        _flat(image).save(target, "PDF", resolution=150)
    elif to == "jpg":
        _flat(image).save(target, "JPEG", quality=92)
    else:
        (image if image.mode in {"RGB", "RGBA", "L"} else image.convert("RGBA")).save(target)
    return target, f"từ {source.name}"


def shrink(source: Path, side: int = 1920) -> tuple[Path, str]:
    image, before = _flat(_picture(source)), source.stat().st_size
    image.thumbnail((side, side))
    target = _beside(source, f"{source.stem} (nhẹ).jpg")
    image.save(target, "JPEG", quality=80, optimize=True)
    after = target.stat().st_size
    if after >= before:
        target.unlink()
        raise FileError(f"{source.name} đã nhẹ sẵn ({_size(before)}), làm nữa chỉ xấu đi chứ không nhẹ hơn.")
    return target, f"{_size(before)} → {_size(after)}, {image.width}×{image.height}"


def zip_up(source: Path) -> tuple[Path, str]:
    target, count, left = _beside(source, f"{source.name if source.is_dir() else source.stem}.zip"), 0, 0
    files = [source] if source.is_file() else [p for p in source.rglob("*") if p.is_file()]
    if not files:
        raise FileError(f"Thư mục {source.name} đang trống.")
    try:
        with zipfile.ZipFile(target, "x", zipfile.ZIP_DEFLATED, strict_timestamps=False) as archive:
            for path in files:
                cancel.check()
                if is_secret_path(path.name):
                    left += 1
                    continue
                archive.write(path, path.relative_to(source.parent))
                count += 1
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    return target, f"{count} file" + (f", bỏ qua {left} file có tên giống file bí mật" if left else "")


def unzip(source: Path) -> tuple[Path, str]:
    if source.suffix.casefold() != ".zip" or not zipfile.is_zipfile(source):
        raise FileError(f"{source.name} không phải file zip (rar, 7z thì tôi chưa giải nén được).")
    with zipfile.ZipFile(source) as archive:
        members = archive.infolist()
        size = sum(m.file_size for m in members)
        folder = _beside(source, source.stem)
        if any(m.flag_bits & 1 for m in members):
            raise FileError(f"{source.name} có mật khẩu nên tôi không giải nén được.")
        if size > MAX_UNZIPPED or size > shutil.disk_usage(folder.parent).free * 0.9:
            raise FileError(f"{source.name} bung ra tới {_size(size)}, quá lớn nên tôi không giải nén.")
        folder.mkdir()
        for member in members:                                     # extract() keeps every name inside the folder
            cancel.check()
            archive.extract(member, folder)
    return folder, f"{len(members)} mục, {_size(size)}"


def _ffmpeg(*args) -> None:
    from . import process
    tool = shutil.which("ffmpeg")
    if tool is None:
        raise FileError("Việc này cần chương trình ffmpeg, máy chưa có.")
    target = Path(args[-1])
    done = process.run([tool, "-hide_banner", "-loglevel", "error", "-n", *args], target.parent, MEDIA_SECONDS)
    if done.code != 0 or not target.is_file() or not target.stat().st_size:
        target.unlink(missing_ok=True)
        raise FileError("Mất quá 15 phút nên tôi dừng." if done.code is None else f"ffmpeg không làm được: {done.out.strip()[-200:] or 'không rõ lý do'}")


def cut_video(source: Path, start: float, end: float) -> tuple[Path, str]:
    if end <= start:
        raise FileError("Lúc kết thúc phải sau lúc bắt đầu.")
    target = _beside(source, f"{source.stem} (cắt).mp4")
    _ffmpeg("-ss", str(start), "-i", str(source), "-t", str(end - start), "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p", "-c:a", "aac", str(target))
    return target, f"từ {_clock(start)} đến {_clock(end)}"


def take_sound(source: Path) -> tuple[Path, str]:
    target = _beside(source, f"{source.stem}.mp3")
    _ffmpeg("-i", str(source), "-vn", "-c:a", "libmp3lame", "-q:a", "2", str(target))
    return target, f"từ {source.name}"


def _clock(seconds: float) -> str:
    return f"{int(seconds) // 60}:{int(seconds) % 60:02d}"


def _size(size: float) -> str:
    return f"{size / 2**30:.1f} GB" if size >= 2**30 else f"{size / 2**20:.1f} MB" if size >= 2**20 else f"{max(1, round(size / 1024))} KB"


# --------------------------------------------------------------------------- what takes the space
def heaviest(root: Path, seconds: float = 45, top: int = 8) -> tuple[list, list, bool]:
    """([(bytes, file)], [(bytes, folder right below root)], whether everything was seen)"""
    end, files, below, whole = time.monotonic() + seconds, [], {}, True
    stack = [(root, None)]
    while stack:
        cancel.check()
        folder, branch = stack.pop()
        if time.monotonic() > end:
            whole = False
            break
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if not entry.is_junction() if hasattr(entry, "is_junction") else True:
                                stack.append((Path(entry.path), branch or entry.name))
                        elif entry.is_file(follow_symlinks=False):
                            size = entry.stat(follow_symlinks=False).st_size
                            below[branch] = below.get(branch, 0) + size
                            if len(files) < top or size > files[-1][0]:
                                files = sorted([*files, (size, Path(entry.path))], key=lambda f: -f[0])[:top]
                    except OSError:
                        continue
        except OSError:
            continue
    folders = sorted(((size, root / name) for name, size in below.items() if name), key=lambda f: -f[0])[:top]
    return files, folders, whole


def _place(name: str) -> Path:
    folded = re.sub(r"^(?:(?:o|dia|thu muc|folder|muc) )+(?=\S)", "", fold(name or "").strip()).strip(" :\\")
    if re.fullmatch(r"[a-z]", folded) and os.name == "nt":
        if Path(f"{folded.upper()}:\\").exists():
            return Path(f"{folded.upper()}:\\")
        raise FileError(f"Máy không có ổ {folded.upper()}.")
    known = {fold(k): v[0] for k, v in find_files.roots().items()}
    if folded in known or folded in find_files._PLACES:
        return known.get(folded) or known.get(fold(find_files._PLACES[folded])) or Path.home()
    if not folded or folded in {"may", "may tinh", "may toi", "o cung"}:
        return Path.home()
    if found := _folders(folded.split()):
        return found[0]
    raise FileError(f"Không thấy thư mục «{name}».")


def _heavy(parts: dict, raw: str) -> str:
    from .progress import report
    root = _path_in(raw) or _place(parts.get("place", ""))
    report(f"Đang đo {root}…")
    files, folders, whole = heaviest(root)
    lines = [f"💾 Nặng nhất trong `{root}`" + ("" if whole else " (mới xem được một phần, ổ quá nhiều file)") + ":"]
    lines += ["", "Thư mục:", *(f"- {_size(s)} · {p.name}" for s, p in folders)] if folders else []
    lines += ["", "File:", *(f"- {_size(s)} · {p}" for s, p in files)] if files else []
    return "\n".join(lines) if files else f"Thư mục `{root}` đang trống."


# --------------------------------------------------------------------------- one request
OPENABLE = {".pdf", ".doc", ".docx", ".xls", ".xlsx", ".csv", ".ppt", ".pptx", ".txt", ".md", ".mp3", ".wav", ".m4a", ".flac", *IMAGES, *VIDEOS}          # never a program
_KIND = {"mo": OPENABLE, "tach": {".pdf"}, "gop": {".pdf"}, "nho": IMAGES, "doi": IMAGES, "nen_may": IMAGES, "cat": VIDEOS, "nhac": VIDEOS, "giai": {".zip"}, "nen": set()}
_ICON = {"gop": "📄 Đã gộp", "tach": "📄 Đã tách", "nho": "🖼 Đã giảm dung lượng ảnh", "doi": "🖼 Đã đổi", "nen": "🗜 Đã nén", "giai": "📂 Đã giải nén", "cat": "🎬 Đã cắt",
         "nhac": "🎵 Đã tách tiếng"}


def _work(op: str, parts: dict, source: Path) -> str:
    if is_secret_path(source.name):
        raise FileError(f"Từ chối làm với {source.name}: tên file giống file bí mật.")
    if op == "nen_may":
        return _wallpaper(source)
    if op == "mo":
        return _open(source)
    if op == "tach":
        done = split_pdf(source, int(parts["a"]), int(parts.get("b") or parts["a"]))
    elif op == "doi":
        done = convert(source, parts["to"])
    elif op == "cat":
        first = "a" if _moment(parts, "a") is not None else "c"
        done = cut_video(source, _moment(parts, first), _moment(parts, "b" if first == "a" else "d"))
    else:
        done = {"nho": shrink, "nen": zip_up, "giai": unzip, "nhac": take_sound}[op](source)
    return _made(op, *done)


def _made(op: str, target: Path, note: str) -> str:
    from .quick import Reply
    made.set(target)
    small = target.is_file() and target.stat().st_size <= find_files.MAX_SEND
    size = f" · {_size(target.stat().st_size)}" if target.is_file() else ""
    return Reply(f"{_ICON[op]}: **{target.name}**{size} ({note}).\nỞ: `{target.parent}`", files=[target] if small else [])


def _open(source: Path) -> str:
    if not pc.enabled() or not hasattr(os, "startfile"):
        raise FileError("Mở file mới hỗ trợ Windows.")
    os.startfile(str(source))
    return f"📂 Đã gọi mở {source.name} trên máy tính.\nỞ: `{source.parent}`"


def _wallpaper(source: Path) -> str:
    from . import machine
    if not pc.enabled() or not machine.supported():
        raise FileError("Đổi hình nền mới hỗ trợ Windows.")
    from .memory.store import data_dir
    kept = data_dir() / "wallpaper.jpg"                             # Windows reads it again later, an uploaded file is cleared
    _flat(_picture(source)).save(kept, "JPEG", quality=95)
    machine.wallpaper(kept)
    return f"🖼 Đã đặt {source.name} làm hình nền."


def _pending() -> Path:
    from .memory.store import data_dir
    return data_dir() / "file_pending.json"


def _ask_which(op: str, parts: dict, found: list[Path], ctx):
    from .quick import Reply
    token, shown = uuid.uuid4().hex[:6], found[:8]
    _pending().write_text(json.dumps({"id": token, "op": op, "parts": parts, "files": [str(p) for p in shown]}, ensure_ascii=False), encoding="utf-8")
    lines = [f"Có {len(found)} cái khớp, bạn chọn một:", *(f"{i}. {p.name} · {p.parent}" for i, p in enumerate(shown, 1))]
    if not ctx.shows_buttons:
        lines.append(f"Gõ `/file lam <số> {token}`")
    return Reply("\n".join(lines), buttons=[[(f"{i}. {p.name}"[:40], f"/file lam {i} {token}")] for i, p in enumerate(shown, 1)], ok=False)


def _several(parts: dict, ctx, raw: str) -> list[Path]:
    """The PDFs to join: named one by one, or the N newest of a place, or everything sent to the chat."""
    phrase = parts.get("what", "")
    if names := re.findall(r"[^\s,\"][^,\"]*?\.pdf", phrase):
        names = [re.sub(r"^(?:va|voi|file|tep) ", "", n.strip()) for n in names]
        if len(names) >= 2:
            found = [(name, candidates(name, {".pdf"}, ctx)) for name in names]
            if missing := [name for name, paths in found if not paths]:
                raise FileError(f"Không thấy file {', '.join(missing)}.")
            return [paths[0] for _name, paths in found]
    count = int(parts.get("n") or 0)
    wanted = find_files.parse(phrase)
    pool = find_files.search(wanted["words"], place=wanted["place"], kinds={".pdf"}) if wanted["place"] or wanted["words"] else sent(ctx, {".pdf"})
    if not count and len(pool) > 2 and (wanted["place"] or not pool):
        raise FileError(f"Có {len(pool)} file PDF ở đó. Nói rõ giúp tôi, ví dụ «gộp 2 file pdf mới nhất trong downloads» hoặc «gộp a.pdf và b.pdf».")
    chosen = sorted(pool[:count or len(pool)], key=lambda p: p.stat().st_mtime)       # the order they arrived in
    if len(chosen) < max(2, count):
        raise FileError(f"Mới tìm thấy {len(chosen)} file PDF, cần ít nhất {max(2, count)}. Ví dụ: «gộp a.pdf và b.pdf», hoặc «gộp 2 file pdf trong downloads».")
    return chosen


def do(op: str, parts: dict, ctx, raw: str = ""):
    from .quick import Reply
    try:
        if op == "nang":
            return _heavy(parts, raw)
        if op == "gop":
            return _made(op, *merge_pdf(_several(parts, ctx, raw)))
        phrase = parts.get("what") or parts.get("what2") or ""
        folder = op == "nen" and parts.get("type") in {"thu muc", "folder"}
        found = candidates(phrase, _KIND[op], ctx, raw, folder)
        if not found and op == "nen" and not folder:
            found = candidates(phrase, set(), ctx, raw, True)
        if not found:
            hint = " Bạn gửi file vào đây trước, hoặc nói tên file." if not phrase or _is_this(phrase) else ""
            return Reply(f"Không thấy file nào khớp «{phrase or 'file bạn nói'}».{hint}", ok=False)
        if len(found) > 1 and not find_files.parse(phrase)["newest"]:
            return _ask_which(op, parts, found, ctx)
        return _work(op, parts, found[0])
    except FileError as exc:
        return Reply(str(exc), ok=False)
    except (OSError, zipfile.BadZipFile) as exc:
        return Reply(f"Chưa làm được: {getattr(exc, 'strerror', None) or exc}.", ok=False)


USAGE = ("Dùng `/file` rồi nói việc: `gộp 2 file pdf trong downloads` · `tách trang 1-3 của hợp đồng.pdf` · `đổi ảnh này sang jpg` · `giảm dung lượng ảnh này` · "
         "`nén thư mục báo cáo` · `giải nén tài liệu.zip` · `cắt video này từ 1:00 đến 2:30` · `tách nhạc từ video này` · `file nào nặng nhất trong ổ D`. Việc khác về file: `/task <việc>`.")


@needs_pin("file")
def file_command(arg: str, ctx) -> str:
    from .folders import remember
    made.set(None)
    reply = _file(arg, ctx)
    if path := made.get():
        remember(ctx, path, "made")
    return reply


def _file(arg: str, ctx) -> str:
    arg = (arg or "").strip()
    if picked := re.fullmatch(r"lam (\d+) ([0-9a-f]{6})", arg):
        try:
            saved = json.loads(_pending().read_text(encoding="utf-8"))
            source = Path(saved["files"][int(picked[1]) - 1])
            if saved["id"] != picked[2] or not source.exists():
                raise ValueError
        except (OSError, ValueError, KeyError, IndexError):
            return "Danh sách đó đã cũ, bạn nói lại yêu cầu giúp tôi."
        try:
            return _work(saved["op"], saved["parts"], source)
        except (FileError, OSError, zipfile.BadZipFile) as exc:
            from .quick import Reply
            return Reply(f"Chưa làm được: {exc}", ok=False)
    wish = read(arg)
    return do(*wish, ctx, arg) if wish else USAGE


def natural(text: str, ctx) -> str | None:
    """A sentence that is wholly one of these. In a project "nén", "đổi … sang" may be about its code: only with a file that is there."""
    from . import intent
    wish = read(text)
    if wish is None or intent.refused(text) or intent.asks_or_tells(text) and wish[0] != "nang":
        return None
    op, parts = wish
    phrase = parts.get("what") or parts.get("what2") or ""
    if op == "nen" and not parts.get("type") and not _path_in(text) and not re.search(r"\.\w{2,4}\b|zip", phrase + " " + fold(text)):
        return None                                                 # "nén lại" what?
    if op == "gop" and (ctx.extra or {}).get("bound") and not find_files.parse(phrase)["place"]:
        return None
    if op not in {"gop", "nang"} and not _is_this(phrase) and phrase and not candidates(phrase, _KIND[op], ctx, text, op == "nen"):
        if op != "nen" or not candidates(phrase, set(), ctx, text):
            return None                                             # no such file: an agent may understand it better
    return file_command(text, ctx)


def for_upload(caption: str, path: Path, ctx) -> str | None:
    """What a file was sent for: "giảm dung lượng ảnh này" under a photo is work, not a question about it."""
    wish = read(caption)
    if wish is None or wish[0] in {"nang", "gop", "mo"}:
        return None
    phrase = wish[1].get("what") or wish[1].get("what2") or ""
    fits = not _KIND[wish[0]] or path.suffix.casefold() in _KIND[wish[0]]
    return do(*wish, ctx, f'"{path}"') if fits and (not phrase or _is_this(phrase)) else None
