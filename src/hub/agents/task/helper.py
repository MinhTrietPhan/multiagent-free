"""viec.py: lies next to every Python script of the Task Agent. The script imports it instead of deleting or overwriting."""
from __future__ import annotations

import os
import sys
from pathlib import Path


def trash(path) -> None:
    """Move a file or folder to the recycle bin, where the user can take it back. Never deletes for good."""
    path = Path(path).resolve()
    if not path.exists():
        return
    if path == Path(path.anchor) or path == Path.home() or path in Path.home().parents or path.parent == Path.home():
        raise PermissionError(f"không bỏ thư mục này vào thùng rác: {path}")
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        class Operation(ctypes.Structure):
            _fields_ = [("hwnd", wintypes.HWND), ("func", wintypes.UINT), ("source", wintypes.LPCWSTR), ("target", wintypes.LPCWSTR), ("flags", ctypes.c_ushort),
                        ("aborted", wintypes.BOOL), ("names", ctypes.c_void_p), ("title", wintypes.LPCWSTR)]
        # delete with undo; silent, but WANTNUKEWARNING refuses what the bin cannot keep instead of destroying it
        made = Operation(None, 3, str(path) + "\0\0", None, 0x0040 | 0x0010 | 0x0004 | 0x0400 | 0x4000, False, None, None)
        code = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(made))
        if code or made.aborted or path.exists():
            raise OSError(f"không bỏ được vào thùng rác: {path}")
        return
    import shutil
    folder = Path.home() / (".Trash" if sys.platform == "darwin" else ".local/share/Trash/files")
    folder.mkdir(parents=True, exist_ok=True)
    shutil.move(str(path), str(free(folder / path.name)))


def free(path) -> Path:
    """This path when nothing is there, else "name (2).ext": write there, so nothing is overwritten."""
    path, number = Path(path), 2
    made = path
    while made.exists():
        made, number = path.with_name(f"{path.stem} ({number}){path.suffix}"), number + 1
    return made


def move(source, target) -> Path:
    """Move or rename without overwriting; makes the folder; returns where it went."""
    import shutil
    source, target = Path(source), Path(target)
    if target.is_dir() and not source.is_dir():
        target = target / source.name
    if os.path.normcase(source.resolve()) == os.path.normcase(target.resolve()) and source.name == target.name:
        return source
    target.parent.mkdir(parents=True, exist_ok=True)
    same = target.exists() and source.exists() and os.path.samefile(source, target)          # only the case of a letter changes
    target = target if same else free(target)
    shutil.move(str(source), str(target))
    return target


def send(path) -> None:
    """Give this file to the user in the chat."""
    print(f"FILE: {Path(path).resolve()}")


def excel(path, rows, sheet: str = "Sheet1") -> Path:
    """Write an .xlsx file: a list of rows, first row = header. Numbers stay numbers, "=SUM(C2:C9)" is a formula, a date becomes dd/mm/yyyy."""
    import zipfile
    from datetime import date, datetime
    from xml.sax.saxutils import escape, quoteattr
    rows, widths, lines = [list(r) for r in rows], {}, []

    def column(n: int) -> str:
        name = ""
        while n >= 0:
            name, n = chr(65 + n % 26) + name, n // 26 - 1
        return name
    for y, row in enumerate(rows, 1):
        cells = []
        for x, value in enumerate(row):
            if value is None or value == "":
                continue
            at, style = f"{column(x)}{y}", 1 if y == 1 else 0
            if isinstance(value, (date, datetime)):
                value = f"{value:%d/%m/%Y}"
            widths[x] = min(60, max(widths.get(x, 10), len(str(value)) + 3)) if not str(value).startswith("=") else widths.get(x, 12)
            if isinstance(value, (int, float)) and not isinstance(value, bool) and value == value and abs(value) != float("inf"):
                cells.append(f'<c r="{at}" s="{style or 2}"><v>{value}</v></c>')
            elif str(value).startswith("=") and len(str(value)) > 1:
                cells.append(f'<c r="{at}" s="{style or 2}"><f>{escape(str(value)[1:])}</f></c>')
            else:
                text = "".join(c for c in str(value) if c >= " " or c in "\n\t")
                cells.append(f'<c r="{at}" s="{style}" t="inlineStr"><is><t xml:space="preserve">{escape(text)}</t></is></c>')
        lines.append(f'<row r="{y}">{"".join(cells)}</row>')
    main, rel = "http://schemas.openxmlformats.org/spreadsheetml/2006/main", "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    head, package = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n', "http://schemas.openxmlformats.org/package/2006"
    kind = "application/vnd.openxmlformats-officedocument.spreadsheetml"
    cols = "".join(f'<col min="{x + 1}" max="{x + 1}" width="{w}" customWidth="1"/>' for x, w in sorted(widths.items()))
    title = "".join(c for c in sheet if c not in "[]:*?/\\")[:31] or "Sheet1"
    font = '<font>{}<sz val="11"/><name val="Calibri"/></font>'
    path = free(Path(path).with_suffix(".xlsx"))
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as made:
        made.writestr("[Content_Types].xml", f'{head}<Types xmlns="{package}/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                      f'<Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="{kind}.sheet.main+xml"/>'
                      f'<Override PartName="/xl/worksheets/sheet1.xml" ContentType="{kind}.worksheet+xml"/><Override PartName="/xl/styles.xml" ContentType="{kind}.styles+xml"/></Types>')
        made.writestr("_rels/.rels", f'{head}<Relationships xmlns="{package}/relationships"><Relationship Id="rId1" Type="{rel}/officeDocument" Target="xl/workbook.xml"/></Relationships>')
        made.writestr("xl/workbook.xml", f'{head}<workbook xmlns="{main}" xmlns:r="{rel}"><sheets><sheet name={quoteattr(title)} sheetId="1" r:id="rId1"/></sheets><calcPr calcId="0" fullCalcOnLoad="1"/></workbook>')
        made.writestr("xl/_rels/workbook.xml.rels", f'{head}<Relationships xmlns="{package}/relationships"><Relationship Id="rId1" Type="{rel}/worksheet" Target="worksheets/sheet1.xml"/>'
                      f'<Relationship Id="rId2" Type="{rel}/styles" Target="styles.xml"/></Relationships>')
        made.writestr("xl/styles.xml", f'{head}<styleSheet xmlns="{main}"><fonts count="2">{font.format("")}{font.format("<b/>")}</fonts><fills count="2"><fill><patternFill patternType="none"/></fill>'
                      '<fill><patternFill patternType="gray125"/></fill></fills><borders count="1"><border/></borders><cellStyleXfs count="1"><xf/></cellStyleXfs>'
                      '<cellXfs count="3"><xf/><xf fontId="1" applyFont="1"/><xf numFmtId="0"/></cellXfs></styleSheet>')
        made.writestr("xl/worksheets/sheet1.xml", f'{head}<worksheet xmlns="{main}">{f"<cols>{cols}</cols>" if cols else ""}<sheetData>{"".join(lines)}</sheetData></worksheet>')
    return path


