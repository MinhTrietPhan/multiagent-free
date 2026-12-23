"""/undo: roll back one Code Agent change from its backup. Pure Python, no LLM call.

Every apply writes ``<HUB_DATA_DIR>/code-agent/backups/<time>/`` with copies of the modified files and
a manifest (project root, request, and the hash of every file right after the change). Undo:

* restores modified files from the copies and deletes the files the change created;
* refuses when a file was edited again after the change (``force`` overrides), so a later edit
  is never lost by accident;
* first saves the current state to ``.hub-before-undo/`` inside the same backup, so even an undo
  can be reverted by hand.

Changes must be undone newest first: undoing an older one while a newer one touched the same file
shows up as a conflict.

A patch you approved and the fixes the agent then applied without asking (lint --fix, repairs inside
the same files) share a ``group`` in their manifests: undoing any of them undoes the whole chain,
newest first.
"""
from __future__ import annotations

import json
import shutil
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from ...memory.store import data_dir
from .security import PathDenied, check_write, in_workspace
from .tools import MANIFEST, _atomic_write, _sha256, remove_empty_dirs

BEFORE_UNDO = ".hub-before-undo"
_INTERNAL = {MANIFEST, BEFORE_UNDO}


def backups_root() -> Path:
    return data_dir() / "code-agent" / "backups"


@dataclass
class Backup:
    id: str
    path: Path
    root: str = ""
    created: str = ""
    note: str = ""
    changes: list[dict] = field(default_factory=list)
    undone: str = ""
    manifest: bool = True
    created_dirs: list[str] = field(default_factory=list)
    group: str = ""


def _same_dir(a: str | Path, b: str | Path) -> bool:
    try:
        return Path(a).resolve() == Path(b).resolve()
    except OSError:
        return str(a).casefold() == str(b).casefold()


def load_backup(path: Path) -> Backup:
    manifest = path / MANIFEST
    if manifest.is_file():
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = None
        if isinstance(data, dict):
            return Backup(id=path.name, path=path, root=str(data.get("root") or ""),
                          created=str(data.get("created") or ""), note=str(data.get("note") or ""),
                          changes=[c for c in data.get("changes") or [] if isinstance(c, dict) and c.get("path")],
                          undone=str(data.get("undone_at") or ""),
                          created_dirs=[str(d) for d in data.get("created_dirs") or [] if isinstance(d, str)],
                          group=str(data.get("group") or ""))
    # Backups made before manifests existed: list them, but they cannot be undone automatically.
    files = sorted(p.relative_to(path).as_posix() for p in path.rglob("*")
                   if p.is_file() and not (set(p.relative_to(path).parts) & _INTERNAL))
    return Backup(id=path.name, path=path, changes=[{"path": f, "action": "modify"} for f in files], manifest=False)


def list_backups(root: str | Path | None = None, base: Path | None = None, limit: int = 10) -> list[Backup]:
    base = Path(base) if base else backups_root()
    if not base.is_dir():
        return []
    items = [load_backup(p) for p in sorted((p for p in base.iterdir() if p.is_dir()), key=lambda p: p.name, reverse=True)]
    if root:
        items = [b for b in items if b.root and _same_dir(b.root, root)]
    return items[:limit]


def find_backup(backup_id: str, base: Path | None = None) -> Backup | None:
    backup_id = backup_id.strip()
    if not backup_id:
        return None
    matches = [b for b in list_backups(base=base, limit=10_000) if b.id == backup_id or b.id.startswith(backup_id)]
    exact = [b for b in matches if b.id == backup_id]
    return (exact or matches)[0] if len(exact or matches) == 1 else None


def chain(backup: Backup) -> list[Backup]:
    """The approved patch and its automatic repairs (same group, same project), newest first."""
    if not backup.manifest or not backup.group:
        return [backup]
    members = [b for b in list_backups(base=backup.path.parent, limit=10_000)
               if b.manifest and b.group == backup.group and _same_dir(b.root, backup.root)]
    return members or [backup]


def conflicts(backup: Backup, skip: set[str] | None = None) -> list[str]:
    """Files whose current content is not what this change wrote (`skip`: files a newer change of the
    same chain wrote afterwards, checked against that change instead)."""
    root = Path(backup.root)
    found: list[str] = []
    for change in backup.changes:
        if skip and change["path"] in skip:
            continue
        target = root / change["path"]
        expected = change.get("after_sha256")
        if not target.is_file():
            if change.get("action") == "modify":
                found.append(f"{change['path']}: file đã bị xoá sau lần sửa này")
            continue           # a created file that is already gone: nothing to remove
        if expected and _sha256(target) != expected:
            found.append(f"{change['path']}: đã bị sửa sau lần này (hoàn tác sẽ ghi đè thay đổi đó)")
    return found


@dataclass
class UndoResult:
    ok: bool
    message: str
    restored: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)


def chain_conflicts(members: list[Backup]) -> list[str]:
    found: list[str] = []
    newer: set[str] = set()
    for member in members:                               # newest first
        found += conflicts(member, newer)
        newer |= {c["path"] for c in member.changes}
    return found


