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

from . import activity, intent, pc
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
    return ScheduleStore(path or data_dir() / "reminders.json", limit=MAX_ITEMS, catchup=LATE_REMINDER, told=timedelta(hours=20))


# --------------------------------------------------------------------------- reading the time
_NUMBERS = {"nua": 0.5, "mot": 1, "hai": 2, "ba": 3, "bon": 4, "nam": 5, "sau": 6, "bay": 7, "tam": 8, "chin": 9,
            "muoi": 10, "half": 0.5, "a": 1, "an": 1, "one": 1, "two": 2}
_UNITS = {"giay": 1, "s": 1, "second": 1, "seconds": 1, "phut": 60, "p": 60, "m": 60, "min": 60, "mins": 60,
          "minute": 60, "minutes": 60, "tieng": 3600, "gio": 3600, "h": 3600, "hour": 3600, "hours": 3600,
          "ngay": 86400, "day": 86400, "days": 86400, "tuan": 604800, "week": 604800, "weeks": 604800}
_REL = re.compile(
    r"\b(?:(?P<pre>sau|trong|in|after)\s+(?:khoang\s+)?)?"
    r"(?P<num>\d+(?:[.,]\d+)?|(?:" + "|".join(_NUMBERS) + r")(?![a-z]))\s*"
    r"(?P<unit>" + "|".join(sorted(_UNITS, key=len, reverse=True)) + r")(?![a-z])"
    r"(?:\s+(?P<half>ruoi)\b|\s*(?P<more>\d{1,2})(?:\s*(?:phut|p))?\b)?"
    r"(?:\s+(?P<post>nua|later)\b)?")


def relative(folded: str, loose: bool = False, raw: str = "") -> tuple[timedelta, int, int] | None:
    """(delay, start, end) of "30 phút nữa" / "sau 1 tiếng rưỡi"; ``loose``: a bare "45 phút" counts too."""
    for match in _REL.finditer(folded):
        if match["pre"] in {"sau", "in", "trong"} and not match["post"] and _is_clock(folded, match, raw):
            continue                                   # "sau 23h", "sau 5h chiều": from that moment on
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


def _is_clock(folded: str, match: re.Match, raw: str = "") -> bool:
    if re.search(r"\b(?:tuan|thang|nam|hom|lan|bai|phan)\s+$", folded[:match.start()]):
        return True                                    # "tuần sau 9h"
    if match["unit"] not in {"h", "gio"}:
        return False
    return match["num"].isdigit() and int(match["num"]) >= 13 or bool(
        re.match(r"\s*(?:sang|trua|chieu|dem|khuya|evening|am|pm)\b", folded[match.end():])
        or re.match(r"\s*(?:tối|toi)\b", raw[match.end():].casefold()))             # not "tôi"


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
    if rule["kind"] == "once" and now.hour >= 5 and re.search(r"\b(?:dem|khuya) nay\b", folded) and all(h < 5 for h, _m in rule["times"]):
        rule = {**rule, "date": (now.date() + timedelta(days=1)).isoformat()}      # "1h đêm nay": tonight, past midnight
    if rule["kind"] in {"every", "cron"} or _REPEAT.search(folded) or rule.get("dom") and "thang" in folded or rule.get("step") \
            or len(rule.get("days") or []) > 2:                       # "thứ 2 đến thứ 6"
        return rule
    if len(rule["times"]) > 1:                                         # "lúc 18h và 21h", once: a reminder for each
        each = sorted(filter(None, (next_run({**rule, "times": [t]}, now) for t in rule["times"])))
        if not each:
            raise WhenError("Thời điểm đó đã qua.")
        return {"kind": "at", "at": each[0].isoformat(timespec="seconds"), "also": [a.isoformat(timespec="seconds") for a in each[1:]]}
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


_TENS = {"hai": 20, "ba": 30, "bon": 40, "nam": 50, "sau": 60, "bay": 70, "tam": 80, "chin": 90}
_ONES = {"mot": 1, "hai": 2, "ba": 3, "bon": 4, "tu": 4, "nam": 5, "lam": 5, "sau": 6, "bay": 7, "tam": 8, "chin": 9}
_SPELLED = {"một": 1, "hai": 2, "bốn": 4, "năm": 5, "sáu": 6, "bảy": 7, "bẩy": 7, "tám": 8, "chín": 9}


