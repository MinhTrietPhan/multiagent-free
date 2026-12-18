"""Reminders and timers in plain words, read by rules (0 requests).

    30 phút nữa nhắc tôi cho bé uống sữa          nhắc tôi 8h tối mai họp phụ huynh
    nhắc mình uống thuốc lúc 9h sáng mỗi ngày     45 phút nữa tắt video · 11h đêm tắt máy

A reminder sends its text; a timer does one fixed thing on this computer (``pc.ACTION_NAMES``) or opens what "mở …"
would open now. Both live in ``<data dir>/reminders.json`` (same store and lock as /schedule) and are delivered by
``hub.background`` while the Telegram bot or the VS Code panel runs. A late reminder is still sent (up to 12 hours);
a late timer is dropped: nobody wants the computer to shut down at the moment it wakes up.
"""
from __future__ import annotations

import json
import re
import unicodedata
from datetime import datetime, timedelta

from . import pc
from .memory.store import data_dir
from .schedules import DAY_NAMES, Schedule, ScheduleStore, WhenError, describe, fold, next_run, parse_when

MAX_ITEMS = 50
LATE_REMINDER = timedelta(hours=12)
LATE_TIMER = timedelta(minutes=3)
KEEP_RECENT = 30

HELP = ("Nhắc việc và hẹn giờ (0 request):\n"
        "- `/remind 30 phút nữa cho bé uống sữa` · hoặc nói \"8h tối mai nhắc tôi họp phụ huynh\"\n"
        "- `/remind 9h sáng mỗi ngày uống thuốc`\n"
        "- `/timer 45 phút tắt video` · `/timer 23h tắt máy` · khoá máy · cho máy ngủ · tắt tiếng · mở youtube …\n"
        "- `/remind` xem danh sách · `/remind xoá <id>`")


def store(path=None) -> ScheduleStore:
    return ScheduleStore(path or data_dir() / "reminders.json", limit=MAX_ITEMS, catchup=LATE_REMINDER)


# --------------------------------------------------------------------------- reading the time
_NUMBERS = {"nua": 0.5, "mot": 1, "hai": 2, "ba": 3, "bon": 4, "nam": 5, "sau": 6, "bay": 7, "tam": 8, "chin": 9,
            "muoi": 10, "half": 0.5, "a": 1, "an": 1, "one": 1, "two": 2}
_UNITS = {"giay": 1, "s": 1, "second": 1, "seconds": 1, "phut": 60, "p": 60, "m": 60, "min": 60, "mins": 60,
          "minute": 60, "minutes": 60, "tieng": 3600, "gio": 3600, "h": 3600, "hour": 3600, "hours": 3600,
          "ngay": 86400, "day": 86400, "days": 86400, "tuan": 604800, "week": 604800, "weeks": 604800}
_REL = re.compile(
    r"\b(?:(?P<pre>sau|trong|in|after)\s+(?:khoang\s+)?)?"
    r"(?P<num>\d+(?:[.,]\d+)?|" + "|".join(_NUMBERS) + r")\s*"
    r"(?P<unit>" + "|".join(sorted(_UNITS, key=len, reverse=True)) + r")(?![a-z])"
    r"(?:\s+(?P<half>ruoi)\b|\s*(?P<more>\d{1,2})(?:\s*(?:phut|p))?\b)?"
    r"(?:\s+(?P<post>nua|later)\b)?")


def relative(folded: str, loose: bool = False) -> tuple[timedelta, int, int] | None:
    """(delay, start, end) of "30 phút nữa" / "sau 1 tiếng rưỡi"; ``loose``: a bare "45 phút" counts too."""
    for match in _REL.finditer(folded):
        if not (match["pre"] or match["post"] or loose and match["unit"] not in {"h", "gio"}):
            continue                                   # "/timer 23h tắt máy" is a clock time, "/timer 45 phút" a delay
        number = _NUMBERS.get(match["num"])
        amount = number if number is not None else float(match["num"].replace(",", "."))
        seconds = amount * _UNITS[match["unit"]]
        if match["half"]:
            seconds += _UNITS[match["unit"]] / 2
        elif match["more"] and _UNITS[match["unit"]] == 3600:
            seconds += int(match["more"]) * 60
        if 0 < seconds <= 366 * 86400:
            return timedelta(seconds=seconds), match.start(), match.end()
    return None


