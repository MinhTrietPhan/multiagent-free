"""Recognise "build me a NEW project (somewhere)" requests and pick the folder to create.

Pure Python, no LLM. The folder is only *chosen* here; it is created by `apply_changes` after the user
approved the diff (the approval page shows the full path). An existing non-empty folder is never reused:
a numbered suffix is added instead.
"""
from __future__ import annotations

import os
import re
import sys
import unicodedata
from dataclasses import dataclass
from pathlib import Path

_FILLERS = r"(?:cho|tôi|toi|mình|minh|em|anh|bạn|giúp|giup|hộ|dùm|một|1|cái|ra|thử|nhanh|luôn|a|an|me|new|mới|simple)"
_THINGS = (r"(?P<thing>dự\s+án|du\s+an|project|ứng\s+dụng|app|game|trò\s+chơi|website|trang\s+web|web\s*app|"
           r"trang\s+html|web\s*page|landing\s*page|"
           r"giao\s+diện(?:\s+(?:web|bằng|với))?\s+(?:react|vue|svelte|angular|next\.?js|html)|"
           r"công\s+cụ|tool|chương\s+trình|phần\s+mềm|thư\s+mục|folder)")
_INTENT = re.compile(
    r"(?<!\w)(?:tạo|code|viết|làm|build|xây\s+dựng|xây|dựng|create|make|lập\s+trình|scaffold|khởi\s+tạo)"
    rf"(?:\s+{_FILLERS}){{0,4}}\s+{_THINGS}(?!\w)",
    re.IGNORECASE,
)
_DESKTOP = re.compile(r"(?<!\w)(?:desktop|màn\s+hình\s+chính|mh\s+chính)(?!\w)", re.IGNORECASE)
# An absolute path in the message: Windows (D:\code, D:/code) or POSIX (/home/me/code: at least two levels, so
# "/code" or "and/or" never count). Ends before "rồi/và/đi/nhé..." or at the end of the sentence.
_WIN_PATH = re.compile(r"(?:^|(?<=[\s\"'`]))[\"'`]?((?:[A-Za-z]:[\\/]|/(?=[^\s/]+/[^\s/]))[^\"'`<>|\n]*?)[\"'`]?"
                       r"(?=\s+(?:rồi|và|đi|nhé|nha|với|để)\b|[\s,.;!?]*$|[,;!?]\s)")
_EXISTING_REF = re.compile(r"(?<!\w)(?:dự\s+án|project|repo|app|code)\s+(?:này|hiện\s+tại|đang\s+mở|của\s+tôi|của\s+mình)(?!\w)"
                           r"|(?<!\w)vào\s+(?:dự\s+án|project|repo|app|file)(?!\w)", re.IGNORECASE)
_FILE_NAME = re.compile(r"\b[\w/.-]+\.(?:py|js|ts|tsx|jsx|go|rs|java|cs|cpp|c|h|rb|php|html|css|json|toml|ya?ml|md)\b")
_NAMED = re.compile(r"(?<!\w)(?:tên(?:\s+là)?|named|called|thư\s+mục(?:\s+tên)?(?:\s+là)?|folder)\s+[\"'`]?([A-Za-z0-9][\w.-]{1,60})",
                    re.IGNORECASE)
# Words that end the topic: "trò chơi con rắn đơn giản tạo thư mục ở desktop" -> "trò chơi con rắn".
_TOPIC_STOP = re.compile(
    r"\s+(?:tạo|ở|trên|tại|trong|vào|bằng|dùng|với|có|đi|nhé|nha|cho|giúp|đơn\s+giản|cơ\s+bản|nhỏ|mới|đẹp|"
    r"hoàn\s+chỉnh|using|with|in|at|on|để|mà|rồi|và|chạy|tên|thư\s+mục|folder)(?!\w)", re.IGNORECASE)
_LEADING = re.compile(r"^(?:về|là|kiểu|loại|một|1|cái|con\s+)?\s*", re.IGNORECASE)
_KEEP_THING = {"game", "app", "website", "tool"}


@dataclass
class NewProject:
    name: str                     # folder name (slug)
    parent: Path | None = None    # None: ask the user where
    where: str = ""               # "desktop" | "path" | ""

    @property
    def target(self) -> Path | None:
        return unique_target(self.parent, self.name) if self.parent else None


def slugify(text: str, limit: int = 40) -> str:
    text = text.replace("đ", "d").replace("Đ", "D")
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c)).casefold()
    slug = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
    return slug[:limit].strip("-")


def desktop_dir() -> Path:
    """The real Desktop folder (also when Windows redirects it into OneDrive)."""
    if sys.platform == "win32":
        try:
            import ctypes
            buf = ctypes.create_unicode_buffer(260)
            if ctypes.windll.shell32.SHGetFolderPathW(None, 0x10, None, 0, buf) == 0 and buf.value:
                return Path(buf.value)
        except (OSError, AttributeError):
            pass
    for candidate in (Path.home() / "Desktop", Path.home() / "OneDrive" / "Desktop"):
        if candidate.is_dir():
            return candidate
    return Path.home() / "Desktop"