def _in_digits(text: str) -> str:
    """"hai mươi lăm phút" → "25 phút", "1/2 tiếng" → "nửa tiếng", "9 giờ kém 10" → "8h50": ways to say a time the rules
    below do not know. "sau mười phút" stays "after ten minutes" (only "sáu mươi" is sixty)."""
    words, out, i = text.split(" "), [], 0
    while i < len(words):
        folded = [fold(w) for w in words[i:i + 4]] + ["", "", "", ""]
        used = value = 0
        if folded[0] in _TENS and words[i].casefold() != "sau" and folded[1] in {"muoi", "chuc"} and words[i + 1].casefold() != "mười":
            used, value = 2, _TENS[folded[0]]
        elif folded[0] == "muoi":
            used, value = 1, 10
        if used and folded[used] in _ONES and folded[used + 1] in _UNITS:
            used, value = used + 1, value + _ONES[folded[used]]
        if not used and folded[1] in {"gio", "giờ"} and words[i].casefold() in _SPELLED:
            used, value = 1, _SPELLED[words[i].casefold()]
        if used and folded[used] in {"giay", "phut", "tieng", "gio", "ngay", "tuan"}:
            out.append(str(value))
            i += used
        else:
            out.append(words[i])
            i += 1
    text = " ".join(out)
    text = re.sub(r"\b(?:ngày|ngay|mỗi ngày|moi ngay) (?:một|mot|1) (?:lần|lan)\b", "mỗi ngày", text, flags=re.IGNORECASE)
    text = re.sub(r"\b1/2 (?=(?:tiếng|tieng|giờ|gio)\b)", "nửa ", text, flags=re.IGNORECASE)
    text = re.sub(r"(?<=\d)['’](?= )", " phút", text)
    text = re.sub(r"\b(?:nửa đêm|nua dem)\b", "0h", text, flags=re.IGNORECASE)
    return re.sub(r"\b(\d{1,2}) ?(?:h|giờ|gio) ?(?:kém|kem) (\d{1,2})(?: phút| phut)?\b",
                  lambda m: f"{(int(m[1]) - 1) or 12}h{60 - int(m[2]):02d}" if 0 < int(m[1]) < 24 and 0 < int(m[2]) < 60 else m[0], text, flags=re.IGNORECASE)


# Words of time right beside the phrase that was read, which it did not cover: "ngày 31 | tháng 2", "mỗi | 2 tuần"
_MORE_AFTER = re.compile(r"^(?:(?:ngay )?mai\b|(?:hom )?nay\b|thang (?:\d|sau|toi\b)|tuan (?:sau|toi|nay)\b|nam (?:sau|toi|\d{4})\b|\d+ (?:ngay|tuan|thang|nam)\b|kem \d|(?:va|,|hoac) (?:luc )?\d{1,2} ?(?:h|gio)\b)")
_MORE_BEFORE = re.compile(r"^(?:(?:vao|luc|den|toi|cu|moi) )*(?:(?:ngay )?\d{1,2} thang \d+|thang (?:\d+|sau|toi)|tuan (?:sau|toi)|nam (?:sau|toi|\d{4})|nam|ngay \d+|\d+ (?:tuan|thang|nam))$|(?:^|\s)\d{1,2} ?(?:h|gio)\d{0,2}$|^(?:moi|cu) \d+$|\b(?:hom|sang|trua|chieu|toi|dem) nay$")
_MORE_ANYWHERE = re.compile(r"\btruoc (?:do )?\d+ ?(?:phut|p|tieng|gio|ngay)\b|\b(?:va|roi) (?:luc )?\d{1,2} ?(?:h|gio)\b")


def _covered(left: str, right: str) -> bool:
    """Did the phrase that was read hold everything said about the time? A half-read time sets the wrong moment."""
    left, right = (" ".join(fold(side).split()).strip(" ,.;:") for side in (left, right))
    return not (_MORE_AFTER.search(right) or _MORE_BEFORE.search(left) or _MORE_ANYWHERE.search(f"{left} {right}"))


_LIGHT = {"độ", "ánh", "diện", "nền", "hình", "chiếu", "đủ", "toả", "tỏa"}                  # "độ sáng", "chế độ tối", "giao diện sáng"


def _time_words(words: list[str]) -> list[str]:
    """The words with those that only look like a time without their accents taken out: "dịch sang tiếng anh" is no morning,
    "giảm độ sáng" neither, "tôi" no evening. A sentence typed without accents stays as it is."""
    low = [w.casefold().strip(".,;:!") for w in words]
    if all(w == fold(w) for w in low):
        return words
    out = []
    for i, word in enumerate(low):
        before, after = low[i - 1] if i else "", low[i + 1] if i + 1 < len(low) else ""
        near = re.search(r"\d|^(?:giờ|gio|phút|phut|rưỡi|ruoi|mỗi|moi|buổi|buoi)$", before) or after in {"mai", "nay", "hôm", "hom", "sớm", "som", "chủ", "chu", "thứ", "thu"}
        out.append("·" if word == "tôi" or word == "sang" and not near or word in {"sáng", "tối"} and before in _LIGHT else words[i])
    return out


def find_time(text: str, now: datetime | None = None, loose: bool = False) -> tuple[dict, str] | None:
    """(rule, the sentence without its time phrase), or None when no time is named."""
    now = now or datetime.now()
    text = _in_digits(unicodedata.normalize("NFC", " ".join((text or "").split())))
    folded = fold(text)
    if len(folded) != len(text):                       # exotic characters: give up on keeping the accents aligned
        text = folded
    found = relative(folded, loose, text)
    if found:
        delay, start, end = found
        at = (now + delay).replace(microsecond=0)
        return {"kind": "at", "at": at.isoformat(timespec="seconds")}, _join(text[:start], text[end:])
    words, best = text.split(" "), None
    timed = _time_words(words)
    for start in range(len(words)):
        for end in range(len(words), start, -1):
            phrase = " ".join(timed[start:end])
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
    clock = " ".join(timed[start:end])
    for left in range(len(words)):
        if not _DAY_START.match(fold(" ".join(timed[left:]))):
            continue
        for right in range(min(len(words), left + 8), left, -1):
            if left < end and right > start or fold(" ".join(words[left:right])) in {"tuan", "ngay", "moi", "hang", "cach", "thang"}:
                continue
            try:
                both = _absolute_rule(" ".join(timed[left:right]) + " " + clock, now)
            except (WhenError, ValueError, KeyError, IndexError):
                continue
            if not _covered(" ".join(words[:min(start, left)]), " ".join(words[max(end, right):])) \
                    or not _covered("", " ".join(words[min(end, right):max(start, left)])):
                return None
            rest = [w for i, w in enumerate(words) if not (start <= i < end or left <= i < right)]
            head = sum(1 for i in range(start) if not left <= i < right)
            return both, _join(" ".join(rest[:head]), " ".join(rest[head:]))
    if not _covered(" ".join(words[:start]), " ".join(words[end:])):
        return None
    return rule, _join(" ".join(words[:start]), " ".join(words[end:]))


