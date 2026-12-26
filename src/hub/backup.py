"""A copy of what the user would miss: reminders, memory, skills, chat history (0 requests).

    /backup                     make one now · "sao lưu dữ liệu hub"
    /backup xem                 the copies there are
    /backup gửi                 send the newest one to this chat (a copy outside this computer)
    /backup khôi phục [số]      show what a copy holds; the data changes only after the button

One zip a week is made by itself (``hub.background``) in HUB_BACKUP_DIR, or ``AgentHubBackup`` on another drive letter.
Old copies are never deleted. Only the files in ``KEEP`` are copied: ``.env``, API keys, mcp.json (may hold tokens) and
browser profiles (hold logins) never are. Before a restore the present data is copied first.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import tempfile
import zipfile
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path, PurePosixPath

from .guard import needs_pin
from .memory.store import data_dir
from .schedules import _FileLock, fold

# expenses.csv, notes.jsonl, watches.json: features that are gone; what they left is still the user's
KEEP = ("hub.sqlite3", "telegram_sessions.sqlite3", "user_memory.md", "memory_suggestions.json", "workspaces.json", "schedules.json",
        "reminders.json", "expenses.csv", "notes.jsonl", "watches.json", "script_jobs.json", "brief.json", "alerts.json", "voice_mode.json",
        "model_choice.json", "code-agent.json", "web_saved.json", "plugins.json", "learned.json")
KEEP_FOLDERS = ("skills", "skills_away", "exports", "code-agent/plans", "project_notes")
EVERY = timedelta(days=7)
NAME = re.compile(r"agent-hub-(\d{8}-\d{6})(-truoc-khoi-phuc)?\.zip")
MAX_FILE, MAX_SEND = 200 * 2**20, 49 * 2**20              # MAX_FILE: in the folders; the hub's own files may be larger
PIECE = 2**20
OFF = {"off", "0", "false", "no", "tat"}


class BackupError(RuntimeError):
    pass


def folder() -> Path | None:
    """Where copies go; None = turned off."""
    chosen = os.getenv("HUB_BACKUP_DIR", "").strip()
    if chosen.casefold() in OFF:
        return None
    if chosen:
        return Path(chosen).expanduser()
    if os.name == "nt":
        from .status import fixed_drives
        mine = data_dir().resolve().drive.casefold()
        other = next((name for name, free, _total in fixed_drives() if name.casefold() != mine and free > 1), None)
        if other:
            return Path(f"{other}\\AgentHubBackup")
    return Path.home() / "AgentHubBackup"


def copies(where: Path | None = None) -> list[Path]:
    """Newest first."""
    where = where or folder()
    try:
        return sorted((p for p in where.iterdir() if NAME.fullmatch(p.name)), key=lambda p: p.name, reverse=True) if where else []
    except OSError:
        return []


def _wanted(root: Path) -> list[tuple[str, Path]]:
    found = [(name, root / name) for name in KEEP if (root / name).is_file()]
    for name in KEEP_FOLDERS:
        for path in sorted((root / name).rglob("*")):
            if path.is_file() and not path.is_symlink() and path.stat().st_size <= MAX_FILE:
                found.append((path.relative_to(root).as_posix(), path))
    return found


def _copy_database(source: Path, target: Path) -> None:
    """SQLite's own copy: right also while the bot is writing."""
    with closing(sqlite3.connect(source, timeout=20)) as src, closing(sqlite3.connect(target, timeout=20)) as dst:
        src.backup(dst)


def create(now: datetime | None = None, where: Path | None = None, label: str = "") -> Path:
    now, where = now or datetime.now(), where or folder()
    if where is None:
        raise BackupError("sao lưu đang tắt (HUB_BACKUP_DIR=off)")
    root = data_dir()
    if where.resolve().is_relative_to(root.resolve()):
        raise BackupError("HUB_BACKUP_DIR đang nằm trong chính thư mục dữ liệu của hub")
    files = _wanted(root)
    if not files:
        raise BackupError("chưa có dữ liệu nào để sao lưu")
    target = where / f"agent-hub-{now:%Y%m%d-%H%M%S}{label}.zip"
    partial = target.with_suffix(".part")
    try:
        where.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="hub-backup-") as scratch, \
                zipfile.ZipFile(partial, "w", zipfile.ZIP_DEFLATED) as out:
            sums = {}
            for name, path in files:
                if path.suffix == ".sqlite3":
                    _copy_database(path, Path(scratch, path.name))
                    path = Path(scratch, path.name)
                with path.open("rb") as source, out.open(name, "w", force_zip64=True) as target_file:
                    sums[name] = _pour(source, target_file)
            out.writestr("manifest.json", json.dumps({"made": now.isoformat(timespec="seconds"), "files": sums}, indent=1))
        _check(partial)                                             # a copy that cannot be read back is not a copy
        partial.replace(target)
    except (OSError, sqlite3.Error, zipfile.BadZipFile, BackupError) as exc:
        try:
            partial.unlink(missing_ok=True)
        except OSError:                     # Linux: "not a directory" when the backup folder is a file
            pass
        if isinstance(exc, BackupError):
            raise
        raise BackupError(f"không ghi được vào {where} ({type(exc).__name__})") from exc
    return target