_REPEAT = re.compile(r"\b(?:moi|hang|every|daily|weekly|each)\b")
_EXPLICIT = re.compile(r"\b(?:sang|trua|chieu|toi|dem|khuya|am|pm|hom|nay|mai|kia|morning|evening|night|afternoon)\b"
                       r"|\b0\d|\d{1,2}/\d{1,2}|\d(?:am|pm)\b")
_TIMEISH = re.compile(r"\d|\b(?:sang|trua|chieu|toi|dem|mai|thu|noon|morning|evening|tonight)\b")


def _absolute_rule(phrase: str, now: datetime) -> dict:
    """Rule for a clock phrase; without "mỗi …" it means one time: the next such moment."""
    text = re.sub(r"\b(sáng|trưa|chiều|tối|đêm) nay\b", r"\1 hôm nay", phrase, flags=re.IGNORECASE)
    text = re.sub(r"\b(sang|trua|chieu|toi|dem) nay\b", r"\1 hom nay", text, flags=re.IGNORECASE)
    rule = parse_when(text, now)
    folded = fold(phrase)
    if rule["kind"] in {"every", "cron"} or _REPEAT.search(folded) or rule.get("dom") and "thang" in folded:
        return rule
    hour, _minute = rule["times"][0]
    vague = 1 <= hour <= 11 and not _EXPLICIT.search(folded)           # "lúc 3h": 3h sáng or 15h, whichever comes first
    choices = [rule]
    if vague or rule["kind"] == "once" and 1 <= hour <= 11 and not re.search(
            r"\b(?:sang|am|morning)\b|\b0\d", folded):
        later = {**rule, "times": [[h + 12, m] for h, m in rule["times"] if h < 12]}
        choices.append(later)
    moments = [at for at in (next_run(r, now) for r in choices) if at is not None]
    if not moments:
        raise WhenError("Thời điểm đó đã qua.")
    return {"kind": "at", "at": (min(moments) if vague else moments[0]).isoformat(timespec="seconds")}


def find_time(text: str, now: datetime | None = None, loose: bool = False) -> tuple[dict, str] | None:
    """(rule, the sentence without its time phrase), or None when no time is named."""
    now = now or datetime.now()
    text = unicodedata.normalize("NFC", " ".join((text or "").split()))
    folded = fold(text)
    if len(folded) != len(text):                       # exotic characters: give up on keeping the accents aligned
        text = folded
    found = relative(folded, loose)
    if found:
        delay, start, end = found
        at = (now + delay).replace(microsecond=0)
        return {"kind": "at", "at": at.isoformat(timespec="seconds")}, _join(text[:start], text[end:])
    words, best = text.split(" "), None
    for start in range(len(words)):
        for end in range(len(words), start, -1):
            phrase = " ".join(words[start:end])
            if best and end - start <= best[2] - best[1] or not _TIMEISH.search(fold(phrase)):
                continue
            try:
                rule = _absolute_rule(phrase, now)
            except (WhenError, ValueError, KeyError, IndexError):
                continue
            best = (rule, start, end)
            break
    if best is None:
        return None
    rule, start, end = best
    # "nhắc tôi thứ 6 nộp báo cáo lúc 17h": the day stands apart from the hour
    clock = " ".join(words[start:end])
    for left in range(len(words)):
        if not _DAY_START.match(fold(" ".join(words[left:]))):
            continue
        for right in range(min(len(words), left + 8), left, -1):
            if left < end and right > start:
                continue
            try:
                both = _absolute_rule(" ".join(words[left:right]) + " " + clock, now)
            except (WhenError, ValueError, KeyError, IndexError):
                continue
            rest = [w for i, w in enumerate(words) if not (start <= i < end or left <= i < right)]
            head = sum(1 for i in range(start) if not left <= i < right)
            return both, _join(" ".join(rest[:head]), " ".join(rest[head:]))
    return rule, _join(" ".join(words[:start]), " ".join(words[end:]))


_DAY_START = re.compile(r"(?:thu [2-7hbtns]|chu nhat|cn\b|t[2-7]\b|ngay |moi |hang |mai\b|hom |cuoi tuan|sang |trua |chieu |"
                        r"toi (?:nay|mai|thu)|dem |\d{1,2}/\d{1,2}|every |tomorrow|monday|tuesday|wednesday|thursday|"
                        r"friday|saturday|sunday)")


def _join(left: str, right: str) -> str:
    left = re.sub(r"(?:^|\s)(?:lúc|vào|vao|luc|at|khi|hẹn|hen|là|tới|đến)\s*$", "", left.strip(" ,.;:|-"), flags=re.IGNORECASE)
    return " ".join(f"{left} {right.strip(' ,.;:|-')}".split())