_DAY_START = re.compile(r"(?:thu [2-7hbtns]|chu nhat|cn\b|t[2-7]\b|ngay |tuan (?:sau|toi)\b|cach ngay|mot\b|\d{1,2} thang \d|thang \d+ ngay |moi |hang |mai\b|hom |cuoi tuan|sang |trua |chieu |"
                        r"toi (?:nay|mai|thu)|dem |\d{1,2}/\d{1,2}|every |tomorrow|monday|tuesday|wednesday|thursday|"
                        r"friday|saturday|sunday)")


def _join(left: str, right: str) -> str:
    left = re.sub(r"(?:^|\s)(?:lúc|vào|vao|luc|at|khi|hẹn|hen|là|tới|đến|sau|khoảng|khoang|tầm|tam)\s*$", "", left.strip(" ,.;:|-"), flags=re.IGNORECASE)
    return " ".join(f"{left} {right.strip(' ,.;:|-')}".split())


# --------------------------------------------------------------------------- reading the sentence
_WHO = r"(?:tôi|toi|tớ|to|mình|minh|em|anh|chị|chi|bố|bo|mẹ|me|ba|má|con|cả nhà|ca nha|tụi mình|chúng tôi|me)"
_REMIND = re.compile(rf"(?:^|(?<=\s))(?:(?:hãy|nhớ|hay|nho|làm ơn|giúp tôi|bạn)\s+)?"
                     rf"(?:nhắc(?:\s+nhở)?(?:\s+(?:cho\s+)?{_WHO}\b)?|nhac\s+{_WHO}\b|remind\s+me|"
                     rf"(?:đặt|dat)\s+(?:báo thức|bao thuc|lời nhắc|loi nhac)|(?:báo thức|bao thuc))"
                     rf"(?:\s+(?:là|rằng|về việc|về|to|that|la|rang))?(?=\s|$|[,.:])", re.IGNORECASE)
_NOT_REMINDER = re.compile(r"\b(?:nhắc (?:lại|đến|tới)|nhac lai)\b", re.IGNORECASE)
_TIMER_WORD = re.compile(r"^(?:(?:hen|dat)(?: gio)?|timer|set timer)\b\s*(?:de\s+|cho\s+)?")
_TAIL = re.compile(r"\s*(?:\b(?:giup|gium|dum|ho|nhe|nha|di|voi|a|luon|cho)\b\s*(?:toi|minh|em)?\s*)+[.! ]*$")
_PLAYING = r"(?:video|youtube|yt|nhac|phim|hoat hinh|bai hat|am thanh|clip|tv)"
_ACTIONS = [
    ("shutdown", re.compile(r"(?:tat|shut ?down|turn off) (?:cai )?(?:may(?: tinh| vi tinh)?|pc|laptop|computer)(?: di)?|shutdown")),
    ("restart", re.compile(r"(?:khoi dong lai|restart|reboot)(?: cai)? (?:may(?: tinh| vi tinh)?|pc|laptop|computer|windows)|reboot")),
    ("hibernate", re.compile(r"(?:cho )?(?:may(?: tinh)?|pc|laptop) (?:ngu dong|hibernate)|hibernate")),
    ("lock", re.compile(r"(?:khoa|lock) (?:man hinh|may(?: tinh)?|pc|laptop|computer|screen)(?: lai)?|tat man hinh")),
    ("sleep", re.compile(r"(?:cho )?(?:may(?: tinh)?|pc|laptop)(?: di)? (?:ngu|sleep)|sleep (?:(?:cai )?may(?: tinh)?|pc|laptop|computer)|ngu (?:may|pc|laptop)(?: tinh)?|"
                          r"(?:dua|cho|bat|chuyen)(?: (?:may(?: tinh)?|pc|laptop))?(?: (?:vao|sang|qua))? che do (?:ngu|sleep)|sleep")),
    ("mute", re.compile(r"tat (?:tieng|am(?: luong)?)|mute")),
    ("pause", re.compile(rf"(?:tat|dung|ngung|tam dung|stop|pause)(?: cai)? {_PLAYING}(?: {_PLAYING})?(?: cua be| cho be| dang phat| hien tai| di| lai)*")),
]


_POWER = {"lock", "sleep", "shutdown", "restart", "hibernate"}


