"""Load a data file into a small column table and describe it. Standard library only (no pandas needed).

Formats: CSV/TSV/TXT (delimiter and encoding sniffed), JSON (a list of objects, or {"key": [...]}), JSON Lines,
Excel .xlsx/.xlsm (read straight from the zip: shared strings, inline strings, numbers; the first sheet or a
named one). Each column gets a type from its values: number (also "1.234.567", "1,5", "12%", "₫1,200"), date
(ISO, dd/mm/yyyy, Excel date cells), bool or text.
"""
from __future__ import annotations

import csv
import io
import json
import math
import re
import statistics
import unicodedata
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from xml.etree import ElementTree as ET

from ...privacy import is_secret_name

SUFFIXES = {".csv", ".tsv", ".txt", ".json", ".jsonl", ".ndjson", ".xlsx", ".xlsm"}
MAX_BYTES = 200 * 1024 * 1024
MAX_ROWS = 500_000
NUMBER, DATE, BOOL, TEXT = "number", "date", "bool", "text"
_NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
_REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
_NUM_CLEAN = re.compile(r"[\s₫$€£¥%]|VNĐ|VND|đ$", re.IGNORECASE)
_VN_THOUSANDS = re.compile(r"^-?(?!0\.)\d{1,3}(?:\.\d{3})+(?:,\d+)?$")          # "0.125" is never thousands
_EN_THOUSANDS = re.compile(r"^-?(?!0,)\d{1,3}(?:,\d{3})+(?:\.\d+)?$")
_PLAIN = re.compile(r"^-?(?:\d+(?:[.,]\d+)?|[.,]\d+)(?:e[-+]?\d+)?$", re.IGNORECASE)
_TIMES = ("", " %H:%M", " %H:%M:%S")
_YEAR_FIRST = {"-": ["%Y-%m-%d" + t for t in _TIMES] + ["%Y-%m-%dT%H:%M:%S"], "/": ["%Y/%m/%d" + t for t in _TIMES], ".": []}
_DAY_FIRST = {sep: [f"%d{sep}%m{sep}%Y{t}" for t in _TIMES] for sep in "-/."}
_MONTH_FIRST = ["%m/%d/%Y" + t for t in _TIMES]
_SLASHED = re.compile(r"\s*(\d{1,2})/(\d{1,2})/\d{4}\b")
_TRUE, _FALSE = {"true", "yes", "có", "x", "1", "đúng"}, {"false", "no", "không", "0", "sai", ""}
EMPTY = {"", "na", "n/a", "nan", "null", "none", "-", "—"}


class DataError(RuntimeError):
    pass


@dataclass
class Table:
    name: str
    columns: list[str]
    rows: list[list]                                  # typed values (None = empty)
    types: dict[str, str] = field(default_factory=dict)
    sheet: str = ""
    truncated: bool = False
    sheets: list[str] = field(default_factory=list)
    readings: dict[str, str] = field(default_factory=dict)      # column -> how its numbers were read, when that was not certain

    def col(self, name: str) -> list:
        i = self.columns.index(name)
        return [r[i] for r in self.rows]


# --------------------------------------------------------------------------- loading
def check_path(path: Path) -> None:
    if not path.is_file():
        raise DataError(f"Không thấy file {path}.")
    if is_secret_name(path.name):
        raise DataError(f"Từ chối đọc {path.name}: tên file giống file bí mật.")
    if path.suffix.lower() not in SUFFIXES:
        raise DataError(f"Chưa hỗ trợ {path.suffix or '(không đuôi)'}: dùng CSV, TSV, JSON, JSONL hoặc Excel .xlsx.")
    if path.stat().st_size > MAX_BYTES:
        raise DataError(f"File quá lớn ({path.stat().st_size // 1_048_576} MB > {MAX_BYTES // 1_048_576} MB).")


def load(path: str | Path, sheet: str = "") -> Table:
    path = Path(path).expanduser()
    check_path(path)
    suffix = path.suffix.lower()
    if suffix in {".xlsx", ".xlsm"}:
        header, raw, sheet_name, sheets = _read_xlsx(path, sheet)
    elif suffix in {".json", ".jsonl", ".ndjson"}:
        header, raw = _read_json(path)
        sheet_name, sheets = "", []
    else:
        header, raw = _read_csv(path)
        sheet_name, sheets = "", []
    truncated = len(raw) > MAX_ROWS
    raw = raw[:MAX_ROWS]
    header = _unique_names(header, max((len(r) for r in raw), default=len(header)))
    width = len(header)
    raw = [list(r[:width]) + [None] * (width - len(r)) for r in raw]
    raw = [r for r in raw if any(v not in (None, "") for v in r)]
    table = Table(path.name, header, raw, sheet=sheet_name, truncated=truncated, sheets=sheets)
    _type_columns(table)
    return table


