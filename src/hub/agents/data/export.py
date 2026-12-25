"""A result as an Excel file, written with the standard library (one sheet, numbers stay numbers)."""
from __future__ import annotations

import re
import zipfile
from datetime import date, datetime
from pathlib import Path
from xml.sax.saxutils import escape

from .table import fmt

# "… rồi xuất ra excel": the last part of a question, done with its answer
THEN = re.compile(r"[ ,;.]+(?:(?:roi|va|xong|sau do|thi)[ ,]+)+(?:xuat|luu|ghi|tao)(?: (?:ket qua|bang|no|lai|cho|toi|minh|file|du lieu|mot))*(?: (?:ra|thanh|vao|sang))?(?: (?:file|mot|bang))* (?:excel|xlsx|csv|file)(?: (?:di|giup toi|cho toi|cho minh|nhe|nha|luon|voi|moi))*$")
WANTS = re.compile(r"(?:(?:hay|ban|giup toi|vay|ok|oke) )*(?:xuat|luu|tao|ghi|cho|gui)(?: (?:ket qua|bang|no|cai nay|bang nay|lai|cho|toi|minh|file|du lieu))*(?: (?:ra|thanh|vao|sang|duoi dang))?(?: (?:file|mot|bang))* (?:excel|xlsx|csv)(?: (?:di|giup toi|cho toi|cho minh|nhe|nha|luon|voi))*")
_TYPES = """<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/></Types>"""
_REL = '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/{kind}" Target="{target}"/></Relationships>'
_BOOK = '<?xml version="1.0" encoding="UTF-8"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="Ket qua" sheetId="1" r:id="rId1"/></sheets></workbook>'


def _column(n: int) -> str:
    name = ""
    while n >= 0:
        n, rest = divmod(n, 26)
        name, n = chr(65 + rest) + name, n - 1
    return name


def plain(value):
    """A value that JSON and a cell can hold."""
    return value if value is None or isinstance(value, (int, float, str)) and not isinstance(value, bool) else fmt(value) if isinstance(value, (date, datetime)) else str(value)


def _cell(value, at: str) -> str:
    value = plain(value)
    if value is None or value == "":
        return ""
    if isinstance(value, (int, float)):
        return f'<c r="{at}"><v>{value}</v></c>'
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", str(value))
    return f'<c r="{at}" t="inlineStr"><is><t xml:space="preserve">{escape(text)}</t></is></c>'


def write(folder: Path, name: str, columns: list[str], rows: list[list]) -> Path:
    """``name`` (2).xlsx when there is one already: nothing is overwritten."""
    name = re.sub(r'[<>:"/\\|?*]+', " ", name).strip(" .")[:80] or "ket qua"
    path = next(p for n in range(1, 1000) if not (p := folder / f"{name}{f' ({n})' if n > 1 else ''}.xlsx").exists())
    lines = "".join(f'<row r="{r}">{"".join(_cell(v, f"{_column(c)}{r}") for c, v in enumerate(row))}</row>' for r, row in enumerate([columns, *rows], 1))
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as book:
        book.writestr("[Content_Types].xml", _TYPES)
        book.writestr("_rels/.rels", _REL.format(kind="officeDocument", target="xl/workbook.xml"))
        book.writestr("xl/workbook.xml", _BOOK)
        book.writestr("xl/_rels/workbook.xml.rels", _REL.format(kind="worksheet", target="worksheets/sheet1.xml"))
        book.writestr("xl/worksheets/sheet1.xml", f'<?xml version="1.0" encoding="UTF-8"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>{lines}</sheetData></worksheet>')
    return path