def action_of(text: str) -> str | None:
    """The pc action a short phrase names as a whole ("tắt video", "khoá máy lại"), else None."""
    folded = _TAIL.sub("", fold(" ".join((text or "").split()))).strip(" .!")
    return next((name for name, pattern in _ACTIONS if pattern.fullmatch(folded)), None)


def _openable(text: str) -> bool:
    from .opener import parse_natural
    return parse_natural(text) is not None


_SHOW = re.compile(r"\bchiếu\b|\bchieu(?= (?:len|ra|phim|video|youtube)\b)", re.IGNORECASE)        # "chiếu phim" is not "buổi chiều"


_NOT_FOR_ME = re.compile(r"\b(?:dung|khong|ko|khong can|khoi|khoi can|chang|chua|quen|quen khong|tung|vua|da|hay|cu|lai)(?: phai| co| duoc)?$")
_PAST = re.compile(r"\b(?:hom qua|hom truoc|hom kia|hoi nay|luc nay|ban nay|vua (?:nay|roi)|tuan truoc|thang truoc|sang nay da|ngay xua)\b|^(?:sao|tai sao|vi sao|ai|neu)\b")
_SOMEONE = re.compile(r"^(?:(?:me|bo|ba|ma|vo|chong|sep|co|thay|ong|co giao|thay giao|giao vien|bac si|no|ho|nguoi ta|khach|lop truong|bai hat|cau hat|phim|google|dien thoai|"
                      r"(?:anh|chi|ban|em|ong|ba|co) (?:ay|do|ta|kia)|ban (?:toi|minh)|dong nghiep)(?: (?:toi|minh|em|anh|chi|cu|hay|lai|co|bao|noi|vua|da|moi|se|dang|trai|gai))*)$")


def _reported(left: str, whole: str, now: datetime) -> bool:
    """"mẹ nhắc tôi 8h phải về nhà", "sao 8h không nhắc tôi", "bạn quên nhắc tôi": about a reminder, not a wish for one."""
    if intent.asks_or_tells(whole) or re.search(r"(?:^|\s)(?:đừng|chớ)\s", left.casefold() + " "):
        return True
    folded = " ".join(fold(left).split()).strip(" ,.")
    if _PAST.search(folded) or _NOT_FOR_ME.search(folded):
        return True
    found = find_time(left, now) if folded else None
    return bool(_SOMEONE.match(" ".join(fold(found[1]).split()) if found else folded))


_EARLY = re.compile(r"[ ,]*\btrước\s+(?:đó\s+)?(?:khoảng\s+)?(?P<n>\d{1,3}|nửa|một|hai|ba)\s*(?P<unit>phút|p|tiếng|giờ|h|ngày)\b(?!\s+nữa)|[ ,]*\btruoc\s+(?:do\s+)?(?P<n2>\d{1,3})\s*(?P<unit2>phut|p|tieng|gio|h|ngay)\b(?!\s+nua)", re.IGNORECASE)


def _early(text: str, now: datetime) -> tuple[str, dict, str] | None:
    """"nhắc tôi đi họp trước 30 phút, họp lúc 3h chiều mai": the moment of the thing itself, less that much."""
    found = _EARLY.search(text)
    if not found:
        return None
    n, unit = fold(found["n"] or found["n2"]), fold(found["unit"] or found["unit2"])
    amount = _NUMBERS.get(n) or float(n)
    early = timedelta(minutes=amount * {"phut": 1, "p": 1, "ngay": 1440}.get(unit, 60))
    rest = parse(f"{text[:found.start()]} {text[found.end():]}", now)
    if not rest or rest[0] != "remind" or not rest[1].get("at"):
        return None
    when = datetime.fromisoformat(rest[1]["at"])
    if when - early <= now:
        return None
    what = list(dict.fromkeys(p.strip(" ,.") for p in rest[2].split(",") if p.strip(" ,.")))
    what = [re.sub(r"^khi ", "", w, flags=re.IGNORECASE) for w in what]
    what = [w for w in what if not any(w != other and fold(w) in fold(other) for other in what)]              # "đi họp, họp"
    said = f"{found['n'] or found['n2']} {found['unit'] or found['unit2']}"
    return "remind", {"kind": "at", "at": (when - early).isoformat(timespec="seconds")}, _clean(f"{', '.join(what)} (lúc {when:%H:%M}, còn {said})")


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
        if not mode and _reported(left + (" bạn" if fold(trigger.group(0)).startswith("ban ") else ""), raw, now or datetime.now()):
            return None
        if _EARLY.search(raw):
            return _early(raw, now or datetime.now())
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
    text = re.sub(r"^(?:này|nay|tới|sau) (?=\S+ )", "", text.strip(" ,.;:|-"), flags=re.IGNORECASE)     # "thứ 6 này … họp nhóm"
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
    if rule.get("also"):                                                  # "lúc 18h và 21h", once
        each = [create((kind, {"kind": "at", "at": at}, value), ctx, now, where) for at in (rule["at"], *rule["also"])]
        return Reply("\n".join(each), buttons=[row for one in each for row in getattr(one, "buttons", [])])
    if kind != "remind" and not pc.enabled():
        return "Điều khiển máy đang tắt (HUB_PC=0 trong .env)."
    command = f"{kind}|{value}"
    try:
        item = (where or store()).add(rule, command, ctx.chat_id, ctx.user_id, now)
    except ValueError as exc:
        return str(exc).replace("/schedule del", "/remind xoá")
    when = when_text(rule, now)
    at = when if when[:1].isalpha() else f"lúc {when}"                # "mỗi ngày lúc 20:00" | "lúc 20:00 hôm nay"
    text = f"⏰ Sẽ nhắc {at}: «{value}»" if kind == "remind" else f"⏳ Sẽ {_label(command)} {at}."
    if warning := nobody_listening(ctx):
        text += f"\n{warning}"
    return Reply(text, buttons=[[("Huỷ", f"/remind xoá {item.id}")]])