def _decode(data: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-16") if data[:2] in (b"\xff\xfe", b"\xfe\xff") else ("utf-8-sig", "cp1258",
                                                                                              "latin-1"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _read_csv(path: Path) -> tuple[list[str], list[list]]:
    text = _decode(path.read_bytes())
    sample = text[:20000]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel_tab if path.suffix.lower() == ".tsv" else csv.excel
    rows = list(csv.reader(io.StringIO(text), dialect))
    if not rows:
        raise DataError(f"{path.name} rỗng.")
    return [str(h).strip() for h in rows[0]], rows[1:]


def _read_json(path: Path) -> tuple[list[str], list[list]]:
    text = _decode(path.read_bytes()).strip()
    try:
        data = json.loads(text)
    except ValueError:
        data = [json.loads(line) for line in text.splitlines() if line.strip()]      # JSON Lines
    if isinstance(data, dict):
        lists = [v for v in data.values() if isinstance(v, list) and v and isinstance(v[0], dict)]
        data = lists[0] if lists else [data]
    if not isinstance(data, list) or not all(isinstance(r, dict) for r in data[:100]):
        raise DataError("JSON cần là danh sách các object (mỗi object một dòng).")
    header: list[str] = []
    for record in data[:1000]:
        for key in record:
            if key not in header:
                header.append(str(key))
    rows = [[_flat(r.get(k)) for k in header] for r in data if isinstance(r, dict)]
    return header, rows


def _flat(value):
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)[:200]
    return value


def _col_index(ref: str) -> int:
    letters = re.match(r"[A-Z]+", ref or "")
    n = 0
    for ch in letters.group(0) if letters else "A":
        n = n * 26 + ord(ch) - 64
    return n - 1


def _same_name(name: str) -> str:
    plain = unicodedata.normalize("NFD", name.replace("đ", "d").replace("Đ", "D"))
    return " ".join("".join(c for c in plain if unicodedata.category(c) != "Mn").casefold().split())


def _sheets(book: zipfile.ZipFile) -> list[tuple[str, str]]:
    workbook = ET.fromstring(book.read("xl/workbook.xml"))
    return [(s.get("name") or "", s.get(_REL) or "") for s in workbook.findall("m:sheets/m:sheet", _NS)]


def sheet_names(path: Path) -> list[str]:
    """[] for a file without sheets, or one that cannot be read (``load`` says why)."""
    if path.suffix.lower() not in {".xlsx", ".xlsm"}:
        return []
    try:
        with zipfile.ZipFile(path) as book:
            return [name for name, _ in _sheets(book)]
    except (OSError, KeyError, zipfile.BadZipFile, ET.ParseError):
        return []


def _pick_sheet(sheets: list[tuple[str, str]], wanted: str, file: str) -> tuple[str, str]:
    if not wanted:
        return sheets[0]
    found = next((s for s in sheets if s[0].casefold() == wanted.casefold()), None) or \
        next((s for s in sheets if _same_name(s[0]) == _same_name(wanted)), None)
    if found is None:
        raise DataError(f"{file} không có sheet «{wanted}». Các sheet: {', '.join(s[0] for s in sheets[:30])}.")
    return found