def _allowed(name: str) -> bool:
    path = PurePosixPath(name)
    if path.is_absolute() or ".." in path.parts or "\\" in name or ":" in name:
        return False
    return name in KEEP or any(name.startswith(f"{f}/") for f in KEEP_FOLDERS)


def _pour(source, target=None) -> str:
    """Copy piece by piece (a chat history may be larger than what is free in memory); its checksum."""
    digest = hashlib.sha256()
    while piece := source.read(PIECE):
        digest.update(piece)
        if target is not None:
            target.write(piece)
    return digest.hexdigest()


def _check(path: Path) -> list[str]:
    """The files of a copy, each checked against its manifest; raises when one is damaged or is not ours."""
    with zipfile.ZipFile(path) as archive:
        try:
            sums = json.loads(archive.read("manifest.json"))["files"]
            out = []
            for name, expected in sums.items():
                if not _allowed(name) or name not in KEEP and archive.getinfo(name).file_size > MAX_FILE:
                    raise BackupError(f"{path.name} có file lạ: {name[:80]}")
                with archive.open(name) as source:
                    if _pour(source) != expected:
                        raise BackupError(f"{path.name} bị hỏng ở {name}")
                out.append(name)
        except (KeyError, ValueError, TypeError, AttributeError) as exc:
            raise BackupError(f"{path.name} không phải bản sao lưu của hub") from exc
    return out


def _take_out(archive: zipfile.ZipFile, name: str, target: Path) -> None:
    with archive.open(name) as source, target.open("wb") as out:
        shutil.copyfileobj(source, out, PIECE)


def restore(path: Path, now: datetime | None = None) -> tuple[int, Path | None]:
    """Put the files of a copy back; files it does not hold stay. Returns (files, copy of the data before)."""
    try:
        files = _check(path)
    except (OSError, zipfile.BadZipFile) as exc:
        raise BackupError(f"không đọc được {path.name} ({type(exc).__name__})") from exc
    root = data_dir()
    before = create(now, label="-truoc-khoi-phuc") if _wanted(root) else None
    done = 0
    try:
        with tempfile.TemporaryDirectory(prefix="hub-restore-") as scratch, zipfile.ZipFile(path) as archive:
            for name in files:
                target = root / name
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.suffix == ".sqlite3":
                    _take_out(archive, name, Path(scratch, target.name))
                    _copy_database(Path(scratch, target.name), target)   # into the open database, not over its file
                else:
                    tmp = target.with_name(target.name + ".restore")
                    _take_out(archive, name, tmp)
                    tmp.replace(target)
                done += 1
    except (OSError, sqlite3.Error, zipfile.BadZipFile) as exc:
        raise BackupError(f"dừng giữa chừng ({type(exc).__name__}), mới trả lại {done}/{len(files)} file. "
                          f"Dữ liệu trước đó còn trong {before}") from exc
    return done, before


# ----------------------------------------------------------------------------- once a week
def _note_path() -> Path:
    return data_dir() / "backup_state.json"


def due(now: datetime | None = None) -> list[str]:
    """Make the weekly copy when it is time; only trouble is worth a message (once a day)."""
    now, where = now or datetime.now(), folder()
    if where is None:
        return []
    with _FileLock(data_dir() / "backup.lock"):                     # the bot and VS Code must not both make one
        try:
            state = json.loads(_note_path().read_text(encoding="utf-8"))
            tried, made = (datetime.fromisoformat(state[k]) if state.get(k) else None for k in ("tried", "made"))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            tried = made = None
        if made and timedelta(0) <= now - made < EVERY or tried and timedelta(0) <= now - tried < timedelta(days=1):
            return []
        if not _wanted(data_dir()):
            return []
        state = {"tried": now.isoformat(), "made": made.isoformat() if made else ""}
        _note_path().write_text(json.dumps(state), encoding="utf-8")
    try:
        create(now, where)
    except BackupError as exc:
        return [f"💾 Chưa sao lưu được dữ liệu hub: {exc}. Đổi nơi lưu bằng `HUB_BACKUP_DIR`, thử lại bằng /backup."]
    _note_path().write_text(json.dumps({**state, "made": now.isoformat()}), encoding="utf-8")
    return []


# ----------------------------------------------------------------------------- /backup
def _size(path: Path) -> str:
    size = path.stat().st_size
    return f"{size / 2**20:.1f} MB" if size >= 2**20 else f"{max(1, size // 1024)} KB"


def _when(path: Path) -> str:
    found = NAME.fullmatch(path.name)
    return f"{datetime.strptime(found[1], '%Y%m%d-%H%M%S'):%d/%m/%Y %H:%M}" + (" (trước khi khôi phục)" if found[2] else "")