def listing(where=None, now: datetime | None = None) -> str:
    from .quick import Reply
    items = (where or store()).list()
    if not items:
        return "Chưa có lời nhắc hay hẹn giờ nào. Đặt bằng câu thường, ví dụ «8h tối mai nhắc tôi họp phụ huynh», «45 phút nữa tắt video»."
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
    if arg == "datlai":
        return _bring_back(ctx, now)
    if arg == "huytatmay":
        return pc.cancel_shutdown()
    try:
        parsed = parse(arg, now, mode=mode)
    except ValueError as exc:
        return str(exc)
    example = "«45 phút nữa tắt video»" if mode == "timer" else "«8h tối mai nhắc tôi họp phụ huynh»"
    return create(parsed, ctx, now) if parsed else f"Chưa rõ thời gian. Nói kèm lúc nào nhé, ví dụ {example}."


def timer_command(arg: str, ctx, now: datetime | None = None) -> str:
    return remind_command(arg, ctx, now, mode="timer")


_NOW = re.compile(r"(?:ngay(?: bay gio| lap tuc)?|bay gio|luon)$")


_LEAD = r"(?:(?:a|u|uh|um|o|ua|ok|oke|ma|roi|the|vay|thoi|nay|em|ban|oi|nham|xin loi)[ ,]+)*"
_END = r"(?:[ ,]+(?:nua|di|nhe|nha|luon|giup|gium|dum|toi|minh|cho|a|do|nay|kia|vua (?:dat|hen|roi|nay)|hoi nay|luc nay|roi|dau))*"
_CANCEL = re.compile(rf"^{_LEAD}(?:khoi(?: can| phai)?|khong can|khong phai|huy(?: bo)?|bo|xoa|dung|khong)(?: cai| viec| lenh| lich)? "
                     rf"(?P<what>nhac(?: nho| viec)?(?: toi| minh)?|loi nhac|bao thuc|hen gio|hen|timer|.{{3,40}}?)(?P<rest> .{{2,60}}?)??{_END}$")
_CHANGE = re.compile(rf"^{_LEAD}(?:(?:doi|doi lai|sua|sua lai|chuyen|chinh|doi gio|doi lich|lui|dich|tang)(?: lai| no| gio| lich| cai do)*(?: thanh| sang| qua| lai| ve| xuong| len| toi| den| vao)? )"
                     rf"(?P<when>.+?){_END}$")
_MEANT = re.compile(rf"^{_LEAD.replace('*', '+')}(?P<when>(?:luc )?\d.*?){_END}$")                     # "à nhầm 8h"
_LIST = re.compile(r"(?:(?:toi|minh|em) )?(?:(?:dang|con|hien) )*co (?:(?:nhung|cac) )?(?:nhac(?: nho| viec)?|loi nhac|hen gio|bao thuc)(?: (?:gi|nao|dang cho))+(?: (?:vay|khong|ko|the|a))*"
                   r"|(?:xem|liet ke|cho (?:toi|minh) xem) (?:(?:cac|nhung|danh sach|may cai) )*(?:loi nhac|nhac nho|nhac viec|hen gio|bao thuc)(?: (?:dang cho|cua toi|di|nao))*")
_CLOCK = re.compile(r"(?:luc )?(\d{1,2})(?: ?(?:h|gio|g|:) ?(\d{2}|ruoi)?)(?: (sang|trua|chieu|toi|dem|khuya))?")


_PARTICLES = set("""đi di nữa nua nhé nhe nha luôn luon giúp giup giùm gium dùm dum tôi toi mình minh cho ạ a đó do này nay kia ấy vừa vua đặt dat hẹn hen rồi roi
    hồi hoi nãy lúc luc đâu dau việc viec nhở nho giờ gio cái cai lịch lich""".split())


def _about_music(text: str) -> bool:
    """"nhạc" and "nhắc" are the same word without accents."""
    return bool(re.search(r"nhạc", text, re.IGNORECASE)) or not re.search(r"nhắc", text, re.IGNORECASE) \
        and bool(re.search(r"\bnhac\b(?! (?:toi|minh|nho|viec|nua))", text, re.IGNORECASE))


def _same_hour(rule: dict, said_rule: dict) -> bool:
    """The time in "huỷ nhắc lúc 8h": the clock only, and 8h is also 20h unless the words say which."""
    clocks = lambda r: {(datetime.fromisoformat(r["at"]).hour, datetime.fromisoformat(r["at"]).minute)} if r.get("at") else {tuple(t) for t in r.get("times") or []}  # noqa: E731
    return bool(clocks(rule) & clocks(said_rule))