def _read_xlsx(path: Path, wanted: str = "") -> tuple[list[str], list[list], str, list[str]]:
    try:
        book = zipfile.ZipFile(path)
    except zipfile.BadZipFile as exc:
        raise DataError(f"{path.name} không phải file Excel .xlsx hợp lệ.") from exc
    with book:
        names = set(book.namelist())
        shared: list[str] = []
        if "xl/sharedStrings.xml" in names:
            for si in ET.fromstring(book.read("xl/sharedStrings.xml")).findall("m:si", _NS):
                shared.append("".join(t.text or "" for t in si.iter(f"{{{_NS['m']}}}t")))
        sheets = _sheets(book)
        rels = {}
        if "xl/_rels/workbook.xml.rels" in names:
            for rel in ET.fromstring(book.read("xl/_rels/workbook.xml.rels")):
                rels[rel.get("Id")] = rel.get("Target", "")
        if not sheets:
            raise DataError(f"{path.name} không có sheet nào.")
        pick = _pick_sheet(sheets, wanted, path.name)
        target = rels.get(pick[1], "worksheets/sheet1.xml").lstrip("/")
        target = target if target.startswith("xl/") else f"xl/{target}"
        date_styles = _date_styles(book, names)
        root = ET.fromstring(book.read(target))
        grid: list[list] = []
        for row in root.iter(f"{{{_NS['m']}}}row"):
            values: dict[int, object] = {}
            for cell in row.findall("m:c", _NS):
                kind, style = cell.get("t", "n"), int(cell.get("s", "0") or 0)
                v = cell.find("m:v", _NS)
                if kind == "inlineStr":
                    value = "".join(t.text or "" for t in cell.iter(f"{{{_NS['m']}}}t"))
                elif v is None or v.text is None:
                    continue
                elif kind == "s":
                    value = shared[int(v.text)] if int(v.text) < len(shared) else ""
                elif kind == "b":
                    value = v.text == "1"
                elif kind in {"str", "e"}:
                    value = v.text
                else:
                    number = float(v.text)
                    value = (_excel_date(number) if style in date_styles else
                             int(number) if number.is_integer() else number)
                values[_col_index(cell.get("r", ""))] = value
            if values:
                width = max(values) + 1
                grid.append([values.get(i) for i in range(width)])
            if len(grid) > MAX_ROWS + 1:
                break
    if not grid:
        raise DataError(f"Sheet {pick[0]} của {path.name} rỗng.")
    header = ["" if v is None else str(v).strip() for v in grid[0]]
    return header, grid[1:], pick[0], [s[0] for s in sheets]


_BUILTIN_DATE_FORMATS = set(range(14, 23)) | set(range(45, 48))


def _date_styles(book: zipfile.ZipFile, names: set[str]) -> set[int]:
    if "xl/styles.xml" not in names:
        return set()
    root = ET.fromstring(book.read("xl/styles.xml"))
    custom = {int(f.get("numFmtId")) for f in root.findall("m:numFmts/m:numFmt", _NS)
              if re.search(r"[dy]", re.sub(r"\[[^\]]*\]|\"[^\"]*\"", "", f.get("formatCode", "")), re.IGNORECASE)}
    found = set()
    for i, xf in enumerate(root.findall("m:cellXfs/m:xf", _NS)):
        fmt = int(xf.get("numFmtId", "0"))
        if fmt in _BUILTIN_DATE_FORMATS or fmt in custom:
            found.add(i)
    return found


def _excel_date(serial: float):
    moment = datetime(1899, 12, 30) + timedelta(days=serial)
    return moment.date() if serial.is_integer() else moment


def _unique_names(header: list[str], width: int) -> list[str]:
    names, seen = [], Counter()
    for i in range(max(width, len(header))):
        name = (header[i] if i < len(header) else "") or f"cột_{i + 1}"
        name = " ".join(str(name).split())
        seen[name] += 1
        names.append(name if seen[name] == 1 else f"{name}_{seen[name]}")
    return names


# --------------------------------------------------------------------------- typing
def _number_text(value) -> str:
    text = _NUM_CLEAN.sub("", str(value)).strip()
    return "-" + text[1:-1] if text.startswith("(") and text.endswith(")") else text


def number_style(texts: list[str]) -> tuple[str, str]:
    """How a column writes numbers: ("vn", …) 1.200,5 · ("en", …) 1,200.5 · ("", …) no separators, or no single style.
    The second value is an example when "1,200" could also have been a decimal: the answer says how it was read."""
    marked = {t for t in map(_number_text, texts) if re.fullmatch(r"-?[\d.,]*\d", t) and re.search(r"[.,]", t)}
    votes = {"vn": 0, "en": 0}
    for text in marked:                                       # both marks, or one mark twice: no doubt
        if "," in text and "." in text:
            votes["vn" if text.rfind(",") > text.rfind(".") else "en"] += 1
        elif text.count(",") > 1 or text.count(".") > 1:
            votes["en" if "," in text else "vn"] += 1
    if any(votes.values()):
        return max(votes, key=lambda s: votes[s]), ""
    commas, dots = [t for t in marked if "," in t], [t for t in marked if "." in t]
    thousands_en, thousands_vn = all(map(_EN_THOUSANDS.match, commas)), all(map(_VN_THOUSANDS.match, dots))
    if commas and dots:
        return ("vn" if thousands_vn else "en" if thousands_en else ""), ""
    if commas:
        return ("en", min(commas)) if thousands_en else ("vn", "")
    return ("vn" if thousands_vn else "en") if dots else "", ""