def same_disk_note(where: Path) -> str:
    """Said until the user picks a place: another drive letter is often the same physical disk."""
    if os.getenv("HUB_BACKUP_DIR", "").strip():
        return ""
    return (f"\n⚠ {where} vẫn nằm trong máy này: nếu hỏng ổ cứng thì có thể mất cả hai. Nên giữ thêm một bản ở ngoài: "
            "`/backup gửi`, hoặc đặt `HUB_BACKUP_DIR` là thư mục OneDrive, Google Drive hay USB.")


def _list(found: list[Path], where: Path) -> str:
    from .quick import Reply
    if not found:
        return f"Chưa có bản sao lưu nào trong {where}. Gõ /backup để tạo."
    lines = [f"{i}. {_when(p)} · {_size(p)}" for i, p in enumerate(found[:15], 1)]
    more = f"\n… và {len(found) - 15} bản cũ hơn" if len(found) > 15 else ""
    return Reply(f"💾 **Bản sao lưu** trong {where}\n" + "\n".join(lines) + more + "\n\nKhôi phục: `/backup khôi phục <số>`",
                 buttons=[[("Tạo bản mới", "/backup"), ("Gửi bản mới nhất", "/backup gửi")]])


def _ask_restore(path: Path) -> str:
    from .quick import Reply
    names = _check(path)
    folders = sorted({n.split("/")[0] for n in names if "/" in n})
    what = [n for n in names if "/" not in n] + [f"{f}/ ({sum(n.startswith(f + '/') for n in names)} file)" for f in folders]
    return Reply(f"♻️ Khôi phục bản **{_when(path)}**?\nSẽ ghi đè: {', '.join(what)}.\n"
                 "Những gì ghi thêm sau ngày đó sẽ không còn trong hub, nhưng dữ liệu hiện tại được sao lưu trước nên quay lại được.",
                 buttons=[[("Khôi phục", f"/backup dong-y {NAME.fullmatch(path.name)[1]}{'-t' if '-truoc' in path.name else ''}"),
                           ("Thôi", "/backup xem")]])


@needs_pin("backup")
def backup_command(arg: str, _ctx, now: datetime | None = None) -> str:
    from .quick import Reply
    folded, where = fold(" ".join((arg or "").split())), folder()
    if where is None:
        return "Sao lưu đang tắt (`HUB_BACKUP_DIR=off`)."
    found = copies(where)
    try:
        if not folded:
            made = create(now, where)
            _note_path().write_text(json.dumps({"tried": "", "made": (now or datetime.now()).isoformat()}), encoding="utf-8")
            return Reply(f"💾 Đã sao lưu dữ liệu hub: {made} ({_size(made)}). Mỗi tuần hub tự tạo một bản."
                         + same_disk_note(where) + "\nKhông gồm `.env` và các khoá: hãy tự giữ riêng.",
                         buttons=[[("Gửi bản này về đây", "/backup gửi"), ("Xem các bản", "/backup xem")]])
        if folded in {"xem", "list", "danh sach"}:
            return _list(found, where)
        if folded in {"gui", "send"}:
            if not found:
                return _list(found, where)
            if found[0].stat().st_size > MAX_SEND:
                return f"Bản mới nhất nặng {_size(found[0])}, quá giới hạn 49 MB của bot Telegram.\n{found[0]}"
            return Reply(f"💾 Bản {_when(found[0])}. File này có ghi chú, chi tiêu và lịch sử chat của bạn: đừng chuyển tiếp cho ai.",
                         files=[found[0]])
        if sure := re.fullmatch(r"dong-y (\d{8}-\d{6})(-t)?", folded):
            path = where / f"agent-hub-{sure[1]}{'-truoc-khoi-phuc' if sure[2] else ''}.zip"
            count, before = restore(path, now)
            return (f"♻️ Đã khôi phục {count} file từ bản {_when(path)}."
                    + (f"\nDữ liệu trước khi khôi phục: {before}" if before else "")
                    + "\nKhởi động lại bot (`hub telegram restart`) và VS Code để mọi nơi dùng dữ liệu này.")
        if pick := re.fullmatch(r"(?:khoi phuc|phuc hoi|restore)(?: (?:ban )?(?:so )?(\d{1,3}))?", folded):
            if not pick[1]:
                return _list(found, where)
            if not 1 <= int(pick[1]) <= len(found):
                return "Không có bản sao lưu số này. Xem: /backup xem"
            return _ask_restore(found[int(pick[1]) - 1])
    except (BackupError, OSError, zipfile.BadZipFile) as exc:
        return Reply(f"💾 Không làm được: {exc}.", ok=False)
    return "`/backup` tạo bản mới · `/backup xem` · `/backup gửi` · `/backup khôi phục <số>`"


_ASK = re.compile(r"(?:hay |giup toi )?(?:sao luu|backup)(?: (?:lai|giup toi))?(?: (?:toan bo|tat ca))?"
                  r"(?: (?:du lieu|data)(?: (?:cua )?(?:agent )?hub)?| (?:agent )?hub)(?: (?:di|nhe|nha|ngay|cho toi|giup toi))?")


def natural(text: str, ctx) -> str | None:
    return backup_command("", ctx) if _ASK.fullmatch(fold(" ".join((text or "").split())).strip(" .!?")) else None