def unique_target(parent: Path, name: str) -> Path:
    """parent/name, or parent/name-2, -3… when that folder already exists with files in it."""
    for index in range(1, 100):
        candidate = parent / (name if index == 1 else f"{name}-{index}")
        if not candidate.exists() or (candidate.is_dir() and not any(candidate.iterdir())):
            return candidate
    raise FileExistsError(f"Đã có quá nhiều thư mục tên {name} trong {parent}")


def _hub_repo() -> Path:
    return Path(__file__).resolve().parents[4]


def _blocked_roots() -> list[Path]:
    home = Path.home()
    names = [os.getenv("SystemRoot"), os.getenv("ProgramFiles"), os.getenv("ProgramFiles(x86)"),
             os.getenv("ProgramData"), str(home / "AppData" / "Roaming"), str(home / "AppData" / "Local" / "Programs"),
             "/usr", "/bin", "/etc", "/System", "/Library"]
    return [Path(n).resolve() for n in names if n] + [_hub_repo()]


def check_new_root(target: Path) -> None:
    """Refuse folders that must never become a generated project."""
    target = Path(target).resolve()
    if target.parent == target:
        raise PermissionError(f"Không tạo dự án ở gốc ổ đĩa: {target}")
    if not target.parent.is_dir():
        raise FileNotFoundError(f"Thư mục cha không tồn tại: {target.parent}")
    for blocked in _blocked_roots():
        if target == blocked or blocked in target.parents:
            raise PermissionError(f"Không tạo dự án trong thư mục hệ thống/được bảo vệ: {blocked}")
    if target.exists() and (not target.is_dir() or any(target.iterdir())):
        raise FileExistsError(f"Thư mục đã có nội dung, không ghi đè: {target}")


def _location(text: str) -> tuple[Path | None, str, str | None]:
    """(parent, where, explicit folder name) from 'ở desktop' or a Windows path in the message."""
    for match in _WIN_PATH.finditer(text):
        raw = match.group(1).strip().rstrip(".,;:)")
        path = Path(raw).expanduser()
        try:
            if path.is_dir():
                return path.resolve(), "path", None
            if path.parent.is_dir():                     # "tạo ở D:\code\snake": the folder itself
                return path.parent.resolve(), "path", path.name
        except OSError:
            continue
    if _DESKTOP.search(text):
        return desktop_dir(), "desktop", None
    return None, "", None


def _topic(text: str, match: re.Match) -> str:
    thing = " ".join(match.group("thing").split()).casefold()
    rest = text[match.end():]
    rest = _TOPIC_STOP.split(" " + rest, maxsplit=1)[0]
    rest = _LEADING.sub("", rest.strip(" .,:;!?\"'`"))
    words = [w for w in re.findall(r"[\wÀ-ỹ.-]+", rest)][:4]
    if thing in _KEEP_THING or thing.startswith(("trò chơi", "ứng dụng", "trang web", "trang html", "công cụ", "chương trình")):
        if not words or slugify(" ".join(words)).split("-")[0] != slugify(thing).split("-")[0]:
            words = [thing, *words][:5]
    return " ".join(words)


def _intent(text: str) -> re.Match | None:
    match = _INTENT.search(text)
    if not match or _EXISTING_REF.search(text) or _FILE_NAME.search(text):
        return None
    thing = match.group("thing").casefold()
    if thing.startswith("giao"):                      # "tạo giao diện React …" while a project is open: a part of it
        from ...projects import bound_root
        if bound_root():
            return None
    if thing.startswith(("thư", "folder")) and not (_DESKTOP.search(text) or _WIN_PATH.search(text)):
        return None                                   # "tạo thư mục utils" inside the current project
    return match


def wants_new_project(text: str) -> bool:
    """Cheap check for the router (no disk scan): does the message ask to build a new project?"""
    from .vague import as_page
    return bool(as_page(text)) or _intent(" ".join((text or "").split())) is not None


def detect_new_project(text: str, known_projects: list[Path] | None = None) -> NewProject | None:
    """A NewProject when the message asks to build a new project, else None (= work on an existing one)."""
    from ..qa.project import _extract_project_hint, _match_projects, discover_projects, mentioned_projects

    from .vague import as_page

    text = " ".join((text or "").split())
    text = as_page(text) or text
    match = _intent(text)
    if not match:
        return None
    parent, where, folder_name = _location(text)
    projects = known_projects if known_projects is not None else discover_projects()
    if mentioned_projects(text, projects):
        return None
    hint = _extract_project_hint(text)
    if hint and _match_projects(hint, projects):
        return None
    named = _NAMED.search(text)
    name = slugify(folder_name or (named.group(1) if named else "") or _topic(text, match)) or "du-an-moi"
    return NewProject(name=name, parent=parent, where=where)