def parse_number(value, style: str = ""):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return None if isinstance(value, float) and math.isnan(value) else value
    text = _number_text(value)
    if not text:
        return None
    if style == "vn" and ("." not in text or _VN_THOUSANDS.match(text)) or not style and _VN_THOUSANDS.match(text):
        text = text.replace(".", "").replace(",", ".")
    elif style == "en" and "," not in text:
        pass                                              # "1.250" is one and a quarter here
    elif _EN_THOUSANDS.match(text) and style != "vn":
        text = text.replace(",", "")
    elif "," in text and "." not in text:
        text = text.replace(",", ".")
    if not _PLAIN.match(text):
        return None
    number = float(text)
    return int(number) if number.is_integer() and abs(number) < 2 ** 53 and "e" not in text.lower() else number


def month_first(texts: list[str]) -> bool:
    """Does this column write 01/13/2024? One such date decides how all of them are read, unless another says the opposite."""
    pairs = [(int(m[1]), int(m[2])) for m in map(_SLASHED.match, texts) if m]
    return any(b > 12 for _, b in pairs) and not any(a > 12 for a, _ in pairs)


def parse_date(value, american: bool = False):
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return value
    text = str(value or "").strip()
    if not text or len(text) > 25 or not re.match(r"^\d", text):
        return None
    sep = re.search(r"\D", text)
    if not sep or sep[0] not in _DAY_FIRST:
        return None
    formats = _YEAR_FIRST[sep[0]] if sep.start() == 4 else _DAY_FIRST[sep[0]]
    if sep[0] == "/" and sep.start() != 4:
        formats = [*_MONTH_FIRST, *formats] if american else [*formats, *_MONTH_FIRST]
    for fmt in formats:
        try:
            moment = datetime.strptime(text, fmt)
        except ValueError:
            continue
        return moment.date() if moment.time() == datetime.min.time() and ":" not in text else moment
    return None


def _is_empty(value) -> bool:
    return value is None or (isinstance(value, str) and value.strip().casefold() in EMPTY)


def _type_columns(table: Table) -> None:
    for i, name in enumerate(table.columns):
        values = [r[i] for r in table.rows if not _is_empty(r[i])]
        kind = _guess(values)
        table.types[name] = kind
        style, american = "", False
        if kind == DATE and (american := month_first([v for v in values if isinstance(v, str)])):
            table.readings[name] = f"ngày trong cột {name} được đọc theo kiểu tháng trước ngày sau (01/02 là 2 tháng 1)"
        if kind == NUMBER:
            style, unclear = number_style([v for v in values if isinstance(v, str)])
            if unclear:
                table.readings[name] = f"`{unclear}` trong cột {name} được đọc là {fmt(parse_number(unclear, style))} (dấu phẩy ngăn hàng nghìn)"
        for row in table.rows:
            value = row[i]
            if _is_empty(value):
                row[i] = None
            elif kind == NUMBER:
                row[i] = parse_number(value, style)
            elif kind == DATE:
                row[i] = parse_date(value, american)
            elif kind == BOOL:
                row[i] = value if isinstance(value, bool) else str(value).strip().casefold() in _TRUE
            else:
                row[i] = str(value).strip()
        if kind == DATE and any(isinstance(row[i], datetime) for row in table.rows):          # a date and a time cannot be compared
            for row in table.rows:
                if row[i] is not None and not isinstance(row[i], datetime):
                    row[i] = datetime.combine(row[i], datetime.min.time())


def _guess(values: list) -> str:
    sample = values[:2000]
    if not sample:
        return TEXT
    if all(isinstance(v, bool) for v in sample):
        return BOOL
    numbers = sum(parse_number(v) is not None for v in sample)
    if numbers >= 0.9 * len(sample):
        return NUMBER
    dates = sum(parse_date(v) is not None for v in sample)
    if dates >= 0.9 * len(sample):
        return DATE
    if {str(v).strip().casefold() for v in sample} <= (_TRUE | _FALSE) - {"0", "1", ""} and len(sample) > 1:
        return BOOL
    return TEXT


