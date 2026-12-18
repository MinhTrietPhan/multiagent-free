"""Tell the user something before they ask (0 requests): an event is near, an important mail came, the battery is low,
a disk is almost full.

    /alerts                              what is on
    /alerts tắt pin · bật pin            one kind: lịch, thư, pin, ổ đĩa (or tất cả)
    /alerts lịch 15 · pin 15 · ổ đĩa 20  minutes before, percent, free GB
    /alerts thư cô Lan, học phí          only mail whose sender or subject has one of these · "báo tôi khi có thư từ cô Lan"
    /alerts im 22h-7h · im tắt           quiet hours

Mail is not announced until the user names a sender or a word: every new mail would be noise. Quiet hours and the daily
limit hold back everything but calendar events, which the user placed at that hour. Each thing is announced once.
Settings: ``<data dir>/alerts.json``; what was announced: ``alerts_state.json``.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta

from .memory.store import data_dir
from .schedules import _FileLock, fold

KINDS = {"lich": "lịch", "thu": "thư", "pin": "pin", "o dia": "ổ đĩa"}
EVERY = {"lich": 60, "thu": 300, "pin": 120, "o dia": 1800}             # seconds between looks
MAX_PER_DAY, MAX_WORDS = 12, 12
DEFAULTS = {"off": [], "minutes": 30, "battery": 20, "free_gb": 10, "words": [], "quiet": [22, 7]}
HELP = ("Đổi: `/alerts tắt pin` · `/alerts bật pin` · `/alerts lịch 15` (phút) · `/alerts pin 15` (%) · "
        "`/alerts ổ đĩa 20` (GB) · `/alerts thư cô Lan, học phí` · `/alerts im 22h-7h` · `/alerts im tắt`")


# ----------------------------------------------------------------------------- what is kept
def _read(name: str, default: dict) -> dict:
    try:
        data = json.loads((data_dir() / name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    return {**default, **(data if isinstance(data, dict) else {})}


def _write(name: str, data: dict) -> None:
    path = data_dir() / name
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def settings() -> dict:
    return _read("alerts.json", DEFAULTS)


def _lock() -> _FileLock:
    return _FileLock(data_dir() / "alerts.lock")


def _claim_looks(now: datetime, kinds: list[str]) -> list[str]:
    """The kinds whose turn it is; the bot and VS Code share the file, so only one of them looks."""
    def waiting(state: dict) -> list[str]:
        looked = state.get("looked", {})
        return [k for k in kinds if not 0 <= now.timestamp() - looked.get(k, 0) < EVERY[k]]
    if not waiting(_read("alerts_state.json", {})):
        return []
    with _lock():
        state = _read("alerts_state.json", {})
        looked, due = state.setdefault("looked", {}), waiting(state)
        if due:
            looked.update({k: now.timestamp() for k in due})
            _write("alerts_state.json", state)
    return due


# ----------------------------------------------------------------------------- what can be announced
# Each look returns (messages, changes to the state). ``state`` is what earlier looks left.
def _calendar(now: datetime, chosen: dict, state: dict) -> tuple[list[str], dict]:
    from . import calendar_feed
    if not calendar_feed.configured():
        return [], {}
    told = {k: v for k, v in state.get("events", {}).items() if v >= f"{now - timedelta(days=1):%Y-%m-%dT%H:%M}"}
    out = []
    for event in calendar_feed.events_between(now, now + timedelta(minutes=chosen["minutes"], seconds=1)):
        key = f"{event['start']:%Y-%m-%dT%H:%M}|{event['title']}"
        if event["all_day"] or event["start"] <= now or key in told:
            continue
        told[key] = f"{event['start']:%Y-%m-%dT%H:%M}"
        left = max(1, round((event["start"] - now).total_seconds() / 60))
        out.append(f"📅 Còn {left} phút: **{event['title']}** lúc {event['start']:%H:%M}"
                   + (f" · {event['where']}" if event["where"] else ""))
    return out, {"events": told}


def _has(words: list[str], text: str) -> bool:
    folded = fold(text)
    return any(re.search(rf"(?<!\w){re.escape(fold(w))}(?!\w)", folded) for w in words)


def _mail(now: datetime, chosen: dict, state: dict) -> tuple[list[str], dict]:
    from . import mailbox
    if not mailbox.configured() or not chosen["words"]:
        return [], {}
    try:
        fresh, last = mailbox.newer_than(state.get("mail_last"), now)
    except mailbox.MailError as exc:
        return ([] if state.get("mail_failed") else [f"📭 Không canh được thư mới: {exc}"]), {"mail_failed": True}
    hits = [r for r in fresh if _has(chosen["words"], f"{r['from']} {r['address']} {r['subject']}")]
    lines = [f"- **{r['subject'][:110]}** · {r['from'][:60]}" for r in hits[:5]]
    if len(hits) > 5:
        lines.append(f"… và {len(hits) - 5} thư nữa")
    text = ["📬 Có thư bạn đang chờ:\n" + "\n".join(lines) + "\nXem: /mail"] if hits else []
    return text, {"mail_last": last, "mail_failed": False}


def _battery(_now, chosen: dict, state: dict, measure=None) -> tuple[list[str], dict]:
    n = (measure or _numbers)()
    level = n.get("battery")
    if level is None:
        return [], {}
    if n.get("charging") or level > chosen["battery"] + 5:
        return [], {"battery_told": False}
    if level > chosen["battery"] or state.get("battery_told"):
        return [], {}
    return [f"🔋 Pin máy tính còn {level}%, chưa cắm sạc."], {"battery_told": True}


def _numbers() -> dict:
    from .status import numbers
    return numbers()


def _disks(_now, chosen: dict, state: dict, measure=None) -> tuple[list[str], dict]:
    from .status import fixed_drives
    told, out = set(state.get("disks_told", [])), []
    for drive, free, total in (measure or fixed_drives)():
        limit = min(chosen["free_gb"], total * 0.15)                     # a small drive is not "almost full" for ever
        if free >= limit * 1.3:
            told.discard(drive)
        elif free < limit and drive not in told:
            told.add(drive)
            out.append(f"💽 Ổ {drive} sắp đầy: còn {free:.1f}/{total:.0f} GB.")
    return out, {"disks_told": sorted(told)}


LOOKS = {"lich": _calendar, "thu": _mail, "pin": _battery, "o dia": _disks}


def quiet(now: datetime, hours) -> bool:
    if not hours or hours[0] == hours[1]:
        return False
    first, last = hours
    return first <= now.hour < last if first < last else now.hour >= first or now.hour < last


def due(now: datetime | None = None, looks=None) -> list[str]:
    """Look at what is due and return the new messages; each is given once."""
    now = now or datetime.now()
    chosen, looks = settings(), looks or LOOKS
    held = quiet(now, chosen["quiet"])
    today = f"{now:%Y-%m-%d}"
    sent = _read("alerts_state.json", {}).get("sent", {}).get(today, 0)
    if sent >= MAX_PER_DAY:
        held = True
    kinds = [k for k in looks if k not in chosen["off"] and (k == "lich" or not held)]
    out: list[str] = []
    failed: Exception | None = None
    for kind in _claim_looks(now, kinds):
        try:
            messages, changes = looks[kind](now, chosen, _read("alerts_state.json", {}))
        except Exception as exc:                                    # one source that fails must not silence the others
            failed = exc
            continue
        if not messages and not changes:
            continue
        with _lock():
            state = _read("alerts_state.json", {})
            count = state.get("sent", {}).get(today, 0) + (len(messages) if kind != "lich" else 0)
            _write("alerts_state.json", {**state, **changes, "sent": {today: count}})
        out += messages
    if failed is not None and not out:
        raise failed
    return out


# ----------------------------------------------------------------------------- /alerts
def _kind(text: str) -> str | None:
    text = fold(text).strip()
    names = {"lich": "lich", "calendar": "lich", "thu": "thu", "mail": "thu", "email": "thu", "pin": "pin", "battery": "pin",
             "o dia": "o dia", "o cung": "o dia", "dia": "o dia", "disk": "o dia"}
    return names.get(text)


def _overview(chosen: dict, title: str = "🔔 **Chủ động báo**") -> str:
    from . import calendar_feed, mailbox
    from .quick import Reply
    details = {
        "lich": f"trước {chosen['minutes']} phút" + ("" if calendar_feed.configured() else " (chưa kết nối lịch, xem /calendar)"),
        "thu": (f"khi người gửi hoặc tiêu đề có: {', '.join(chosen['words'])}" if chosen["words"] else
                "chưa chọn thư nào, ví dụ `/alerts thư cô Lan, học phí`") + ("" if mailbox.configured() else " (chưa kết nối email, xem /mail)"),
        "pin": f"khi còn {chosen['battery']}% mà chưa cắm sạc",
        "o dia": f"khi ổ còn dưới {chosen['free_gb']} GB"}
    lines = [f"- {'🔕' if k in chosen['off'] else '✅'} {KINDS[k].capitalize()}: {'đang tắt' if k in chosen['off'] else details[k]}"
             for k in KINDS]
    hours = chosen["quiet"]
    lines.append(f"- 🌙 Giờ im lặng: {hours[0]}h–{hours[1]}h (lịch vẫn báo)" if hours else "- 🌙 Không có giờ im lặng")
    buttons = [(f"{'Bật' if k in chosen['off'] else 'Tắt'} {KINDS[k]}", f"/alerts {'bật' if k in chosen['off'] else 'tắt'} {KINDS[k]}")
               for k in KINDS]
    return Reply(f"{title}\n" + "\n".join(lines) + f"\n\n{HELP}", buttons=[buttons[:2], buttons[2:]])


def alerts_command(arg: str, _ctx) -> str:
    arg = " ".join((arg or "").split())
    chosen = settings()
    if not arg:
        return _overview(chosen)
    folded = fold(arg)
    switch = re.fullmatch(r"(bat|on|tat|off) (.+)", folded)
    if switch and (_kind(switch[2]) or switch[2] in {"tat ca", "het", "all"}):
        kinds = [_kind(switch[2])] if _kind(switch[2]) else list(KINDS)
        off = set(chosen["off"]) - set(kinds) if switch[1] in {"bat", "on"} else set(chosen["off"]) | set(kinds)
        chosen["off"] = [k for k in KINDS if k in off]
    elif hours := re.fullmatch(r"im (?:lang )?(?:tu )?(\d{1,2})(?:h|:00)?\s*(?:-|–|den|toi)\s*(\d{1,2})(?:h|:00)?", folded):
        if int(hours[1]) > 24 or int(hours[2]) > 24:
            return "Giờ phải từ 0 đến 24, ví dụ `/alerts im 22h-7h`."
        chosen["quiet"] = [int(hours[1]) % 24, int(hours[2]) % 24]
    elif folded in {"im tat", "im lang tat", "tat im", "tat im lang", "bo im lang"}:
        chosen["quiet"] = []
    elif number := re.fullmatch(r"(lich|pin|o dia|o cung)(?: truoc| duoi| con)? (\d{1,3})(?: ?(?:phut|%|gb))?", folded):
        key, low, high = {"lich": ("minutes", 1, 600), "pin": ("battery", 5, 90)}.get(_kind(number[1]), ("free_gb", 1, 500))
        if not low <= int(number[2]) <= high:
            return f"Số phải từ {low} đến {high}."
        chosen[key] = int(number[2])
        chosen["off"] = [k for k in chosen["off"] if k != _kind(number[1])]
    elif re.match(r"(?:thu|mail|email) .", folded):
        rest = arg.split(" ", 1)[1]
        if fold(rest) in {"xoa", "bo", "tat ca xoa", "xoa het"}:
            chosen["words"] = []
        else:
            chosen["words"] = [w.strip()[:60] for w in re.split(r"[,;]", rest) if w.strip()][:MAX_WORDS]
            chosen["off"] = [k for k in chosen["off"] if k != "thu"]
    else:
        return HELP
    _write("alerts.json", chosen)
    return _overview(chosen, "🔔 **Đã đổi**")


_SWITCH = re.compile(r"(?P<do>bat|tat|dung) (?:thong bao|canh bao|chu dong bao|bao) (?P<what>lich|thu|mail|email|pin|o dia|o cung|tat ca)(?: (?:di|nhe|nha|giup toi|cho toi))?")
_MAIL = re.compile(r"(?:bao|nhac|thong bao)(?: cho)? (?:toi|minh)? ?(?:khi|neu|luc)(?: nao)? (?:co|nhan duoc) (?:e?mail|thu)(?: moi)? "
                   r"(?:tu|cua|ve|co chu) (?P<who>.{2,60})")


def natural(text: str, ctx) -> str | None:
    plain = " ".join((text or "").split()).strip(" .!?")
    folded = fold(plain)
    if found := _SWITCH.fullmatch(folded):
        return alerts_command(f"{'bật' if found['do'] == 'bat' else 'tắt'} {found['what']}", ctx)
    if found := _MAIL.fullmatch(folded):
        # fold() keeps one character per letter of composed text, so the same positions give the words as typed
        import unicodedata
        plain = unicodedata.normalize("NFC", plain)
        who = (plain[found.start("who"):] if len(fold(plain)) == len(plain) else found["who"]).strip("\"'«»“” ")
        words = settings()["words"]
        if not _has(words, who):
            words = [*words, who][-MAX_WORDS:]
        return alerts_command("thư " + ", ".join(words), ctx)
    return None