def _cancel(text: str, folded: str, ctx, where=None) -> str | None:
    """"à thôi khỏi tắt máy nữa", "khỏi nhắc nữa", "bỏ nhắc uống thuốc đi": something that waits is called off."""
    from .quick import Reply
    found = _CANCEL.match(folded)
    if not found or _about_music(text):
        return None
    items = (where or store()).of_chat(ctx.chat_id)
    what = found["what"]
    # what it is about, from the words as typed: "đi chợ" is the errand, "đi" at the end only a particle
    said = [w.casefold().strip(" .!,") for w in unicodedata.normalize("NFC", text).split()]
    begin = next((n + 1 for n, w in enumerate(said) if fold(w) in {"nhac", "thuc", "hen", "timer"}), len(said))
    rest = " ".join(w for w in said[begin:] if w not in _PARTICLES)
    action = action_of(f"{what}{found['rest'] or ''}")
    if action:
        mine = [i for i in items if i.command == f"do|{action}"]
        if not mine and action in _POWER - {"lock"}:                      # "khỏi tắt máy" while it is to go to sleep: that is what is meant
            mine = [i for i in items if i.command.removeprefix("do|") in _POWER - {"lock"}]
        if not mine:
            return pc.cancel_shutdown() if action == "shutdown" else None
    else:
        reminds = bool(re.match(r"nhac|loi nhac|bao thuc", what))
        if not reminds and not re.match(r"(?:hen|timer)", what):
            return None                                                   # "bỏ cái nút đó đi" is about something else
        mine = [i for i in items if i.command.startswith("remind|") == reminds]
        timed = find_time(rest)                                           # "huỷ nhắc uống thuốc lúc 8h tối"
        words = set(fold(timed[1] if timed else rest).split())
        if words or timed:
            waiting = mine
            mine = [i for i in mine if words <= set(fold(i.command).replace("|", " ").split()) and (not timed or _same_hour(i.rule, timed[0]))]
            if not mine:                                                  # never read on: the sentence would set a new one
                if not reminds or not (timed or len(words) <= 6):
                    return None
                about = Reply(f"Không thấy lời nhắc nào khớp «{rest}».", ok=False)
                return Reply(f"{about}\n\n{listing(where)}", buttons=getattr(listing(where), "buttons", []), ok=False) if waiting else about
        elif len(mine) > 1 and activity.kind_of(ctx) == "timer":
            mine = mine[-1:]                                              # said right after setting it
    if not mine:                                                          # in a project "bỏ hẹn giờ đi" is about its code
        return None if (ctx.extra or {}).get("bound") else "Không có lời nhắc hay hẹn giờ nào đang chờ."
    if len(mine) > 1:
        return listing(where)
    (where or store()).remove(mine[0].id)
    also = [i for i in items if action and i.id != mine[0].id and not i.command.startswith("remind|")]
    more = f"\nVẫn còn chờ: {'; '.join(f'{_label(i.command)} ({when_text(i.rule)})' for i in also[:4])}." if also else ""
    return Reply(f"🗑 Đã huỷ: {_label(mine[0].command)} ({when_text(mine[0].rule)}).{more}", buttons=[[(f"Huỷ {_label(i.command)[:24]}", f"/remind xoá {i.id}")] for i in also[:4]])


_ALL = re.compile(rf"^{_LEAD}(?:huy(?: bo)?|xoa|bo|dep|tat)(?: (?:giup|ho)(?: (?:toi|minh))?)? (?:het|tat ca|toan bo|sach)(?: (?:cac|moi|nhung|may))*(?: cai)? "
                  rf"(?P<what>(?:(?:loi |lich )?nhac(?: nho| viec)?|hen(?: gio)?|bao thuc|timer|gio hen)(?:(?:,| va| voi| lan| hay)* (?:(?:loi |lich )?nhac(?: nho| viec)?|hen(?: gio)?|bao thuc|timer))*)(?: dang cho| cua toi)?{_END}$")


def _undo_path():
    return data_dir() / "reminders_removed.json"


def _cancel_all(text: str, folded: str, ctx, where=None) -> str | None:
    """"huỷ hết nhắc nhở đi": all of this chat's, told by name, with one tap to have them back."""
    from .quick import Reply
    found = _ALL.match(folded)
    if not found or _about_music(text):
        return None
    reminds, timers = bool(re.search(r"nhac|bao thuc", found["what"])), bool(re.search(r"hen|timer", found["what"]))
    items = (where or store()).of_chat(ctx.chat_id)
    gone = [i for i in items if reminds and i.command.startswith("remind|") or timers and not i.command.startswith("remind|")]
    kept = [i for i in items if i not in gone]
    also = f"\nVẫn còn chờ: {'; '.join(f'{_label(i.command)} ({when_text(i.rule)})' for i in kept[:6])}." if kept else ""
    if not gone:
        return f"Không có lời nhắc nào đang chờ.{also}" if reminds else f"Không có hẹn giờ nào đang chờ.{also}"
    _undo_path().write_text(json.dumps([{"rule": i.rule, "command": i.command, "chat": ctx.chat_id} for i in gone], ensure_ascii=False), encoding="utf-8")
    for item in gone:
        (where or store()).remove(item.id)
    return Reply(f"🗑 Đã huỷ {len(gone)}:\n" + "\n".join(f"- {_label(i.command)} ({when_text(i.rule)})" for i in gone[:12]) + also, buttons=[[("↩ Đặt lại hết", "/remind datlai")]])