# --------------------------------------------------------------------------- reading the sentence
_WHO = r"(?:tôi|toi|tớ|to|mình|minh|em|anh|chị|chi|bố|bo|mẹ|me|ba|má|con|cả nhà|ca nha|tụi mình|chúng tôi|me)"
_REMIND = re.compile(rf"(?:^|(?<=\s))(?:(?:hãy|nhớ|hay|nho|làm ơn|giúp tôi|bạn)\s+)?"
                     rf"(?:nhắc(?:\s+nhở)?(?:\s+(?:cho\s+)?{_WHO}\b)?|nhac\s+{_WHO}\b|remind\s+me|"
                     rf"(?:đặt|dat)\s+(?:báo thức|bao thuc|lời nhắc|loi nhac)|(?:báo thức|bao thuc))"
                     rf"(?:\s+(?:là|rằng|về việc|về|to|that|la|rang))?(?=\s|$|[,.:])", re.IGNORECASE)
_NOT_REMINDER = re.compile(r"\b(?:nhắc (?:lại|đến|tới)|nhac lai)\b", re.IGNORECASE)
_TIMER_WORD = re.compile(r"^(?:(?:hen|dat)(?: gio)?|timer|set timer)\b\s*(?:de\s+|cho\s+)?")
_TAIL = re.compile(r"\s*(?:\b(?:giup|giùm|dum|ho|nhe|nha|di|voi|a)\b\s*(?:toi|minh|em)?\s*)+[.! ]*$")
_PLAYING = r"(?:video|youtube|yt|nhac|phim|hoat hinh|bai hat|am thanh|clip|tv)"
_ACTIONS = [
    ("shutdown", re.compile(r"(?:tat|shut ?down|turn off) (?:cai )?(?:may(?: tinh| vi tinh)?|pc|laptop|computer)(?: di)?|shutdown")),
    ("lock", re.compile(r"(?:khoa|lock) (?:man hinh|may(?: tinh)?|pc|laptop|computer|screen)(?: lai)?|tat man hinh")),
    ("sleep", re.compile(r"(?:cho )?(?:may(?: tinh)?|pc|laptop)(?: di)? (?:ngu|sleep)|sleep (?:(?:cai )?may(?: tinh)?|pc|laptop|computer)|ngu (?:may|pc|laptop)(?: tinh)?|"
                          r"(?:dua|cho|bat|chuyen)(?: (?:may(?: tinh)?|pc|laptop))?(?: (?:vao|sang|qua))? che do (?:ngu|sleep)|sleep")),
    ("mute", re.compile(r"tat (?:tieng|am(?: luong)?)|mute")),
    ("pause", re.compile(rf"(?:tat|dung|ngung|tam dung|stop|pause)(?: cai)? {_PLAYING}(?: {_PLAYING})?(?: cua be| cho be| dang phat| hien tai| di| lai)*")),
]


def action_of(text: str) -> str | None:
    """The pc action a short phrase names as a whole ("tắt video", "khoá máy lại"), else None."""
    folded = _TAIL.sub("", fold(" ".join((text or "").split()))).strip(" .!")
    return next((name for name, pattern in _ACTIONS if pattern.fullmatch(folded)), None)


def _openable(text: str) -> bool:
    from .opener import parse_natural
    return parse_natural(text) is not None


_SHOW = re.compile(r"\bchiếu\b|\bchieu(?= (?:len|ra|phim|video|youtube)\b)", re.IGNORECASE)        # "chiếu phim" is not "buổi chiều"


