""""… rồi lưu ra file": the answer of a research question also becomes a file (0 LLM requests).

Word by default (it opens on every computer and phone), Excel when that is asked and the answer has a table, .md or .txt by
name. The words about the file are taken out of the question first: the web has nothing to say about them.
"""
from __future__ import annotations

import re
from pathlib import Path

from ...schedules import fold

_KINDS = {"word": "docx", "docx": "docx", "excel": "xlsx", "xlsx": "xlsx", "markdown": "md", "md": "md", "txt": "txt", "text": "txt", "file": "docx", "tai lieu": "docx"}
_SAVE = re.compile(r"[ ,;.]+(?:(?:roi|va|xong|sau do|thi|dong thoi)[ ,]+)+(?:hay |ban |giup toi )*(?:luu|xuat|ghi|viet|tao)(?: (?:ket qua|bang|no|lai|cho|toi|minh|tat ca|noi dung|thanh|ra|vao|sang|mot|1|bao cao|file|dang))* "
                   r"(?P<kind>word|docx|excel|xlsx|markdown|md|txt|text|file|tai lieu)\b(?: (?:word|docx|excel|xlsx|md|txt))?(?P<place>(?: (?:de |luu |dat )?(?:ngoai|o|tren|trong|vao)(?: \w+){1,5}?)?)(?: (?:di|giup toi|giup minh|cho toi|cho minh|nhe|nha|luon|voi|moi))*[ .!]*$")


def split(question: str) -> tuple[str, str, str]:
    """(the question alone, kind of file or "", the words that say where)."""
    text = " ".join(question.split())
    plain = fold(text)
    found = _SAVE.search(plain) if len(plain) == len(text) else None
    if not found or len(text[:found.start()].split()) < 3:
        return question, "", ""
    tail = found.group(0)
    kind = next((_KINDS[w] for w in ("word", "docx", "excel", "xlsx", "markdown", "md", "txt") if re.search(rf"\b{w}\b", tail)), _KINDS[found["kind"]])
    return text[:found.start()].strip(" ,;."), kind, found["place"].strip()


def _place(words: str) -> Path:
    from ...find_files import roots
    from ...folders import mentioned
    places = roots()
    if words and (named := mentioned(words)):
        return named
    said = fold(words)
    first = "Desktop" if re.search(r"desktop|man hinh", said) else "Downloads" if re.search(r"download|tai xuong", said) else "Documents"
    return Path(next((p for n in (first, "Documents", "Desktop", "Downloads") for p in places.get(n, [])), None) or Path.home())


def tables(text: str) -> list[list[list[str]]]:
    """The markdown tables of an answer as rows of cells."""
    found: list[list[list[str]]] = [[]]
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("|"):
            if set(line) - set("|-: "):
                found[-1].append([re.sub(r"\*\*|`", "", c).strip() for c in line.strip("|").split("|")])
        elif found[-1]:
            found.append([])
    return [t for t in found if len(t) > 1]


def _docx(path: Path, title: str, text: str) -> None:
    from docx import Document
    doc = Document()
    doc.add_heading(title, 1)
    left = tables(text)
    inside = False
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("|"):
            if not inside and left:
                rows = left.pop(0)
                wide = max(map(len, rows))
                table = doc.add_table(rows=len(rows), cols=wide)
                table.style = "Table Grid"
                for r, row in enumerate(rows):
                    for c, value in enumerate(row):
                        table.cell(r, c).text = value
                        if r == 0:
                            for run in table.cell(r, c).paragraphs[0].runs:
                                run.bold = True
            inside = True
            continue
        inside = False
        if not line:
            continue
        line = re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", r"\1 (\2)", line)
        style = None
        if heading := re.match(r"#{1,4}\s+(.+)", line):
            doc.add_heading(heading[1].replace("**", ""), 2)
            continue
        if bullet := re.match(r"[-*•+]\s+(.+)", line):
            line, style = bullet[1], "List Bullet"
        elif number := re.match(r"\d+[.)]\s+(.+)", line):
            line, style = number[1], "List Number"
        paragraph = doc.add_paragraph(style=style)
        for n, part in enumerate(re.split(r"\*\*(.+?)\*\*", line)):
            if part:
                paragraph.add_run(part.replace("`", "")).bold = bool(n % 2)
    doc.save(str(path))


def save(answer: str, question: str, kind: str, place: str = "") -> Path:
    """The file, with a name of its own: nothing is overwritten."""
    folder = _place(place)
    name = re.sub(r'[<>:"/\\|?*\n]+', " ", question).strip(" .")[:70].strip() or "ket qua"
    grids = tables(answer)
    if kind == "xlsx" and grids:
        from ..data import export
        wide = max(grids, key=len)
        return export.write(folder, name, wide[0], [(row + [""] * len(wide[0]))[:len(wide[0])] for row in wide[1:]])
    kind = "docx" if kind == "xlsx" else kind
    path = next(p for n in range(1, 1000) if not (p := folder / f"{name}{f' ({n})' if n > 1 else ''}.{kind}").exists())
    if kind == "docx":
        _docx(path, question[:1].upper() + question[1:], answer)
    else:
        path.write_text(f"# {question}\n\n{answer}\n", encoding="utf-8")
    return path
