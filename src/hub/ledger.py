"""Spending and quick notes, kept on this computer (0 requests; nothing here is ever put in a prompt).

    cà phê 35k · đổ xăng 100 nghìn · mua sữa cho bé 1tr2 hôm qua       → <data dir>/expenses.csv
    tháng này chi bao nhiêu · /chi · /chi tuần này · /chi xuất          totals by group, Excel file
    ghi chú: mật khẩu wifi dán sau tủ · /note · /note tìm wifi          → <data dir>/notes.jsonl
"""
from __future__ import annotations

import csv
import json
import re
import unicodedata
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path

from .memory.store import data_dir
from .schedules import _FileLock, fold

FIELDS = ["id", "date", "time", "amount", "category", "note"]
CATEGORIES = [
    ("Con cái", r"\b(?:be|ta|bim|sua bot|sua cho be|hoc phi|do choi|cho con|truong)\b"),
    ("Ăn uống", r"\b(?:an|com|pho|bun|banh|cafe|ca phe|tra sua|tra|nuoc|nhau|bia|lau|sang|trua|toi|quan|buffet|pizza|mi|chao|kem|sinh to)\b"),
    ("Đi chợ", r"\b(?:cho|sieu thi|rau|thit|ca|trai cay|gao|trung|winmart|bach hoa|coopmart|lotte)\b"),
    ("Đi lại", r"\b(?:xang|grab|taxi|xe|gui xe|ve|may bay|tau|bus|rua xe|sua xe|dau nhot|be bike)\b"),
    ("Nhà cửa", r"\b(?:dien|nuoc may|tien nuoc|internet|wifi|tien nha|thue nha|gas|rac|chung cu|dien thoai|4g)\b"),
    ("Sức khoẻ", r"\b(?:thuoc|kham|benh vien|bac si|nha khoa|rang|gym|bao hiem|vitamin)\b"),
    ("Mua sắm", r"\b(?:ao|quan ao|giay|dep|shopee|lazada|tiki|my pham|tui|dong ho|mua)\b"),
    ("Giải trí", r"\b(?:phim|game|netflix|spotify|du lich|karaoke|sach|khach san)\b"),
]
_AMOUNT = re.compile(
    r"(?<![\w.,])(?P<num>\d{1,3}(?:[.,]\d{3})+|\d+(?:[.,]\d+)?)\s*(?P<unit>k|nghin|ngan|ng|tr|trieu|cu|lit|d|dong|vnd|đ)?"
    r"(?P<tail>\d{1,3}|\s+ruoi)?(?![\w])")


def parse_amount(folded: str) -> tuple[int, int, int, bool] | None:
    """(đồng, start, end, has a unit) of the last amount: 35k · 1tr2 · 1.200.000 · 100 nghìn · 2 triệu rưỡi."""
    found = None
    for match in _AMOUNT.finditer(folded):
        raw, unit, tail = match["num"], match["unit"] or "", (match["tail"] or "").strip()
        if tail and unit not in {"tr", "trieu", "k", "cu"}:
            continue
        grouped = re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", raw)
        value = float(re.sub(r"[.,]", "", raw)) if grouped and not (unit in {"tr", "trieu"}) else float(raw.replace(",", "."))
        scale = {"k": 1e3, "nghin": 1e3, "ngan": 1e3, "ng": 1e3, "tr": 1e6, "trieu": 1e6, "cu": 1e6, "lit": 1e5}.get(unit, 1)
        value *= scale
        if tail == "ruoi":
            value += scale / 2
        elif tail:                                       # 1tr2 = 1.200.000, 1tr25 = 1.250.000
            value += int(tail) * scale / 10 ** len(tail)
        if value > 0:
            found = (int(round(value)), match.start(), match.end(), bool(unit) or bool(grouped))
    return found


def money(amount: int) -> str:
    return f"{amount:,}".replace(",", ".") + "đ"


def category_of(note: str) -> str:
    folded = fold(note)
    return next((name for name, pattern in CATEGORIES if re.search(pattern, folded)), "Khác")


# --------------------------------------------------------------------------- expenses
def _path() -> Path:
    return data_dir() / "expenses.csv"


def _lock() -> _FileLock:
    return _FileLock(data_dir() / "ledger.lock")