def parse(text: str, now: datetime | None = None, mode: str = "") -> tuple[str, dict, str] | None:
    """("remind", rule, text) · ("do", rule, action) · ("open", rule, sentence), or None when the sentence is neither.
    ``mode``: "remind" / "timer" when the user typed the command, so the trigger words are not needed."""
    raw = unicodedata.normalize("NFC", " ".join((text or "").split()))
    if not raw or len(raw) > 400 or (not mode and ("?" in raw or len(raw.split()) > 40)):
        return None
    trigger = None if _NOT_REMINDER.search(raw) else _REMIND.search(raw)
    if not trigger:
        raw = _SHOW.sub("phát", raw)
    if trigger and mode != "timer":
        left, right = raw[:trigger.start()], raw[trigger.end():]
        found = find_time(f"{left} {right}", now)
        if found is None and mode:
            found = find_time(f"{left} {right}", now, loose=True)
        if found is None:
            return None
        rule, what = found
        if "bao thuc" in fold(trigger.group(0)):
            what = what or "Báo thức!"
        return ("remind", rule, _clean(what) or "Đến giờ rồi!")
    body = _TIMER_WORD.sub("", fold(raw)) if mode == "timer" or _TIMER_WORD.match(fold(raw)) else None
    named = body is not None
    if named:
        raw = raw[len(raw) - len(body):]
    found = find_time(raw, now, loose=named or bool(mode))
    if found is None:
        return None
    rule, what = found
    what = re.sub(r"^(?:thì|thi|hãy|để|rồi)\s+", "", what, flags=re.IGNORECASE).strip()
    action = action_of(what)
    if action and mode != "remind":
        return ("do", rule, action)
    if what and mode != "remind" and _openable(what):
        return ("open", rule, what)
    if mode == "remind" or mode == "timer" and what:
        return ("remind", rule, _clean(what) or "Đến giờ rồi!")
    if mode == "timer" or named and not what and "gio" in fold(text):
        return ("remind", rule, "Hết giờ!")
    return None


def _clean(text: str) -> str:
    text = re.sub(r"^(?:là|rằng|để|phải|về|việc)\s+", "", text.strip(" ,.;:|-"), flags=re.IGNORECASE)
    return text[:300]


# --------------------------------------------------------------------------- commands
def when_text(rule: dict, now: datetime | None = None) -> str:
    now = now or datetime.now()
    if rule.get("kind") != "at":
        return describe(rule)
    at = datetime.fromisoformat(rule["at"])
    days = (at.date() - now.date()).days
    day = {0: "hôm nay", 1: "ngày mai", 2: "ngày kia"}.get(days, f"{DAY_NAMES[at.weekday()]} {at:%d/%m}")
    return f"{at:%H:%M} {day}"


def _label(command: str) -> str:
    kind, _, value = command.partition("|")
    if kind == "do":
        return pc.ACTION_NAMES.get(value, value)
    return value


def _icon(command: str) -> str:
    return "⏰" if command.startswith("remind|") else "⏳"


def create(parsed: tuple[str, dict, str], ctx, now: datetime | None = None, where=None) -> str:
    from .background import nobody_listening
    from .quick import Reply
    kind, rule, value = parsed
    if kind != "remind" and not pc.enabled():
        return "Điều khiển máy đang tắt (HUB_PC=0 trong .env)."
    command = f"{kind}|{value}"
    try:
        item = (where or store()).add(rule, command, ctx.chat_id, ctx.user_id, now)
    except ValueError as exc:
        return str(exc).replace("/schedule del", "/remind xoá")
    when = when_text(rule, now)
    text = f"⏰ Sẽ nhắc lúc {when}: «{value}»" if kind == "remind" else f"⏳ Sẽ {_label(command)} lúc {when}."
    if warning := nobody_listening(ctx):
        text += f"\n{warning}"
    return Reply(text, buttons=[[("Huỷ", f"/remind xoá {item.id}")]])


def listing(where=None, now: datetime | None = None) -> str:
    from .quick import Reply
    items = (where or store()).list()
    if not items:
        return "Chưa có lời nhắc hay hẹn giờ nào.\n\n" + HELP
    lines = [f"- `{i.id}` {_icon(i.command)} {when_text(i.rule, now)} · {_label(i.command)}" for i in items]
    return Reply("\n".join(["**Đang chờ:**", *lines, "", "Xoá: `/remind xoá <id>`"]),
                 buttons=[[(f"Xoá {_label(i.command)[:24]}", f"/remind xoá {i.id}")] for i in items[:6]])


_DELETE = {"xoá", "xóa", "xoa", "huỷ", "hủy", "huy", "del", "delete", "rm"}