# --------------------------------------------------------------------------- describing
def fmt(value) -> str:
    if value is None:
        return "—"
    if isinstance(value, float):
        if math.isnan(value):
            return "—"
        if abs(value) >= 1000:
            return f"{value:,.2f}".rstrip("0").rstrip(".")
        return f"{value:.4g}" if abs(value) < 1 else f"{value:,.2f}".rstrip("0").rstrip(".")
    if isinstance(value, int) and not isinstance(value, bool):
        return f"{value:,}"
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M")
    if isinstance(value, date):
        return value.isoformat()
    text = str(value).replace("|", "\\|").replace("\n", " ")
    return text if len(text) <= 60 else text[:57] + "…"


def markdown_table(columns: list[str], rows: list[list], limit: int = 30) -> str:
    lines = ["| " + " | ".join(fmt(c) for c in columns) + " |", "|" + "---|" * len(columns)]
    lines += ["| " + " | ".join(fmt(v) for v in row) + " |" for row in rows[:limit]]
    if len(rows) > limit:
        lines.append(f"… và {len(rows) - limit:,} dòng nữa")
    return "\n".join(lines)


def column_stats(table: Table, name: str) -> dict:
    values = table.col(name)
    present = [v for v in values if v is not None]
    stats = {"name": name, "type": table.types[name], "missing": len(values) - len(present),
             "distinct": len(set(map(str, present)))}
    if table.types[name] == NUMBER and present:
        stats.update(min=min(present), max=max(present), mean=statistics.fmean(present),
                     median=statistics.median(present), sum=sum(present))
    elif table.types[name] == DATE and present:
        stats.update(min=min(present), max=max(present))
    elif present:
        stats["top"] = Counter(map(str, present)).most_common(3)
    return stats


def overview(table: Table, path: str = "") -> str:
    where = f" · sheet `{table.sheet}`" + (f" (có {len(table.sheets)} sheet: {', '.join(table.sheets[:6])})"
                                          if len(table.sheets) > 1 else "") if table.sheet else ""
    lines = [f"## 📊 {table.name}", f"{len(table.rows):,} dòng × {len(table.columns)} cột{where}"]
    if table.truncated:
        lines.append(f"(chỉ đọc {MAX_ROWS:,} dòng đầu)")
    lines += ["", "| Cột | Kiểu | Thiếu | Khác nhau | Thống kê |", "|---|---|---|---|---|"]
    for name in table.columns:
        s = column_stats(table, name)
        if s["type"] == NUMBER and "mean" in s:
            detail = f"min {fmt(s['min'])} · TB {fmt(s['mean'])} · trung vị {fmt(s['median'])} · max {fmt(s['max'])}"
        elif s["type"] == DATE and "min" in s:
            detail = f"{fmt(s['min'])} → {fmt(s['max'])}"
        elif s.get("top"):
            detail = "hay gặp: " + ", ".join(f"{fmt(v)} ({c})" for v, c in s["top"])
        else:
            detail = ""
        kind = {"number": "số", "date": "ngày", "bool": "đúng/sai", "text": "chữ"}[s["type"]]
        lines.append(f"| {fmt(name)} | {kind} | {s['missing']:,} | {s['distinct']:,} | {detail} |")
    duplicates = len(table.rows) - len({tuple(map(str, r)) for r in table.rows})
    if duplicates:
        lines += ["", f"⚠ {duplicates:,} dòng trùng lặp hoàn toàn."]
    lines += ["", "5 dòng đầu:", markdown_table(table.columns, table.rows, 5)]
    return "\n".join(lines)


def schema_text(table: Table, sample_rows: int = 3) -> str:
    """What Gemini may see: column names, types, a few example values (redacted by the gateway)."""
    lines = [f"Bảng {table.name}: {len(table.rows)} dòng."]
    for name in table.columns:
        s = column_stats(table, name)
        examples = [fmt(v) for v in dict.fromkeys(v for v in table.col(name)[:200] if v is not None)][:sample_rows]
        extra = f", {fmt(s['min'])}..{fmt(s['max'])}" if "min" in s else ""
        lines.append(f"- {name} ({s['type']}{extra}; {s['distinct']} giá trị khác nhau)"
                     + (f": vd {', '.join(examples)}" if examples else ""))
    return "\n".join(lines)