def undo(backup: Backup, force: bool = False) -> UndoResult:
    """Undo one change, or the whole chain it belongs to (newest first)."""
    if backup.undone or not backup.manifest:
        return _undo_one(backup, force)
    members = [b for b in chain(backup) if not b.undone]
    if len(members) <= 1:
        return _undo_one(backup, force)
    problems = chain_conflicts(members)
    if problems and not force:
        return UndoResult(False, "Không hoàn tác vì có xung đột:\n" + "\n".join(f"- {p}" for p in problems)
                          + f"\nGõ /undo force {backup.id} để vẫn hoàn tác (bản hiện tại vẫn được lưu lại).")
    total = UndoResult(True, "")
    for member in members:
        one = _undo_one(member, force=True)            # conflicts inside the chain were checked above
        total.restored += [p for p in one.restored if p not in total.restored]
        total.removed += [p for p in one.removed if p not in total.removed]
        if not one.ok:
            return UndoResult(False, f"Hoàn tác dừng ở lần sửa {member.id}: {one.message}", total.restored,
                              total.removed)
    parts = []
    if total.restored:
        parts.append("khôi phục " + ", ".join(total.restored))
    if total.removed:
        parts.append("xoá file đã tạo " + ", ".join(total.removed))
    total.message = (f"Đã hoàn tác cả đợt {len(members)} lần sửa (patch bạn duyệt và các lần tự sửa lỗi): "
                     + "; ".join(parts or ["không còn gì để đổi"]) + ".")
    return total


def _put_back(targets: list[tuple[dict, Path]], saved: Path) -> bool:
    """An undo that stopped half way is taken back: every file as it was before it. False: not even that worked."""
    ok = True
    for change, target in targets:
        before = saved / change["path"]
        try:
            if before.is_file():
                if not target.is_file() or target.read_bytes() != before.read_bytes():
                    _atomic_write(target, before.read_bytes())
            elif target.is_file():                          # restored by this undo, was not there before it
                target.unlink()
        except OSError:
            ok = False
    return ok


def _undo_one(backup: Backup, force: bool = False) -> UndoResult:
    if not backup.manifest:
        return UndoResult(False, f"Backup {backup.id} được tạo trước khi có manifest; hãy chép tay từ {backup.path}.")
    if backup.undone:
        return UndoResult(False, f"Lần sửa {backup.id} đã được hoàn tác lúc {backup.undone}.")
    root = Path(backup.root)
    if not root.is_dir():
        return UndoResult(False, f"Không tìm thấy project {backup.root}.")
    if not in_workspace(root):
        return UndoResult(False, f"Project {backup.root} nằm ngoài HUB_WORKSPACE_ROOTS; không hoàn tác.")
    problems = conflicts(backup)
    if problems and not force:
        return UndoResult(False, "Không hoàn tác vì có xung đột:\n" + "\n".join(f"- {p}" for p in problems)
                          + f"\nHoàn tác các lần sửa mới hơn trước, hoặc gõ /undo force {backup.id} "
                            "(bản hiện tại vẫn được lưu lại).")
    targets: list[tuple[dict, Path]] = []
    for change in backup.changes:
        try:
            targets.append((change, check_write(root, change["path"])))
        except PathDenied as exc:
            return UndoResult(False, f"{change['path']}: {exc}")
        if change.get("action") == "modify" and not (backup.path / change["path"]).is_file():
            return UndoResult(False, f"Thiếu bản backup của {change['path']} trong {backup.path}.")

    saved = backup.path / BEFORE_UNDO
    try:
        if saved.exists():                                  # an earlier try that stopped half way: its copies may be the only ones
            saved.rename(saved.with_name(f"{BEFORE_UNDO}-{datetime.now():%Y%m%d-%H%M%S-%f}"))
        for change, target in targets:
            if target.is_file():
                dest = saved / change["path"]
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(target, dest)
    except OSError as exc:
        return UndoResult(False, f"Không lưu được trạng thái hiện tại trước khi hoàn tác: {exc}")

    result = UndoResult(True, "")
    try:
        for change, target in targets:
            if change.get("action") == "modify":
                _atomic_write(target, (backup.path / change["path"]).read_bytes())
                result.restored.append(change["path"])
            elif target.exists():
                target.unlink()
                result.removed.append(change["path"])
    except OSError as exc:
        if _put_back(targets, saved):
            shutil.rmtree(saved, ignore_errors=True)        # the files themselves are as these copies again
            return UndoResult(False, f"Chưa hoàn tác được ({type(exc).__name__}: {exc}). Dự án không đổi gì. "
                                     "Đóng chương trình đang mở file đó rồi thử lại.")
        return UndoResult(False, f"Hoàn tác dở dang ({type(exc).__name__}: {exc}). Trạng thái trước khi hoàn tác "
                                 f"nằm trong {saved}.", result.restored, result.removed)

    root_resolved = root.resolve()
    own = [d for d in backup.created_dirs if Path(d).resolve() == root_resolved or root_resolved in Path(d).resolve().parents]
    if any(Path(d).resolve() == root_resolved for d in own):
        # The whole project was created by this change: the hub's own notes (.hub/) do not keep it alive.
        left = {p.name for p in root.iterdir()}
        if left == {".hub"}:
            shutil.rmtree(root / ".hub", ignore_errors=True)
    removed_dirs = remove_empty_dirs(own)           # folders this change created, only when now empty

    try:
        manifest = backup.path / MANIFEST
        data = json.loads(manifest.read_text(encoding="utf-8"))
        data["undone_at"] = datetime.now().isoformat(timespec="seconds")
        manifest.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    except (OSError, ValueError):
        pass
    parts = []
    if result.restored:
        parts.append("khôi phục " + ", ".join(result.restored))
    if result.removed:
        parts.append("xoá file đã tạo " + ", ".join(result.removed))
    if removed_dirs:
        parts.append(f"xoá {len(removed_dirs)} thư mục đã tạo")
    result.message = (f"Đã hoàn tác lần sửa {backup.id}: " + "; ".join(parts or ["không còn gì để đổi"])
                      + f".\nBản trước khi hoàn tác: {saved}")
    return result