def remind_command(arg: str, ctx, now: datetime | None = None, mode: str = "remind") -> str:
    arg = " ".join((arg or "").split())
    head, _, rest = arg.partition(" ")
    if not arg or arg.casefold() in {"list", "ls", "danh sách"}:
        return listing(now=now)
    if head.casefold() in {"help", "?"}:
        return HELP
    if head.casefold() in _DELETE and (not rest or re.fullmatch(r"[0-9a-f]{6}", rest.strip())):
        if not rest:
            return "Dùng: `/remind xoá <id>` (xem id bằng `/remind`)."
        return "🗑 Đã huỷ." if store().remove(rest) else f"Không có mục nào mang id {rest}."
    if head == "lai" and re.fullmatch(r"[0-9a-f]{6} \d{1,4}", rest):          # the snooze buttons
        item_id, minutes = rest.split()
        text = _recent().get(item_id)
        if text is None:
            return "Lời nhắc đó đã cũ, hãy tạo lại bằng /remind."
        at = ((now or datetime.now()) + timedelta(minutes=int(minutes))).replace(microsecond=0)
        return create(("remind", {"kind": "at", "at": at.isoformat(timespec="seconds")}, text), ctx, now)
    if arg == "xong":
        return "👍 Đã xong."
    if arg == "huytatmay":
        return pc.cancel_shutdown()
    try:
        parsed = parse(arg, now, mode=mode)
    except ValueError as exc:
        return f"{exc}\n\n{HELP}"
    return create(parsed, ctx, now) if parsed else f"Chưa rõ thời gian.\n\n{HELP}"


def timer_command(arg: str, ctx, now: datetime | None = None) -> str:
    return remind_command(arg, ctx, now, mode="timer")


_NOW = re.compile(r"(?:ngay(?: bay gio| lap tuc)?|bay gio|luon)$")


def natural(text: str, ctx, now: datetime | None = None) -> str | None:
    """"30 phút nữa nhắc tôi …", "45 phút nữa tắt video"; and without a time: "khoá máy", "tắt máy tính"."""
    from .quick import Reply
    folded = fold(" ".join((text or "").split())).strip(" .!")
    if re.fullmatch(r"(?:huy|thoi|dung|khong)(?: viec| lenh)? (?:tat may|shutdown)(?: tinh)?(?: nua)?", folded):
        return pc.cancel_shutdown()
    action = action_of(_NOW.sub("", folded).strip())
    if action in {"lock", "sleep", "shutdown"}:
        done = pc.do(action)
        return Reply(done, buttons=[[("Huỷ tắt máy", "/remind huytatmay")]]) if action == "shutdown" else done
    parsed = parse(text, now)
    return create(parsed, ctx, now) if parsed else None


# --------------------------------------------------------------------------- when the time comes (hub.background)
def _recent_path():
    return data_dir() / "reminders_recent.json"


def _recent() -> dict[str, str]:
    try:
        found = json.loads(_recent_path().read_text(encoding="utf-8"))
        return found if isinstance(found, dict) else {}
    except (OSError, ValueError):
        return {}


def _remember(item: Schedule, text: str) -> None:
    recent = {**_recent(), item.id: text}
    keep = dict(list(recent.items())[-KEEP_RECENT:])
    _recent_path().write_text(json.dumps(keep, ensure_ascii=False), encoding="utf-8")


def due(now: datetime | None = None, where=None, do=None, open_sentence=None) -> list[tuple[Schedule, str]]:
    """Claim what is due: run the timers, return (item, text to deliver) for each."""
    from .opener import natural_reply
    from .quick import Reply
    now = now or datetime.now()
    out = []
    for item in (where or store()).due(now):
        kind, _, value = item.command.partition("|")
        late = now - getattr(item, "due_at", now)
        if kind == "remind":
            _remember(item, value)
            note = f"\n(Trễ {int(late.total_seconds() // 60)} phút: lúc đó bot chưa chạy.)" if late > LATE_TIMER else ""
            out.append((item, Reply(f"⏰ **Nhắc bạn:** {value}{note}", buttons=[
                [("✅ Xong", "/remind xong"), ("10 phút nữa", f"/remind lai {item.id} 10"),
                 ("1 tiếng nữa", f"/remind lai {item.id} 60")]])))
            continue
        if late > LATE_TIMER:
            out.append((item, f"⏳ Bỏ qua hẹn giờ «{_label(item.command)}» lúc {item.due_at:%H:%M}: lúc đó bot không chạy "
                              "hoặc máy đang ngủ."))
            continue
        try:
            done = (do or pc.do)(value) if kind == "do" else (open_sentence or natural_reply)(value)
        except Exception as exc:
            done = f"lỗi {type(exc).__name__}: {exc}"
        buttons = [[("Huỷ tắt máy", "/remind huytatmay")]] if value == "shutdown" else []
        out.append((item, Reply(f"⏳ Đến giờ {_label(item.command)}.\n{done or ''}".strip(), buttons=buttons)))
    return out