def read_excel(path) -> list[list]:
    """The rows of the first sheet of an .xlsx file (values, not formulas; a date is the day number Excel keeps)."""
    import re
    import zipfile
    from xml.etree import ElementTree
    space = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    with zipfile.ZipFile(path) as book:
        names = sorted((n for n in book.namelist() if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n)), key=lambda n: int(re.findall(r"\d+", n)[0]))
        shared = []
        if "xl/sharedStrings.xml" in book.namelist():
            shared = ["".join(t.text or "" for t in item.iter(f"{space}t")) for item in ElementTree.fromstring(book.read("xl/sharedStrings.xml"))]
        found = []
        for row in ElementTree.fromstring(book.read(names[0])).iter(f"{space}row"):
            cells: list = []
            for cell in row.iter(f"{space}c"):
                at = 0
                for letter in re.match(r"[A-Z]*", cell.get("r", "")).group():
                    at = at * 26 + ord(letter) - 64
                while len(cells) < at - 1:
                    cells.append("")
                raw, kind = cell.findtext(f"{space}v") or "", cell.get("t")
                if kind == "s":
                    value = shared[int(raw)]
                elif kind == "inlineStr":
                    value = "".join(t.text or "" for t in cell.iter(f"{space}t"))
                elif kind in {"str", "e", "b"} or not raw:
                    value = raw
                else:
                    value = float(raw)
                    value = int(value) if value.is_integer() else value
                cells.append(value)
            found.append(cells)
    return found


_OFFICE = {".doc": "Word", ".docx": "Word", ".rtf": "Word", ".odt": "Word", ".xls": "Excel", ".xlsx": "Excel", ".csv": "Excel", ".ppt": "PowerPoint", ".pptx": "PowerPoint"}
_PROGRAM = {"Word": "WINWORD.EXE", "Excel": "EXCEL.EXE", "PowerPoint": "POWERPNT.EXE"}


def _running(program: str) -> set[int]:
    import csv
    import subprocess
    said = subprocess.run(["tasklist", "/fo", "csv", "/nh", "/fi", f"imagename eq {program}"], capture_output=True, text=True, errors="replace", timeout=30).stdout
    return {int(row[1]) for row in csv.reader(said.splitlines()) if len(row) > 1 and row[1].isdigit()}


def to_pdf(path, limit: int = 120) -> Path:
    """Word, Excel or PowerPoint file -> PDF next to it, by the Office on this computer in a window of its own: what the user has open is not touched."""
    import subprocess
    import threading
    path = Path(path).resolve()
    kind = _OFFICE.get(path.suffix.casefold())
    if kind is None:
        raise ValueError(f"không đổi được {path.suffix} sang PDF")
    if not path.is_file():
        raise FileNotFoundError(f"không thấy file: {path}")
    import win32com.client
    target, before = free(path.with_suffix(".pdf")), _running(_PROGRAM[kind])
    try:
        app = win32com.client.DispatchEx(f"{kind}.Application")
    except Exception as exc:
        raise RuntimeError(f"máy này không mở được Microsoft {kind}") from exc
    ours = _running(_PROGRAM[kind]) - before                     # a dialog nobody sees would wait for ever: only the one started here is ended
    late = threading.Timer(limit, lambda: [subprocess.run(["taskkill", "/f", "/pid", str(pid)], capture_output=True) for pid in ours])
    late.daemon = True
    late.start()
    try:
        if kind == "Word":
            app.Visible, app.DisplayAlerts = False, 0
            book = app.Documents.Open(str(path), False, True, False)
            book.ExportAsFixedFormat(str(target), 17)
            book.Close(0)
        elif kind == "Excel":
            app.Visible, app.DisplayAlerts = False, False
            book = app.Workbooks.Open(str(path), 0, True)
            book.ExportAsFixedFormat(0, str(target))
            book.Close(False)
        else:
            book = app.Presentations.Open(str(path), True, False, False)
            book.SaveAs(str(target), 32)
            book.Close()
    finally:
        late.cancel()
        try:
            if ours:                                             # PowerPoint has one process for everything: with the user's open, leave it
                app.Quit()
        except Exception as exc:
            print(f"(Không đóng được {kind} chạy ngầm: {exc})")
    if not target.exists():
        raise RuntimeError(f"{kind} không tạo được PDF từ {path.name}")
    return target