def _bring_back(ctx, now: datetime | None = None) -> str:
    try:
        saved = [i for i in json.loads(_undo_path().read_text(encoding="utf-8")) if i["chat"] == ctx.chat_id]
        _undo_path().unlink()
    except (OSError, ValueError, KeyError, TypeError):
        saved = []
    back = []
    for item in saved:
        try:
            back.append((store()).add(item["rule"], item["command"], ctx.chat_id, ctx.user_id, now))
        except ValueError:
            continue                                                      # its time has passed meanwhile
    return f"⏰ Đã đặt lại {len(back)}/{len(saved)}." if saved else "Không còn gì để đặt lại."


def _change(folded: str, ctx, now: datetime | None = None, where=None) -> str | None:
    """"đổi thành 9h nha" right after setting a reminder: the same thing at another time, not a second one."""
    from .quick import Reply
    found = _CHANGE.match(folded) or re.search(r"\bnham\b", folded) and _MEANT.match(folded)
    items = (where or store()).of_chat(ctx.chat_id) if found and activity.kind_of(ctx) == "timer" else []
    if not items:
        return None
    now, old = now or datetime.now(), items[-1]
    clock = _CLOCK.fullmatch(found["when"].strip())
    if clock:
        hour, minute = int(clock[1]), 30 if clock[2] == "ruoi" else int(clock[2] or 0)
        was = old.rule["times"][0][0] if old.rule.get("times") else datetime.fromisoformat(old.rule["at"]).hour if old.rule.get("at") else 0
        if hour < 12 and (clock[3] in {"chieu", "toi", "dem", "khuya"} or not clock[3] and was >= 12) or hour < 4 and clock[3] == "trua":
            hour += 12
        if hour > 23 or minute > 59:
            return None
        if old.rule.get("times"):
            rule = {**old.rule, "times": [[hour, minute]]}
        elif old.rule.get("at"):
            at = datetime.fromisoformat(old.rule["at"]).replace(hour=hour, minute=minute, second=0)
            rule = {"kind": "at", "at": (at if at > now else at + timedelta(days=1)).isoformat(timespec="seconds")}
        else:
            return None
    else:
        try:
            other = find_time(found["when"], now, loose=True)
        except ValueError:
            return None
        if other is None or other[1]:
            return None                                                   # "đổi thành màu đỏ", "đổi lại 9h họp"
        rule = other[0]
    try:
        new = (where or store()).add(rule, old.command, ctx.chat_id, ctx.user_id, now)
    except ValueError as exc:
        return str(exc)
    (where or store()).remove(old.id)
    when = when_text(rule, now)
    return Reply(f"{_icon(new.command)} Đã đổi: {_label(new.command)} · {when} (trước là {when_text(old.rule, now)}).",
                 buttons=[[("Huỷ", f"/remind xoá {new.id}")]])


_THEN = r"(?:rồi|roi|xong|và|va|sau đó|sau do)"


def _several(text: str, now: datetime | None = None) -> list[tuple[str, dict, str]]:
    """"45 phút nữa tắt nhạc rồi khoá máy" → one timer for each act; [] for anything else."""
    found = find_time(text, now)
    acts = [action_of(part) for part in re.split(rf"\s*,\s*|\s{_THEN}\s", found[1])] if found else []
    return [("do", found[0], act) for act in acts] if len(acts) > 1 and all(acts) else []


_BEFORE = re.compile(rf"^{_LEAD}(?:(?:voi|va|them|cu) )*nhac(?: toi| minh)? (?:them )?truoc (?:do )?(?:khoang )?(?P<n>\d{{1,3}}) ?(?P<unit>phut|p|tieng|gio|h|ngay)(?: do)?{_END}$")


def _before(text: str, folded: str, ctx, now: datetime | None = None) -> str | None:
    """"nhắc trước 15 phút nữa" after setting a reminder: one more, that much earlier."""
    found = _BEFORE.match(folded)
    items = store().of_chat(ctx.chat_id) if found and activity.kind_of(ctx) == "timer" else []
    if not items or not items[-1].rule.get("at") or not items[-1].command.startswith("remind|"):
        return None
    now, unit = now or datetime.now(), found["unit"]
    early = timedelta(minutes=int(found["n"]) * {"phut": 1, "p": 1, "ngay": 1440}.get(unit, 60))
    at = datetime.fromisoformat(items[-1].rule["at"]) - early
    if at <= now:
        return f"Còn chưa tới {found['n']} {found['unit']} nữa là tới giờ đó rồi."
    said = {"p": "phút", "phut": "phút", "ngay": "ngày"}.get(unit, "tiếng")
    return create(("remind", {"kind": "at", "at": at.isoformat(timespec="seconds")}, f"{_label(items[-1].command)} (còn {found['n']} {said})"), ctx, now)


