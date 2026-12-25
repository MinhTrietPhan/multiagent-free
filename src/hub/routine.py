"""«mỗi sáng 7h gửi tôi tin công nghệ với thời tiết»: jobs that run by themselves, asked for in plain words (0 requests to set).

Each thing asked for becomes its own schedule (hub.schedules), so that one that fails does not take the others with it.
/lich shows everything that will happen by itself: these jobs, reminders and timers, what is being waited for (hub.until).
"""
from __future__ import annotations

import re
import unicodedata

from . import intent
from .schedules import ScheduleStore, WhenError, fmt_at, fold, parse_when

_OFTEN = re.compile(r"\b(?:moi (?:ngay|sang|trua|chieu|toi|dem|tuan|thu|cuoi tuan)|hang ngay|hang tuan|hang thang|hoi ngay|ngay nao cung|(?:sang|toi|chieu|trua) nao cung|every ?day|daily|thu \w+ hang tuan|chu nhat hang tuan)\b")
_SEND = re.compile(r"\b(?:gui|tom tat|tong hop|doc|bao|cap nhat|cho|xem|lay|tim|tra|liet ke|diem)(?: (?:cho )?(?:toi|minh|em))?(?: (?:nghe|xem|biet|ve))?(?= )")
_LEAD = re.compile(r"^(?:(?:hay|ban|giup toi|giup minh|nho|tu dong|thi|la|luc|vao|dat lich|len lich|cho toi|cho minh)[ ,:]+)+")
_TAIL = re.compile(r"(?: (?:cho (?:toi|minh)|giup (?:toi|minh)|nhe|nha|di|voi|luon|moi ngay|hang ngay|hom nay|moi nhat))+$")
_AND = re.compile(r"\s*(?:,|\+| (?:và|với|cùng|kèm|va|voi|kem|rồi|roi)(?: cả| ca)? )\s*")
_SHOW = re.compile(r"(?:(?:xem|cho (?:toi|minh) xem|liet ke|hien) )?(?:(?:hub|ban|toi|minh) )?(?:(?:dang|con|hien|hien tai) )*(?:co )?(?:(?:nhung|cac|may) )?lich(?: (?:tu dong|chay|hen|trinh))*(?: (?:gi|nao|dang chay|dang co|tu chay|cua hub|dang cho))+(?: (?:khong|vay|the|a|ko|nao|nua))*|xem lich(?: (?:tu dong|chay))?")
_DROP = re.compile(r"(?:bo|xoa|huy|thoi|dung|tat|ngung)(?: (?:cai|gui))? lich (?P<name>.+?)(?: (?:di|nhe|nua|giup toi))*")


def _command(part: str) -> str:
    """The command that answers one part: "tin công nghệ" → a search for today's news, "thời tiết huế" → /weather huế."""
    said = fold(part)
    if found := re.fullmatch(r"(?:du bao )?thoi tiet(?: (?:o |tai )?(?P<where>.+?))?(?: (?:hom nay|ngay mai))?", said):
        return f"/weather {part[found.start('where'):found.end('where')]}".strip() if found["where"] and found["where"] not in {"hom nay", "ngay mai"} else "/weather"
    if re.match(r"(?:ty gia|ti gia|gia (?:bitcoin|btc|eth\w*|usd|do|euro)|am lich)\b", said):
        return f"/fact {part}"
    if re.fullmatch(r"(?:lich|viec|nhac nho|cong viec|ban tin|tong quan)(?: (?:trong ngay|hom nay|sang))*", said):
        return "/brief"
    if re.match(r"(?:tin|ban tin|gia|ket qua|diem tin|thoi su|bao)\b", said):
        return f"/research {part}" + ("" if re.search(r"\b(?:hom nay|tuan nay|moi nhat)\b", said) else " hôm nay")
    return part


def _read(text: str, now=None) -> tuple[dict, list[str]] | None:
    """(when, the commands) of a sentence that asks for something again and again."""
    raw = unicodedata.normalize("NFC", " ".join((text or "").split())).strip(" .!")
    said = fold(raw)
    if len(raw) > 200 or len(said) != len(raw) or "?" in raw or not _OFTEN.search(said) or re.search(r"\bnhac\b", said) or intent.no_wish(raw):
        return None
    for verb in _SEND.finditer(said):
        head, rest = raw[:verb.start()].strip(" ,:"), raw[verb.end():].strip(" ,:")
        lead = _LEAD.match(fold(head) + " ")
        while lead:
            head = head[lead.end():].strip(" ,:") if lead.end() < len(head) else ""
            lead = _LEAD.match(fold(head) + " ") if head else None
        head = re.sub(r"[ ,]+(?:hãy|hay|thì|thi|nhớ|nho|tự động|tu dong|bạn|ban|giúp tôi|giup toi)$", "", head, flags=re.IGNORECASE)
        try:
            rule = parse_when(head, now)
        except (WhenError, ValueError):
            continue
        rest = rest[:len(_TAIL.sub("", fold(rest)))].strip(" ,")
        parts = [p for p in _AND.split(f"{rest}") if p.strip()]
        if rule.get("at") or not parts or len(rest) < 3:
            return None
        return rule, [_command(p.strip()) for p in parts[:4]]
    return None