def describe(backup: Backup) -> str:
    members = [b for b in chain(backup) if not b.undone] if not backup.undone else [backup]
    lines = [f"Lần sửa {backup.id}" + (f" · {backup.created}" if backup.created else "")
             + (f" · project {backup.root}" if backup.root else "")]
    if len(members) > 1:
        lines.append(f"Cùng đợt với {len(members) - 1} lần tự sửa lỗi sau khi bạn duyệt: hoàn tác sẽ gỡ cả đợt.")
    if backup.note:
        lines.append(f"Yêu cầu: {backup.note}")
    actions: dict[str, str] = {}
    for member in reversed(members):                     # oldest first: a file created in the chain stays "created"
        for change in member.changes:
            actions.setdefault(change["path"], change.get("action", "modify"))
    for path, action in actions.items():
        what = "tạo mới → sẽ xoá" if action == "create" else "đã sửa → khôi phục bản cũ"
        lines.append(f"- {path}: {what}")
    if not backup.manifest:
        lines.append("(Backup cũ, không có manifest: không hoàn tác tự động được.)")
    elif backup.undone:
        lines.append(f"(Đã hoàn tác lúc {backup.undone}.)")
    else:
        problems = chain_conflicts(members) if Path(backup.root).is_dir() else ["không tìm thấy project"]
        lines += [f"⚠ {p}" for p in problems]
        lines.append(f"Gõ /undo yes {backup.id} để hoàn tác.")
    return "\n".join(lines)


def _line(backup: Backup) -> str:
    state = " · đã hoàn tác" if backup.undone else (" · cũ, không có manifest" if not backup.manifest else "")
    if backup.group and backup.group != backup.id:
        state += f" · tự sửa lỗi của {backup.group}"
    note = f" · {backup.note[:60]}" if backup.note else ""
    return f"- {backup.id} · {len(backup.changes)} file{note}{state}"


USAGE = ("/undo — xem lần sửa code gần nhất của project đang chọn\n"
         "/undo list — liệt kê các lần sửa\n"
         "/undo <id> — xem một lần sửa\n"
         "/undo yes <id> — hoàn tác (0 lần gọi LLM)")


def undo_command(args: str, root: str | Path | None = None, base: Path | None = None) -> str:
    """Shared by the CLI and Telegram: preview first, act only on ``yes <id>``."""
    words = (args or "").split()
    head = words[0].casefold() if words else ""
    if head in {"help", "-h", "?"}:
        return USAGE
    if head in {"list", "ls"}:
        items = list_backups(root, base) if root else []
        title = f"Các lần sửa gần đây của {root}:"
        if not items:
            items, title = list_backups(None, base), "Các lần sửa gần đây (mọi project):"
        if not items:
            return "Chưa có lần sửa code nào được ghi lại."
        return "\n".join([title, *(_line(b) for b in items), "", "Xem chi tiết: /undo <id>"])
    if head in {"yes", "y", "force"}:
        if len(words) < 2:
            return "Cần id để hoàn tác, ví dụ: /undo yes 20261207-101500-123456 (xem /undo list)."
        backup = find_backup(words[1], base)
        if backup is None:
            return f"Không tìm thấy (hoặc có nhiều) lần sửa khớp id {words[1]}. Xem /undo list."
        return undo(backup, force=head == "force").message
    if head:
        backup = find_backup(words[0], base)
        return describe(backup) if backup else f"Không tìm thấy lần sửa {words[0]}. Xem /undo list."
    candidates = [b for b in list_backups(root, base, limit=50) if b.manifest and not b.undone]
    if not candidates:
        where = f" cho project {root}" if root else ""
        return f"Không có lần sửa nào{where} có thể hoàn tác. Xem /undo list."
    return describe(candidates[0])