def _now_and_later(text: str, ctx, now: datetime | None = None) -> str | None:
    """"mở nhạc chill lên rồi 1 tiếng nữa tắt máy": the first part now, the second when its time comes."""
    from . import quick
    raw = unicodedata.normalize("NFC", " ".join((text or "").split()))
    if "?" in raw or len(raw.split()) > 40:
        return None
    for cut in re.finditer(rf"\s*(?:[,;]\s*(?:{_THEN} )?|\s{_THEN}\s)\s*", raw):
        left, right = raw[:cut.start()].strip(), raw[cut.end():].strip()
        if len(left.split()) < 2 or not right or _REMIND.search(left):
            continue
        later, both = parse(right, now), _several(right, now)
        at_once = later is None and not both and action_of(right) in _POWER          # "tắt nhạc rồi khoá máy"
        if not at_once and not both and (later is None or later[0] == "open") or find_time(left, now):
            continue
        first = quick.natural(left, ctx)
        if first is None:
            return None
        second = natural(right, ctx, now) if at_once or both else create(later, ctx, now)
        return quick.Reply(f"{first}\n{second}", getattr(first, "files", ()),
                           [*getattr(second, "buttons", []), *getattr(first, "buttons", [])], getattr(first, "ok", True))
    return None


def natural(text: str, ctx, now: datetime | None = None) -> str | None:
    """"30 phút nữa nhắc tôi …", "45 phút nữa tắt video"; and without a time: "khoá máy", "tắt máy tính"."""
    from .quick import Reply
    folded = fold(" ".join((text or "").split())).strip(" .!")
    if "?" not in (text or "") and len(folded) <= 120:
        if done := _cancel_all(text, folded, ctx) or _cancel(text, folded, ctx) or _change(folded, ctx, now) or _before(text, folded, ctx, now):
            return done
        if _LIST.fullmatch(folded.strip("?")) and not _about_music(text):
            return listing(now=now)
    if intent.asks_or_tells(text):                                          # "30 phút nữa tắt video thì sao", "tắt máy à"
        return None
    if done := _now_and_later(text, ctx, now):
        return done
    if both := _several(text, now) if "?" not in (text or "") and len(folded) <= 120 else []:
        done = [create(one, ctx, now) for one in both]
        return Reply("\n".join(done), buttons=[row for one in done for row in getattr(one, "buttons", [])])
    if re.fullmatch(r"(?:huy|thoi|dung|khong)(?: viec| lenh)? (?:tat may|shutdown|khoi dong lai(?: may)?|restart)(?: tinh)?(?: nua)?", folded):
        return pc.cancel_shutdown()
    action = action_of(_NOW.sub("", folded).strip())
    if action in _POWER and not intent.asks_or_tells(text):
        return pc.with_cancel(action, pc.do(action))
    parsed = parse(text, now)
    return create(parsed, ctx, now) if parsed else _gone(text, now or datetime.now())


def _gone(text: str, now: datetime) -> str | None:
    """"nhắc tôi 9h sáng nay …" said in the afternoon: that moment is over, and tomorrow was not asked for."""
    if not re.search(r"\b(?:hom|sang|trua|chieu|toi|dem) nay\b", fold(text or "")):
        return None
    meant = parse(text, now.replace(hour=0, minute=0, second=0, microsecond=0))
    at = datetime.fromisoformat(meant[1]["at"]) if meant and meant[1].get("at") else None
    if at is None or not at <= now:
        return None
    from .quick import Reply
    return Reply(f"{at:%H:%M} hôm nay đã qua rồi nên tôi chưa đặt gì. Bạn muốn lúc nào? Vd: «{at:%H:%M} ngày mai».", ok=False)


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
    out, missed = [], []                                    # missed: for more than 12 hours (told, unless the next one is soon)
    ready = (where or store()).due(now, missed=missed)
    for item in [*missed, *ready]:
        kind, _, value = item.command.partition("|")
        late = now - getattr(item, "due_at", now)
        if kind == "remind":
            _remember(item, value)
            note = f"\n(Lời nhắc lúc {item.due_at:%H:%M %d/%m}: lúc đó bot chưa chạy.)" if late > LATE_REMINDER else \
                f"\n(Trễ {int(late.total_seconds() // 60)} phút: lúc đó bot chưa chạy.)" if late > LATE_TIMER else ""
            out.append((item, Reply(f"⏰ **Nhắc bạn:** {value}{note}", buttons=[
                [("✅ Xong", "/remind xong"), ("10 phút nữa", f"/remind lai {item.id} 10"),
                 ("1 tiếng nữa", f"/remind lai {item.id} 60")]])))
            continue
        if late > LATE_TIMER:
            out.append((item, f"⏳ Bỏ qua hẹn giờ «{_label(item.command)}» lúc {item.due_at:{'%H:%M %d/%m' if late > LATE_REMINDER else '%H:%M'}}: lúc đó bot không chạy "
                              "hoặc máy đang ngủ."))
            continue
        try:
            done = (do or pc.do)(value) if kind == "do" else (open_sentence or natural_reply)(value)
        except Exception as exc:
            done = f"lỗi {type(exc).__name__}: {exc}"
        buttons = getattr(pc.with_cancel(value, ""), "buttons", []) if kind == "do" else []
        out.append((item, Reply(f"⏳ Đến giờ {_label(item.command)}.\n{done or ''}".strip(), buttons=buttons)))
    return out