def script_lines() -> list:
    from .script_jobs import lines
    return lines()


def _label(command: str) -> str:
    return re.sub(r"^/(?:research|fact) ", "", command).replace("/weather", "thời tiết").replace("/brief", "bản tin sáng").strip()


def natural(text: str, ctx, now=None) -> str | None:
    from .quick import Reply
    said = fold(" ".join((text or "").split())).strip(" .!?")
    if not said or "\n" in (text or "").strip():
        return None
    if _SHOW.fullmatch(said):
        return listing()
    if (found := _DROP.fullmatch(said)) and (ScheduleStore().list() or script_lines()):
        return _drop(found["name"])
    if not (found := _read(text, now)):
        return None
    rule, commands = found
    store = ScheduleStore()
    try:
        items = [store.add(rule, command, ctx.chat_id or 0, ctx.user_id or 0, now) for command in commands]
    except ValueError as exc:
        return Reply(f"{exc}", ok=False)
    from .background import nobody_listening
    note = nobody_listening(ctx)
    return Reply(f"📅 {items[0].when[:1].upper()}{items[0].when[1:]} tôi sẽ gửi: {', '.join(_label(c) for c in commands)}.\nLần tới: {fmt_at(items[0].next_at)}." + (f"\n{note}" if note else ""),
                 buttons=[[("✖ Bỏ lịch này", "/lich bo " + " ".join(i.id for i in items))], [("📋 Xem mọi lịch", "/lich")]])


def _drop(name: str) -> str:
    from .quick import Reply
    store = ScheduleStore()
    items, words = store.list(), fold(name).split()
    everything = fold(name) in {"het", "tat ca"}
    mine = [i for i in items if everything or i.id in words] or [i for i in items if all(w in fold(f"{i.command} {i.when} {_label(i.command)}") for w in words)]
    from .script_jobs import drop
    scripts = [] if mine else drop(name)
    if scripts:
        return f"✖ Đã bỏ lịch chạy: {', '.join(scripts)}. File vẫn còn nguyên."
    if not mine:
        return Reply(f"Không có lịch nào khớp «{name}».", buttons=[[(f"✖ {_label(i.command)[:32]}", f"/lich bo {i.id}")] for i in items[:6]], ok=False)
    for item in mine:
        store.remove(item.id)
    if everything:
        scripts += drop("het")
    return f"✖ Đã bỏ lịch: {', '.join(f'{_label(i.command)} ({i.when})' for i in mine)}{''.join(f', {s}' for s in scripts)}."


def listing() -> str:
    """Everything that will happen by itself."""
    from . import script_jobs, until, when_done
    from .agents.pc import watch
    from .quick import Reply
    from .reminders import _icon, store, when_text
    from .reminders import _label as what
    jobs, waiting = ScheduleStore().list(), store().list()
    lines = [f"- 📅 {i.when}: {_label(i.command)} (lần tới {fmt_at(i.next_at)})" for i in jobs]
    lines += [f"- {_icon(i.command)} {when_text(i.rule)}: {what(i.command)}" for i in waiting]
    lines += [line for _id, line in script_jobs.lines()]
    if until.load() or watch.load():
        lines += [f"- 👀 canh {line[2:]}" for line in when_done.listing().splitlines() if line.startswith("- ")]
    if not lines:
        return "Chưa có lịch, lời nhắc hay việc canh nào. Ví dụ: «mỗi sáng 7h gửi tôi tin công nghệ», «8h tối nhắc tôi uống thuốc»."
    return Reply("**Đang chờ chạy:**\n" + "\n".join(lines), buttons=[[(f"✖ {_label(i.command)[:32]}", f"/lich bo {i.id}")] for i in jobs[:5]] + ([[("Sửa lời nhắc", "/remind")]] if waiting else []))


def lich_command(arg: str, ctx) -> str:
    """/lich [câu | bo <id | tên>]"""
    arg = " ".join((arg or "").split())
    if not arg:
        return listing()
    if found := re.match(r"(?:bo|bỏ|xoa|xoá|xóa|huy|huỷ|hủy|del)\s+(.+)$", arg, re.IGNORECASE):
        return _drop(found[1])
    from .script_jobs import natural as script
    return script(arg, ctx) or natural(arg, ctx) or "Dùng: `/lich mỗi sáng 7h gửi tôi tin công nghệ` · `/lich` xem · `/lich bo <tên>`"