def load() -> list[dict]:
    try:
        with _path().open(encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.DictReader(handle))
    except OSError:
        return []
    out = []
    for row in rows:
        try:
            out.append({**row, "amount": int(float(row["amount"])), "day": date.fromisoformat(row["date"])})
        except (KeyError, TypeError, ValueError):
            continue
    return out


def _save(rows: list[dict]) -> None:
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8-sig", newline="") as handle:         # BOM: Excel reads the accents
        writer = csv.DictWriter(handle, FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    tmp.replace(path)


def add(amount: int, note: str, when: datetime) -> dict:
    row = {"id": uuid.uuid4().hex[:6], "date": when.date().isoformat(), "time": when.strftime("%H:%M"), "amount": amount,
           "category": category_of(note), "note": " ".join(note.split())[:200], "day": when.date()}
    with _lock():
        _save([*load(), row])
    return row


_DAYS_AGO = [("hom qua", 1), ("hom kia", 2), ("hom nay", 0), ("sang nay", 0), ("trua nay", 0), ("chieu nay", 0), ("toi nay", 0)]


def parse_expense(text: str, now: datetime) -> tuple[int, str, datetime] | None:
    raw = unicodedata.normalize("NFC", " ".join((text or "").split()))
    folded = fold(raw)
    if len(folded) != len(raw):
        raw = folded
    found = parse_amount(folded)
    if found is None:
        return None
    amount, start, end, has_unit = found
    if not has_unit:                         # "cà phê 35": people mean 35k; a bare big number is đồng
        amount = amount * 1000 if amount < 1000 else amount
    note = f"{raw[:start]} {raw[end:]}"
    when = now
    for phrase, days in _DAYS_AGO:
        at = fold(note).find(phrase)
        if at >= 0:
            note, when = note[:at] + note[at + len(phrase):], now - timedelta(days=days)
            break
    note = re.sub(r"^(?:chi|tiêu|trả|hết|tốn)\s+(?=\S)|\s+(?:hết|tốn|là|giá)\s*$", "", " ".join(note.split()).strip(" ,.;:-"),
                  flags=re.IGNORECASE).strip(" ,.;:-")
    return amount, note, when


def _period(arg: str, today: date) -> tuple[date, date, str]:
    """(first day, last day, label); default: this month."""
    folded = fold(arg)
    month = re.search(r"\bthang (\d{1,2})(?:[/ ](\d{4}))?\b", folded)
    if "hom nay" in folded:
        return today, today, "hôm nay"
    if "hom qua" in folded:
        return today - timedelta(days=1), today - timedelta(days=1), "hôm qua"
    if "tuan truoc" in folded:
        start = today - timedelta(days=today.weekday() + 7)
        return start, start + timedelta(days=6), "tuần trước"
    if "tuan" in folded:
        return today - timedelta(days=today.weekday()), today, "tuần này"
    if "nam nay" in folded:
        return today.replace(month=1, day=1), today, f"năm {today.year}"
    first = today.replace(day=1)
    if "thang truoc" in folded:
        first = (first - timedelta(days=1)).replace(day=1)
    elif month and 1 <= int(month.group(1)) <= 12:
        number = int(month.group(1))
        first = date(int(month.group(2) or (today.year if number <= today.month else today.year - 1)), number, 1)
    last = (first + timedelta(days=32)).replace(day=1) - timedelta(days=1)
    return first, last, f"tháng {first.month}/{first.year}"


def report(arg: str, today: date) -> str:
    first, last, label = _period(arg, today)
    rows = [r for r in load() if first <= r["day"] <= last]
    if not rows:
        return f"Chưa ghi khoản chi nào {label}.\nGhi bằng cách nhắn: «cà phê 35k» hoặc /chi cà phê 35k."
    total, groups = sum(r["amount"] for r in rows), {}
    for row in rows:
        groups[row["category"]] = groups.get(row["category"], 0) + row["amount"]
    lines = [f"💰 **Chi {label}: {money(total)}** ({len(rows)} khoản)"]
    lines += [f"- {name}: {money(value)} ({value * 100 // total}%)" for name, value in sorted(groups.items(), key=lambda x: -x[1])]
    lines += ["", "Gần nhất:"] + [f"- {r['day']:%d/%m} {r['note'] or r['category']} · {money(r['amount'])}" for r in rows[-5:][::-1]]
    return "\n".join(lines)


def summary_line(day: date) -> str:
    """One line for the morning brief ('' when nothing was spent that day)."""
    total = sum(r["amount"] for r in load() if r["day"] == day)
    return money(total) if total else ""


HELP = ("Ghi chi tiêu: nhắn «cà phê 35k», «đổ xăng 100 nghìn», hoặc `/chi ăn trưa 50k hôm qua`.\n"
        "Xem: `/chi` (tháng này) · `/chi hôm nay` · `/chi tuần này` · `/chi tháng trước` · `/chi tháng 11`\n"
        "`/chi xuất [tháng trước]` gửi file Excel · `/chi xoá [mã]` xoá khoản vừa ghi.")
_REPORT_WORDS = re.compile(r"(?:(?:hom (?:nay|qua)|tuan(?: nay| truoc)?|thang(?: nay| truoc| \d{1,2}(?:[/ ]\d{4})?)?|nam nay)\s*)+")


def expense_command(arg: str, _ctx, now: datetime | None = None) -> str:
    from .quick import Reply
    now = now or datetime.now()
    arg = " ".join((arg or "").split())
    folded = fold(arg)
    head = folded.split(" ")[0] if folded else ""
    if not arg or _REPORT_WORDS.fullmatch(folded):
        return Reply(report(arg, now.date()), buttons=[[("Hôm nay", "/chi hôm nay"), ("Tuần này", "/chi tuần này")],
                                                       [("Tháng trước", "/chi tháng trước"), ("📄 Xuất Excel", "/chi xuất")]])
    if head in {"help", "?"}:
        return HELP
    if head in {"xoa", "huy", "undo"} and re.fullmatch(r"[0-9a-f]{6}|", folded.partition(" ")[2]):
        with _lock():
            rows = load()
            wanted = folded.partition(" ")[2] or (rows[-1]["id"] if rows else "")
            gone = next((r for r in rows if r["id"] == wanted), None)
            if gone is None:
                return "Không có khoản nào để xoá."
            _save([r for r in rows if r["id"] != wanted])
        return f"🗑 Đã xoá: {gone['note'] or gone['category']} · {money(gone['amount'])}."
    if head in {"xuat", "export"}:
        from .xlsx import export_path, write_xlsx
        first, last, label = _period(arg, now.date())
        rows = [r for r in load() if first <= r["day"] <= last]
        if not rows:
            return f"Chưa có khoản chi nào {label}."
        path = write_xlsx(export_path(f"chi-tieu-{label}"), ["Ngày", "Giờ", "Số tiền", "Nhóm", "Nội dung"],
                          [[r["date"], r["time"], r["amount"], r["category"], r["note"]] for r in rows], "Chi tiêu")
        return Reply(f"📄 Chi {label}: {len(rows)} khoản, tổng {money(sum(r['amount'] for r in rows))}.", files=[path])
    parsed = parse_expense(arg, now)
    if parsed is None:
        return f"Chưa thấy số tiền.\n\n{HELP}"
    return _added(*parsed, now)


def _added(amount: int, note: str, when: datetime, now: datetime) -> str:
    from .quick import Reply
    row = add(amount, note, when)
    first = now.date().replace(day=1)
    total = sum(r["amount"] for r in load() if r["day"] >= first)
    day = "" if when.date() == now.date() else f" ({when:%d/%m})"
    return Reply(f"💸 Đã ghi: {row['note'] or row['category']} · **{money(amount)}** · {row['category']}{day}\n"
                 f"Tháng này: {money(total)}", buttons=[[("Xoá khoản này", f"/chi xoá {row['id']}"), ("Xem tháng này", "/chi")]])


_NOT_SPENDING = re.compile(r"\b(?:gia|duoi|tren|khoang|tam|tu|den|so sanh|nen|tim|tra|hoi|loc|bao nhieu|con|luong|code|file|dong code|"
                           r"token|model|request|dong|voi|hay|la|bang|nhac|hen|ham|loi|bug|giam|tang|ban|cac|nhung|laptop nao)\b|[/\\@#{}()=<>]|https?:")
_ASK_TOTAL = re.compile(r"(?:(?:toi|minh) )?(?:(?P<a>hom nay|hom qua|tuan nay|tuan truoc|thang nay|thang truoc|thang \d{1,2}) )?(?:(?:toi|minh) )?"
                        r"(?:da )?(?:chi|tieu|chi tieu|xai|tong chi|tong chi tieu)(?: (?:het|mat))?(?: bao nhieu)?(?: tien)?(?: roi)?"
                        r"(?: (?P<b>hom nay|hom qua|tuan nay|tuan truoc|thang nay|thang truoc|thang \d{1,2}))?")


def natural_expense(text: str, ctx, now: datetime | None = None) -> str | None:
    """"cà phê 35k": a short phrase that ends with an amount of money (or a day), and nothing that reads as a question."""
    now = now or datetime.now()
    raw = " ".join((text or "").split())
    folded = fold(raw).strip(" .!?")
    asked = _ASK_TOTAL.fullmatch(folded)
    if asked and (asked["a"] or asked["b"]):
        return expense_command(asked["a"] or asked["b"], ctx, now)
    if "?" in raw or len(raw.split()) > 9 or "\n" in (text or "").strip():
        return None
    found = parse_amount(folded)
    if found is None or not found[3] or not 1000 <= found[0] <= 500_000_000:
        return None
    amount, start, end, _unit = found
    rest = folded[end:].strip()
    if not folded[:start].strip() or rest and rest not in {p for p, _d in _DAYS_AGO}:
        return None
    before = folded[:start]
    if _NOT_SPENDING.search(before) or re.search(r"\d", before):
        return None
    parsed = parse_expense(raw.strip(" .!"), now)
    return _added(*parsed, now) if parsed and parsed[1] else None


# --------------------------------------------------------------------------- notes
def _notes_path() -> Path:
    return data_dir() / "notes.jsonl"


def load_notes() -> list[dict]:
    try:
        lines = _notes_path().read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def _save_notes(notes: list[dict]) -> None:
    path = _notes_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text("".join(json.dumps(n, ensure_ascii=False) + "\n" for n in notes), encoding="utf-8")
    tmp.replace(path)


def _note_lines(notes: list[dict], limit: int = 15) -> str:
    return "\n".join(f"- `{n['id']}` {n['at'][8:10]}/{n['at'][5:7]} · {n['text']}" for n in notes[::-1][:limit])


def note_command(arg: str, _ctx, now: datetime | None = None) -> str:
    """``/note <nội dung>`` · ``/note`` · ``/note tìm <từ>`` · ``/note xoá <mã>``"""
    from .quick import Reply
    text = (arg or "").strip()
    head, _, rest = " ".join(text.split()).partition(" ")
    key = fold(head)
    if not text or key in {"list", "ls"} and not rest:
        notes = load_notes()
        return f"📝 **Ghi chú ({len(notes)}):**\n{_note_lines(notes)}" if notes else \
            "Chưa có ghi chú. Nhắn «ghi chú: …» hoặc `/note <nội dung>`."
    if key in {"tim", "find", "search"} and rest:
        words = fold(rest).split()
        notes = [n for n in load_notes() if all(w in fold(n["text"]) for w in words)]
        return f"📝 {len(notes)} ghi chú có «{rest}»:\n{_note_lines(notes)}" if notes else f"Không thấy ghi chú nào có «{rest}»."
    if key in {"xoa", "del", "delete"} and re.fullmatch(r"[0-9a-f]{6}", rest):
        with _lock():
            notes = load_notes()
            kept = [n for n in notes if n["id"] != rest]
            if len(kept) == len(notes):
                return f"Không có ghi chú mang mã {rest}."
            _save_notes(kept)
        return "🗑 Đã xoá ghi chú."
    note = {"id": uuid.uuid4().hex[:6], "at": (now or datetime.now()).isoformat(timespec="minutes"), "text": text[:2000]}
    with _lock():
        _save_notes([*load_notes(), note])
    return Reply(f"📝 Đã ghi: {note['text']}", buttons=[[("Xoá", f"/note xoá {note['id']}"), ("Xem ghi chú", "/note")]])


_NOTE = re.compile(r"^(?:ghi chú|ghi chu|ghi lại|ghi lai|note|lưu ghi chú|luu ghi chu)\s*(?:là|rằng|:|-)\s*(?P<text>\S.+)$",
                   re.IGNORECASE | re.DOTALL)


def natural_note(text: str, ctx) -> str | None:
    found = _NOTE.match((text or "").strip())
    if found:
        return note_command(" ".join(found["text"].split()) if len(found["text"]) < 200 else found["text"], ctx)
    if fold(" ".join((text or "").split())).strip(" .!?") in {"xem ghi chu", "ghi chu cua toi", "cac ghi chu", "danh sach ghi chu"}:
        return note_command("", ctx)
    return None
