"""How a file the request speaks of is built, for the model that writes the script: paragraphs or a table, which columns.

Only the shape: letters become "a", digits "9" ("Chi: 9.25" -> "Aaa: 9.99"). Column names of a table are told as they are,
like /data does. Without this the script is a guess ("the marks are surely in a table").
"""
from __future__ import annotations

import os
import re
from pathlib import Path

from ... import find_files
from ...faults import swallowed
from ...privacy import is_secret_path
from ...schedules import fold

KINDS = {".docx", ".xlsx", ".csv", ".tsv", ".txt"}
MAX_FILES, LINES, WIDTH = 3, 8, 70


# headings anybody's report has: they tell the script what to look for and nothing about the user
_LABELS = {"doanh thu", "chi phi", "loi nhuan", "tong cong", "so luong", "don gia", "thanh tien", "ngay", "thang", "ghi chu", "bao cao", "bao cao thang", "bao cao quy", "bao cao tuan",
           "bao cao ngay", "ton kho", "san pham", "khu vuc", "trieu", "vnd"}                         # not "chi", "thu", "nam": people are called that


def mask(text: str, known: str = "") -> str:
    """Letters and digits hidden, but for plain headings and words the request itself has (``known``, folded)."""
    def hide(match: re.Match) -> str:
        words = " ".join(_words(match[0]))
        if words in _LABELS or words and f" {words} " in f" {known} ":
            return match[0]
        return "".join("A" if c.isupper() else "a" if c.isalpha() else c for c in match[0])
    return re.sub(r"\d", "9", re.sub(r"[^\W\d_]+(?: [^\W\d_]+)*", hide, " ".join(text.split())[:WIDTH]))


def _words(text: str) -> list[str]:
    return re.findall(r"[^\W_]+", fold(text).casefold())


def named(request: str) -> list[Path]:
    """Files of the usual folders (and the folders in them) whose whole name is in the request: "file word điểm lớp" -> điểm lớp.docx"""
    said, found = f" {' '.join(_words(request))} ", []
    for paths in find_files.roots().values():
        for base in paths:
            folders = [base]
            try:
                with os.scandir(base) as inside:
                    folders += [Path(e.path) for e in inside if e.is_dir(follow_symlinks=False) and not e.name.startswith(".")][:200]
            except OSError:
                continue
            for folder in folders:
                try:
                    with os.scandir(folder) as inside:
                        found += [Path(e.path) for e in inside if Path(e.name).suffix.casefold() in KINDS and not e.name.startswith((".", "~$"))
                                  and len(name := " ".join(_words(Path(e.name).stem))) > 2 and f" {name} " in said and not is_secret_path(e.name)]
                except OSError:
                    continue
    return list(dict.fromkeys(found))


def in_folder(request: str) -> list[Path]:
    """The first files of a folder the request names ("thư mục Báo cáo ngoài desktop"): one of them shows how all are built."""
    from ...folders import mentioned
    folder = mentioned(request)
    if folder is None:
        return []
    try:
        with os.scandir(folder) as inside:
            return sorted((Path(e.path) for e in inside if Path(e.name).suffix.casefold() in KINDS and not e.name.startswith((".", "~$")) and not is_secret_path(e.name)),
                          key=lambda p: p.name.casefold())[:MAX_FILES]
    except OSError:
        return []


def shape(path: Path, known: str = "") -> str:
    kind = path.suffix.casefold()
    if path.stat().st_size > 20_000_000:
        return "file lớn"
    if kind == ".docx":
        import docx
        document = docx.Document(str(path))
        lines = [p.text for p in document.paragraphs if p.text.strip()]
        said = f"{len(lines)} đoạn văn" + (", dạng: " + " | ".join(mask(x, known) for x in lines[:LINES]) if lines else "")
        for number, table in enumerate(document.tables[:3], 1):
            said += f"; bảng {number}: {len(table.rows)} dòng, cột " + " | ".join(c.text.strip()[:30] for c in table.rows[0].cells[:12]) if table.rows else ""
        return said + ("" if document.tables else "; KHÔNG có bảng nào")
    if kind == ".txt":
        lines = [x for x in path.read_bytes()[:20_000].decode("utf-8", "replace").splitlines() if x.strip()]
        return "dạng: " + " | ".join(mask(x, known) for x in lines[:LINES])
    from ..data.table import load
    table = load(path)
    return f"{len(table.rows)} dòng, cột: " + " | ".join(str(c)[:30] for c in table.columns[:20])


def describe(request: str, sent: list[Path] = ()) -> str:
    said, known = [], " ".join(_words(request))
    for path in list(dict.fromkeys([*(p for p in sent if p.suffix.casefold() in KINDS), *named(request), *in_folder(request)]))[:MAX_FILES]:
        try:
            said.append(f"- {path}: {shape(path, known)}")
        except Exception:           # a damaged file: the script will say so
            swallowed()
    return "\nCấu trúc file (chữ đã thay bằng a, số bằng 9; script đọc nội dung thật):\n" + "\n".join(said) if said else ""
