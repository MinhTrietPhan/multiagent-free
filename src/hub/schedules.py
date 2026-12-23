"""Scheduled commands written in plain words: ``/schedule mỗi thứ 2 lúc 8h /research tin AI tuần này``.

When is read by rules (no LLM call, Vietnamese with or without accents, and English):

* ``07:30`` · ``8h`` · ``8h30`` · ``8 giờ tối`` · ``9 rưỡi sáng`` · ``8pm``      -> every day at that time
* ``mỗi ngày`` / ``hằng ngày`` / ``every day`` / ``daily`` + time
* ``thứ 2`` · ``t2, t4`` · ``thứ 2 đến thứ 6`` · ``chủ nhật`` · ``monday``  -> those weekdays
* ``ngày thường`` / ``weekdays`` · ``cuối tuần`` / ``weekend``
* ``ngày 1 hằng tháng`` · ``mùng 15 mỗi tháng``                              -> day of month
* ``mỗi 30 phút`` · ``mỗi 2 tiếng`` · ``every 15 minutes``                   -> interval (min 5 minutes)
* ``mỗi giờ`` / ``hourly``                                                  -> minute 0 of every hour
* ``hôm nay 15h`` · ``ngày mai 8h`` · ``25/12 9h``                           -> once
* ``0 8 * * 1-5``                                                          -> cron (minute hour day month weekday)

The command is what follows: from the first ``/agent`` word, or after ``:`` / ``|`` / ``->``, or simply the words
the time phrase did not use ("mỗi sáng 7h tóm tắt tin AI").

Jobs live in ``<data dir>/schedules.json`` and run while the Telegram bot or the VS Code panel is open (whichever
claims a job first runs it: a lock file keeps two processes from running the same job). Each result goes to
Telegram (the bot, or the Bot API over HTTP when the job ran in VS Code) and to the VS Code inbox
(``schedule_inbox.json``), shown in the chat when the panel is open, or the next time it opens.
A run missed while nothing was running is caught up only within ``HUB_SCHEDULE_CATCHUP_MINUTES`` (30).
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import unicodedata
import uuid
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

from .faults import swallowed
from .memory.store import data_dir

MAX_SCHEDULES = 10
MIN_INTERVAL = 5                       # minutes: an interval job spends requests of the free tier
MAX_INBOX = 30
INBOX_DAYS = 7
DAY_NAMES = ["thứ 2", "thứ 3", "thứ 4", "thứ 5", "thứ 6", "thứ 7", "chủ nhật"]   # Python weekday() order
_TIME = re.compile(r"^([01]?\d|2[0-3])[:hH.]([0-5]\d)$")


def catchup_minutes() -> int:
    try:
        return max(1, int(os.getenv("HUB_SCHEDULE_CATCHUP_MINUTES", "30")))
    except ValueError:
        return 30


def parse_time(raw: str) -> str | None:
    """Strict "HH:MM" / "HHhMM" (kept for the old /schedule syntax)."""
    match = _TIME.match((raw or "").strip())
    if not match:
        return None
    return f"{int(match.group(1)):02d}:{match.group(2)}"


# --------------------------------------------------------------------------- reading the time phrase
def fold(text: str) -> str:
    text = unicodedata.normalize("NFD", (text or "").casefold().replace("đ", "d"))
    return "".join(c for c in text if unicodedata.category(c) != "Mn")


_WEEKDAY = {"2": 0, "hai": 0, "3": 1, "ba": 1, "4": 2, "tu": 2, "5": 3, "nam": 3, "6": 4, "sau": 4,
            "7": 5, "bay": 5}
_EN_DAYS = {"monday": 0, "mon": 0, "tuesday": 1, "tue": 1, "tues": 1, "wednesday": 2, "wed": 2, "thursday": 3,
            "thu": 3, "thur": 3, "thurs": 3, "friday": 4, "fri": 4, "saturday": 5, "sat": 5, "sunday": 6, "sun": 6}
_PERIOD = {"sang": "am", "morning": "am", "trua": "noon", "chieu": "pm", "afternoon": "pm", "toi": "pm",
           "evening": "pm", "dem": "night", "night": "night", "khuya": "night"}
_PERIOD_DEFAULT = {"am": (8, 0), "noon": (12, 0), "pm": (20, 0), "night": (22, 0)}
_AFTERNOON = {"chieu", "afternoon"}                   # 17:00 when no hour is named; the evening has 20:00
_FILLER = {"vao", "luc", "at", "on", "the", "va", "and", "&", ",", "moi", "hang", "hàng", "every", "each",
           "nhe", "nha", "nhé", "giup", "toi", "cho", "minh", "of", "in", "ngay", "tuan", "weekly", "hang tuan",
           "trong", "ca", "cac", "me", "buoi"}


def _day_token(tok: str, nxt: str | None) -> tuple[int | None, int]:
    """(weekday, tokens used) for "thu 2" / "t2" / "cn" / "chu nhat" / "monday"; (None, 0) otherwise."""
    if tok == "thu" and nxt in _WEEKDAY:
        return _WEEKDAY[nxt], 2
    if tok == "chu" and nxt == "nhat":
        return 6, 2
    if tok == "cn":
        return 6, 1
    if re.fullmatch(r"t[2-7]", tok):
        return int(tok[1]) - 2, 1
    if tok in _EN_DAYS:
        return _EN_DAYS[tok], 1
    if tok.endswith("s") and tok[:-1] in _EN_DAYS:            # "mondays"
        return _EN_DAYS[tok[:-1]], 1
    return None, 0


_TIME_TOKEN = re.compile(r"^(\d{1,2})(?:(?:h|g|:|\.)(\d{1,2})?(?:p|m|phut)?)?(am|pm)?$")


class WhenError(ValueError):
    pass


def _tokens(text: str) -> list[str]:
    # "tối" (evening) and "tôi" (I) both fold to "toi": tell them apart while the accents are still there.
    text = re.sub(r"\btối\b", " evening ", (text or "").casefold())
    text = re.sub(r"\btôi\b", " me ", text)
    text = re.sub(r"\b(?:ngày )?mốt\b|\bngay mot\b(?! lan)", " ngay kia ", text)       # "một" (one) folds to the same word
    spaced = re.sub(r"([,&|])", r" \1 ", fold(text))
    spaced = re.sub(r"(\d)\s+(h|g|gio|phut|p|am|pm)\b", r"\1\2", spaced)          # "8 h", "8 gio" -> "8h"
    spaced = re.sub(r"(\d)gio\b", r"\1h", spaced)
    spaced = re.sub(r"\b(?:thu|t)\s*([2-7])\s*-\s*(?:thu\s*|t)?([2-7])\b", r"thu \1 den thu \2", spaced)  # t2-t6
    spaced = re.sub(r"\b(\d{1,2})h\s+(\d{1,2})(?:\s*(?:phut|p))?\b", r"\1h\2", spaced)   # "8 giờ 30" -> 8h30
    return spaced.split()


def parse_when(text: str, now: datetime | None = None) -> dict:
    """Rule for a time phrase; WhenError with a hint when a word is not understood."""
    now = now or datetime.now()
    raw = " ".join((text or "").split())
    if re.fullmatch(r"[\d*,/-]+(?: [\d*,/-]+){4}", raw):
        _cron_fields(raw)                                   # validates
        return {"kind": "cron", "expr": raw}
    toks = _tokens(raw)
    if not toks:
        raise WhenError("Thiếu thời gian.")
    days: set[int] = set()
    dom: set[int] = set()
    times: list[tuple[int, int]] = []
    periods: list[str] = []                  # "sáng" … in the order said
    ahead, own = "", 0                       # the period said before the hours that follow; hours that have theirs
    week = step = 0                          # "tuần sau": 1; "mỗi 2 ngày": 2
    every = None
    once: date | None = None
    hourly = False
    i = 0

    def on(day: date) -> None:
        nonlocal once
        if once is not None and once != day:
            raise WhenError("Có hai ngày khác nhau trong một câu.")
        once = day

    def said_period(word: str) -> None:
        """"8h sáng và 8h tối": for the hours before it that have none yet; "tối 8h": for the ones after it."""
        nonlocal ahead, own
        period = _PERIOD[word]
        after_hour = bool(times) and i > 0 and bool(_TIME_TOKEN.fullmatch(toks[i - 1]) or toks[i - 1] in {"ruoi", "rưỡi"}) \
            and not (ahead and i + 1 < len(toks) and _TIME_TOKEN.fullmatch(toks[i + 1]))          # "sáng 8h tối 9h"
        start = min(own, len(times) - 1) if after_hour else own
        times[start:] = [_apply_period(h % 12 if after_hour and n == len(times) - 1 and ahead == "pm" and h > 12 else h, m, period)
                         for n, (h, m) in enumerate(times[start:], start)]
        own, ahead = len(times), "" if after_hour else period
        periods.append(word)

    def add_time(hour: int, minute: int) -> None:
        nonlocal own
        if ahead:
            hour, minute = _apply_period(hour, minute, ahead)
        times.append((hour, minute))
        own = len(times) if ahead else own

    while i < len(toks):
        tok, nxt = toks[i], toks[i + 1] if i + 1 < len(toks) else None
        nxt2 = toks[i + 2] if i + 2 < len(toks) else None
        if tok == "cach" and nxt == "ngay" or tok in {"moi", "every", "cu", "each"} and nxt and nxt.isdigit() and nxt2 in {"ngay", "days"}:
            step, i = 2 if tok == "cach" else int(nxt), i + (2 if tok == "cach" else 3)
            if not 1 <= step <= 60:
                raise WhenError("Lặp theo ngày: từ 1 đến 60 ngày một lần.")
            continue
        if tok in {"moi", "every", "cu", "each"} and nxt and re.fullmatch(r"\d+", nxt) and nxt2:
            unit = nxt2
            minutes = int(nxt) * (60 if unit in {"tieng", "h", "gio", "hour", "hours", "hr", "hrs", "giờ"} else 1
                                  if unit in {"phut", "p", "minute", "minutes", "min", "mins", "m"} else 0)
            if minutes:
                every = minutes
                i += 3
                continue
        m = re.fullmatch(r"(\d+)(phut|p|tieng|h)", nxt or "") if tok in {"moi", "every", "cu"} else None
        if m:
            every = int(m.group(1)) * (60 if m.group(2) in {"tieng", "h"} else 1)
            i += 2
            continue
        if tok in {"moi", "every", "hang", "each"} and nxt in {"phut", "minute"}:
            every, i = 1, i + 2
            continue
        if (tok in {"moi", "hang", "every", "each"} and nxt in {"gio", "tieng", "hour"}) or tok == "hourly":
            hourly, i = True, i + (1 if tok == "hourly" else 2)
            continue
        if tok in {"daily", "everyday"} or (tok in {"moi", "hang", "every"} and nxt in {"ngay", "day", "sang",
                                                                                        "chieu", "toi", "dem"}):
            if nxt in _PERIOD and tok != "daily":
                said_period(nxt)
            i += 1 if tok in {"daily", "everyday"} else 2
            continue
        if tok == "ngay" and nxt == "thuong" or tok in {"weekday", "weekdays"}:
            days |= {0, 1, 2, 3, 4}
            i += 2 if tok == "ngay" else 1
            continue
        if tok == "cuoi" and nxt == "tuan" or tok in {"weekend", "weekends"}:
            i += 2 if tok == "cuoi" else 1
            if tok == "cuoi" and nxt2 in {"sau", "toi"}:
                week, i = 1, i + 1
            days |= {5} if week else {5, 6}
            continue
        if tok == "tuan" and nxt in {"sau", "toi", "nay", "next"} or tok == "next" and nxt == "week":
            week, i = 0 if nxt == "nay" else 1, i + 2
            continue
        if tok == "nay" and i and (toks[i - 1] in _EN_DAYS or toks[i - 1] in {"nhat", "cn", "tuan"} or toks[i - 1] in _WEEKDAY or re.fullmatch(r"t[2-7]", toks[i - 1])):
            i += 1                                         # "thứ 7 này"
            continue
        if tok == "hom" and nxt == "nay" or tok == "today":
            on(now.date())
            i += 2 if tok == "hom" else 1
            continue
        if tok == "ngay" and nxt == "mai" or tok in {"tomorrow", "mai"}:
            on(now.date() + timedelta(days=1))
            i += 2 if tok == "ngay" else 1
            continue
        if tok == "ngay" and nxt == "kia":
            on(now.date() + timedelta(days=2))
            i += 2
            continue
        dated = _day_of_month(toks[i:], now.date())
        if dated:
            on(dated[0])
            i += dated[1]
            continue
        if tok in {"ngay", "mung", "mong"} and nxt and re.fullmatch(r"\d{1,2}", nxt) and 1 <= int(nxt) <= 31:
            dom.add(int(nxt))
            i += 2
            continue
        if tok in {"thang", "month", "monthly"} and (tok == "monthly" or (i and toks[i - 1] in
                                                                             {"hang", "moi", "every"})):
            dom = dom or {1}
            i += 1
            continue
        mdate = re.fullmatch(r"(\d{1,2})/(\d{1,2})(?:/(\d{4}|\d{2}))?", tok)
        if mdate:
            on(_date(int(mdate.group(1)), int(mdate.group(2)), mdate.group(3), now.date()))
            i += 1
            continue
        weekday, used = _day_token(tok, nxt)
        if used:
            after = i + used
            # "thu 2 den thu 6" / "monday to friday": a range
            if after < len(toks) and toks[after] in {"den", "toi", "-", "to", "through"}:
                end, used2 = _day_token(toks[after + 1] if after + 1 < len(toks) else "",
                                        toks[after + 2] if after + 2 < len(toks) else None)
                if used2:
                    days |= set(range(weekday, end + 1)) if end >= weekday else set(range(weekday, 7)) | set(
                        range(0, end + 1))
                    i = after + 1 + used2
                    continue
            days.add(weekday)
            i += used
            continue
        if tok in _PERIOD and (tok != "toi" or (i and (toks[i - 1] in {"moi", "buoi", "hang"}
                                                        or _TIME_TOKEN.fullmatch(toks[i - 1])))):
            said_period(tok)
            i += 1
            continue
        if re.fullmatch(r"\d{1,2}", tok) and nxt == "ruoi" and int(tok) < 24:     # "9 rưỡi"
            add_time(int(tok), 30)
            i += 2
            continue
        if tok in {"ruoi", "rưỡi"} and times:
            h, _m = times[-1]
            times[-1] = (h, 30)
            i += 1
            continue
        mt = _TIME_TOKEN.fullmatch(tok)
        if mt and (mt.group(2) is not None or mt.group(3) or tok[len(mt.group(1)):][:1] in {"h", "g", ":", "."}):
            hour, minute = int(mt.group(1)), int(mt.group(2) or 0)
            if mt.group(3) == "pm" and hour < 12:
                hour += 12
            if mt.group(3) == "am" and hour == 12:
                hour = 0
            if hour > 23 or minute > 59:
                raise WhenError(f"Giờ không hợp lệ: {tok}")
            add_time(hour, minute)
            i += 1
            continue
        if tok in _FILLER:
            i += 1
            continue
        raise WhenError(f"Không hiểu \"{tok}\" trong thời gian (ví dụ: 07:30 hoặc HH:MM, 8h, 9 giờ tối, "
                        "mỗi thứ 2 lúc 9h, mỗi 30 phút).")

    if periods and not times:
        times = [(17, 0) if p in _AFTERNOON else _PERIOD_DEFAULT[_PERIOD[p]] for p in periods]
    if every:
        if every < MIN_INTERVAL:
            raise WhenError(f"Lặp tối thiểu mỗi {MIN_INTERVAL} phút (để tiết kiệm request).")
        return {"kind": "every", "minutes": every}
    if hourly:
        return {"kind": "cron", "expr": f"{times[0][1] if times else 0} * * * *"}
    if not times:
        raise WhenError("Thiếu giờ chạy, ví dụ 8h, 07:30 hoặc 9 giờ tối.")
    times = sorted(set(times))
    if week:
        if once or dom or step or len(days) > 1:
            raise WhenError("«Tuần sau» chỉ đi cùng một thứ, ví dụ thứ 2 tuần sau lúc 9h.")
        monday = now.date() - timedelta(days=now.weekday())
        once, days = monday + timedelta(days=7 + days.pop()) if days else now.date() + timedelta(days=7), set()
    if step > 1:
        if once or days or dom:
            raise WhenError("«Mỗi mấy ngày» không đi cùng ngày hay thứ cụ thể.")
        first = now.date() + timedelta(days=0 if any(t > (now.hour, now.minute) for t in times) else 1)
        return {"kind": "times", "days": None, "dom": None, "step": step, "from": first.isoformat(), "times": [list(t) for t in times]}
    if once:
        if days or dom:
            raise WhenError("Một lần (hôm nay / ngày mai / ngày cụ thể) không đi cùng thứ hay ngày trong tháng.")
        return {"kind": "once", "date": once.isoformat(), "times": [list(t) for t in times]}
    return {"kind": "times", "days": sorted(days) or None, "dom": sorted(dom) or None,
            "times": [list(t) for t in times]}


def _date(day: int, month: int, year: str | None, today: date) -> date:
    """The day that was named; without a year the next one to come."""
    try:
        found = date(int(year) + (2000 if len(year) == 2 else 0) if year else today.year, month, day)
        return found.replace(year=found.year + 1) if not year and found < today else found
    except ValueError as exc:
        raise WhenError(f"Ngày không hợp lệ: {day}/{month}") from exc


def _day_of_month(toks: list[str], today: date) -> tuple[date, int] | None:
    """(day, words used) of "ngày 5 tháng 3 [năm 2028]" / "20 tháng 1" / "ngày 5 tháng sau" / "tháng 3 ngày 5"."""
    text = " ".join(toks[:7]) + " "
    found = re.match(r"(?:ngay )?(?:mung |mong )?(?P<d>\d{1,2}) thang (?P<m>\d{1,2}|sau|toi|nay) (?:nam (?P<y>\d{4}) )?", text) \
        or re.match(r"thang (?P<m>\d{1,2}|sau|toi|nay) ngay (?:mung |mong )?(?P<d>\d{1,2}) (?P<y>(?!))?", text)
    if not found:
        return None
    month = found["m"]
    if month.isdigit():
        return _date(int(found["d"]), int(month), found["y"], today), len(found.group(0).split())
    ahead = today.month - 1 + (0 if month == "nay" else 1)
    return _date(int(found["d"]), ahead % 12 + 1, str(today.year + ahead // 12), today), len(found.group(0).split())


def _apply_period(hour: int, minute: int, period: str) -> tuple[int, int]:
    if period == "pm" and hour < 12:
        return hour + 12, minute
    if period == "noon" and hour < 5:
        return hour + 12, minute
    if period == "night":
        if hour == 12:
            return 0, minute
        if 6 <= hour < 12:
            return hour + 12, minute
    if period == "am" and hour == 12:
        return 0, minute
    return hour, minute


_CMD_SPLIT = re.compile(r"\s(?:\||->|→|:)\s|:\s")


def split_when(text: str, now: datetime | None = None) -> tuple[dict, str]:
    """"<when> <command>" -> (rule, command). The command starts at a /agent word, after : | ->, or after the
    longest start of the text that reads as a time phrase."""
    text = " ".join((text or "").split())
    words = text.split(" ")
    slash = next((i for i, w in enumerate(words) if w.startswith("/") and i), None)
    if slash is not None:
        when = re.sub(r"\s*(?:\||->|→|:)\s*$", "", " ".join(words[:slash]))
        return parse_when(when, now), " ".join(words[slash:])
    sep = _CMD_SPLIT.search(text)
    if sep and not re.fullmatch(r"\d{1,2}", text[:sep.start()].split(" ")[-1] or ""):
        return parse_when(text[:sep.start()], now), text[sep.end():].strip()
    error: WhenError | None = None
    for cut in range(len(words) - 1, 0, -1):
        try:
            return parse_when(" ".join(words[:cut]), now), " ".join(words[cut:])
        except WhenError as exc:              # the most useful error: one about a phrase read to the end
            if error is None or (str(error).startswith("Không hiểu") and not str(exc).startswith("Không hiểu")):
                error = exc
    raise error or WhenError("Thiếu thời gian hoặc lệnh.")


# --------------------------------------------------------------------------- when does it run next
def _cron_set(spec: str, low: int, high: int) -> set[int]:
    values: set[int] = set()
    for part in spec.split(","):
        step = 1
        if "/" in part:
            part, step_text = part.split("/", 1)
            step = int(step_text)
        if part in {"*", ""}:
            start, end = low, high
        elif "-" in part:
            start, end = (int(x) for x in part.split("-", 1))
        else:
            start = end = int(part)
            if "/" in spec:
                end = high
        if not (low <= start <= high and low <= end <= high) or step < 1:
            raise WhenError(f"Cron ngoài khoảng {low}-{high}: {spec}")
        values |= set(range(start, end + 1, step))
    return values


def _cron_fields(expr: str):
    minute, hour, dom, month, dow = expr.split()
    try:
        dows = {d % 7 for d in _cron_set(dow, 0, 7)}
        return (_cron_set(minute, 0, 59), _cron_set(hour, 0, 23), _cron_set(dom, 1, 31), _cron_set(month, 1, 12),
                dows, dom != "*", dow != "*")
    except ValueError as exc:
        raise WhenError(f"Cron không hợp lệ: {expr}") from exc


def next_run(rule: dict, after: datetime) -> datetime | None:
    """First run strictly after ``after`` (minute precision); None when a one-off is over."""
    if rule.get("kind") == "at":                       # an exact moment ("30 phút nữa"), to the second
        at = datetime.fromisoformat(rule["at"])
        return at if at > after else None
    after = after.replace(second=0, microsecond=0)
    kind = rule.get("kind")
    if kind == "every":
        return after + timedelta(minutes=int(rule["minutes"]))
    if kind == "once":
        day = date.fromisoformat(rule["date"])
        for hour, minute in rule["times"]:
            at = datetime.combine(day, datetime.min.time()).replace(hour=hour, minute=minute)
            if at > after:
                return at
        return None
    if kind == "times":
        days, doms = rule.get("days"), rule.get("dom")
        for offset in range(0, 400):
            day = after.date() + timedelta(days=offset)
            if days and day.weekday() not in days:
                continue
            if doms and day.day not in doms:
                continue
            if rule.get("step") and ((day - date.fromisoformat(rule["from"])).days % rule["step"] or day.isoformat() < rule["from"]):
                continue
            for hour, minute in rule["times"]:
                at = datetime.combine(day, datetime.min.time()).replace(hour=hour, minute=minute)
                if at > after:
                    return at
        return None
    if kind == "cron":
        minutes, hours, doms, months, dows, dom_set, dow_set = _cron_fields(rule["expr"])
        for offset in range(0, 400):
            day = after.date() + timedelta(days=offset)
            if day.month not in months:
                continue
            cron_dow = (day.weekday() + 1) % 7                # cron: 0 = Sunday
            day_ok = (day.day in doms or cron_dow in dows) if dom_set and dow_set else \
                (day.day in doms and cron_dow in dows)
            if not day_ok:
                continue
            for hour in sorted(hours):
                for minute in sorted(minutes):
                    at = datetime.combine(day, datetime.min.time()).replace(hour=hour, minute=minute)
                    if at > after:
                        return at
        return None
    raise WhenError(f"Lịch không rõ loại: {kind}")


def describe(rule: dict) -> str:
    kind = rule.get("kind")
    if kind == "at":
        at = datetime.fromisoformat(rule["at"])
        return f"một lần lúc {at:%H:%M} ngày {at:%d/%m/%Y}"
    hhmm = ", ".join(f"{h:02d}:{m:02d}" for h, m in rule.get("times") or [])
    if kind == "every":
        minutes = int(rule["minutes"])
        return f"mỗi {minutes // 60} tiếng" if minutes % 60 == 0 else f"mỗi {minutes} phút"
    if kind == "once":
        return f"một lần lúc {hhmm} ngày {date.fromisoformat(rule['date']).strftime('%d/%m/%Y')}"
    if kind == "cron":
        return f"cron `{rule['expr']}`"
    days, doms = rule.get("days"), rule.get("dom")
    if rule.get("step"):
        when = f"mỗi {rule['step']} ngày"
    elif doms:
        when = "ngày " + ", ".join(str(d) for d in doms) + " hằng tháng"
    elif not days or len(days) == 7:
        when = "mỗi ngày"
    elif days == [0, 1, 2, 3, 4]:
        when = "ngày thường (thứ 2–6)"
    elif days == [5, 6]:
        when = "cuối tuần"
    else:
        when = "mỗi " + ", ".join(DAY_NAMES[d] for d in days)
    return f"{when} lúc {hhmm}"


def fmt_at(at: datetime | None) -> str:
    if at is None:
        return "không còn"
    return f"{at:%H:%M} {DAY_NAMES[at.weekday()]} {at:%d/%m}"


# --------------------------------------------------------------------------- store
@dataclass
class Schedule:
    id: str
    command: str              # what the user would have typed, e.g. "/research tin AI hôm nay"
    chat_id: int = 0          # Telegram chat for the result (0: the allowed user's private chat)
    user_id: int = 0          # Telegram user who created it (0: CLI / VS Code on this machine)
    rule: dict = field(default_factory=dict)
    next_run: str = ""        # ISO minute of the next run
    last_run: str = ""        # ISO time of the last run
    time: str = ""            # old daily "HH:MM" entries, read once into ``rule``

    @property
    def when(self) -> str:
        return describe(self.rule)

    @property
    def next_at(self) -> datetime | None:
        return datetime.fromisoformat(self.next_run) if self.next_run else None


class _FileLock:
    """Cross-process lock (Telegram bot and VS Code backend share the file): exclusive create, stale after 30 s."""

    def __init__(self, path: Path):
        self.path = path

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + 10
        while True:
            try:
                os.close(os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
                return self
            except (FileExistsError, PermissionError):               # Windows refuses the name while the old file goes away
                try:
                    if time.time() - self.path.stat().st_mtime > 30:
                        self.path.unlink()
                        continue
                except OSError:
                    pass
                if time.monotonic() > deadline:
                    raise TimeoutError(f"Chương trình khác đang ghi, thử lại sau ({self.path.name})") from None
                time.sleep(0.05)

    def __exit__(self, *_exc):
        try:
            self.path.unlink()
        except OSError:
            pass


class StoreDamaged(ValueError):
    """The file could not be understood. It was put aside, and the store starts empty from the next call on."""


class ScheduleStore:
    def __init__(self, path: str | Path | None = None, limit: int = MAX_SCHEDULES, catchup: timedelta | None = None,
                 told: timedelta = timedelta(days=6)):
        """``told``: a missed run is reported when the next one is at least this far away (or there is none)."""
        self.path = Path(path) if path else data_dir() / "schedules.json"
        self.limit, self.catchup, self.told = limit, catchup, told
        self._lock = threading.Lock()
        self._file_lock = _FileLock(self.path.with_suffix(".lock"))

    def _rows(self, change: bool) -> list:
        """``change``: the file is written next. One that cannot be read must not be replaced by an empty one."""
        if not self.path.is_file():
            return []
        for pause in (0.1, 0.3, None):
            try:
                rows = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(rows, list):
                    return rows
                break
            except ValueError:
                break
            except OSError:                                # held by a virus scanner or a backup for a moment
                if pause is None and change:
                    raise
                if pause is not None:
                    time.sleep(pause)
        if change:
            aside = self.path.with_name(f"{self.path.stem}.hong-{datetime.now():%Y%m%d-%H%M%S}.json")
            os.replace(self.path, aside)
            raise StoreDamaged(f"File {self.path.name} bị hỏng nên lịch và lời nhắc cũ trong đó không còn chạy. "
                               f"Bản cũ được giữ ở {aside.name}. Bạn đặt lại giúp tôi.")
        return []

    def _read(self, now: datetime | None = None, change: bool = False) -> list[Schedule]:
        items = []
        for row in self._rows(change):
            try:
                item = Schedule(**row)
            except TypeError:
                continue
            if not item.rule and item.time:                   # old daily entry
                hour, minute = (int(p) for p in item.time.split(":"))
                item.rule = {"kind": "times", "days": None, "dom": None, "times": [[hour, minute]]}
                ran_today = item.last_run == (now or datetime.now()).date().isoformat()
                base = datetime.combine((now or datetime.now()).date(), datetime.min.time())
                slot = base.replace(hour=hour, minute=minute)
                item.next_run = (slot + timedelta(days=1) if ran_today else slot).isoformat(timespec="minutes")
            if item.rule:
                items.append(item)
        return items

    def _write(self, items: list[Schedule]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        rows = []
        for item in items:
            row = asdict(item)
            row.pop("time", None)
            rows.append(row)
        tmp.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.path)

    def list(self) -> list[Schedule]:
        with self._lock, self._file_lock:
            return sorted(self._read(), key=lambda item: item.next_run or "9999")

    def of_chat(self, chat_id: int) -> list[Schedule]:
        """The items of one chat, oldest first (the last one is what was set just now)."""
        with self._lock, self._file_lock:
            return [item for item in self._read() if item.chat_id == chat_id]

    def add(self, when: str | dict, command: str, chat_id: int = 0, user_id: int = 0,
            now: datetime | None = None) -> Schedule:
        now = now or datetime.now()
        rule = when if isinstance(when, dict) else parse_when(when, now)
        command = " ".join(command.split())
        if not command:
            raise ValueError("Thiếu lệnh cần chạy.")
        first = next_run(rule, now)
        if first is None:
            raise ValueError("Thời điểm đó đã qua.")
        with self._lock, self._file_lock:
            items = self._read(now, change=True)
            if len(items) >= self.limit:
                raise ValueError(f"Tối đa {self.limit} lịch; xoá bớt bằng /schedule del <id>.")
            item = Schedule(id=uuid.uuid4().hex[:6], command=command, chat_id=chat_id, user_id=user_id, rule=rule,
                            next_run=first.isoformat(timespec="seconds" if first.second else "minutes"))
            items.append(item)
            self._write(items)
            return item

    def remove(self, schedule_id: str) -> bool:
        with self._lock, self._file_lock:
            items = self._read(change=True)
            kept = [item for item in items if item.id != schedule_id.strip()]
            if len(kept) == len(items):
                return False
            self._write(kept)
            return True

    def due(self, now: datetime | None = None, users: set[int] | None = None, missed: list | None = None,
            since: datetime | None = None) -> list[Schedule]:
        """Claim the jobs to run now: each is moved to its next run before it is returned (a run missed by more
        than the catch-up window is skipped). ``users``: only those creators (others are left alone). ``missed`` collects
        skipped runs worth telling about; ``since``: nothing was too late then, the time after it does not count."""
        now = now or datetime.now()
        window = self.catchup if self.catchup is not None else timedelta(minutes=catchup_minutes())
        with self._lock, self._file_lock:
            items = self._read(now, change=True)
            ready, kept, changed = [], [], False
            for item in items:
                at = item.next_at
                if users is not None and item.user_id not in users or at is None or at > now:
                    kept.append(item)
                    continue
                changed = True
                item.due_at = at                            # when it should have run (not stored)
                if min(now, since or now) - at <= window:
                    item.last_run = now.isoformat(timespec="minutes")
                    ready.append(item)
                elif missed is not None and ((again := next_run(item.rule, at)) is None or again - at >= self.told):
                    missed.append(item)
                following = next_run(item.rule, max(now, at))
                if following is None:                       # one-off done
                    continue
                item.next_run = following.isoformat(timespec="minutes")
                kept.append(item)
            if changed:
                self._write(kept)
            return ready


# --------------------------------------------------------------------------- /schedule command
HELP = ("Cách dùng /schedule <khi nào> <lệnh>:\n"
        "  /schedule 07:30 /research tin AI hôm nay    (mỗi ngày, giờ máy; HH:MM hoặc 8h, 8h30, 9 giờ tối)\n"
        "  /schedule mỗi thứ 2 lúc 8h /research tin AI tuần này\n"
        "  /schedule ngày thường 17h30: tóm tắt việc hôm nay\n"
        "  /schedule mỗi 2 tiếng /run test\n"
        "  /schedule ngày 1 hằng tháng 9h /git status\n"
        "  /schedule ngày mai 7h nhắc tôi nộp báo cáo\n"
        "  /schedule 0 8 * * 1-5 | /research tin công nghệ      (cron)\n"
        "/schedule list — xem lịch · /schedule del <id> — xoá lịch\n"
        "Kết quả gửi về Telegram và VS Code (lịch chạy khi bot Telegram hoặc khung chat VS Code đang mở).")


def parse_schedule_args(args: str) -> tuple[str, object]:
    """``""``/``list`` -> list · ``del <id>`` -> delete · ``<when> <command>`` -> add (when, command) · else help."""
    text = " ".join((args or "").split())
    if not text or text.casefold() in {"list", "ls", "danh sách", "danh sach"}:
        return "list", None
    head, _, rest = text.partition(" ")
    if head.casefold() in {"del", "delete", "rm", "xoá", "xóa", "xoa"}:
        return ("delete", rest.strip()) if rest.strip() else ("help", None)
    if head.casefold() in {"help", "?"}:
        return "help", None
    if parse_time(head) and rest.strip():
        return "add", (parse_time(head), rest.strip())
    if parse_time(text):
        return "help", None
    return "add", (None, text)


def format_schedules(items: list[Schedule]) -> str:
    if not items:
        return "Chưa có lịch nào.\n" + HELP
    lines = ["Lịch đang có (giờ máy):"]
    lines += [f"- {item.id} · {item.when} · {item.command}  (lần tới: {fmt_at(item.next_at)})" for item in items]
    return "\n".join(lines)


def targets_text() -> str:
    return "Telegram + VS Code" if telegram_ready() else "VS Code (chưa cấu hình Telegram)"


def schedule_reply(args: str, store: ScheduleStore | None = None, chat_id: int = 0, user_id: int = 0,
                   now: datetime | None = None) -> str:
    """Answer of ``/schedule <args>`` for every interface."""
    store = store or ScheduleStore()
    action, payload = parse_schedule_args(args)
    if action == "list":
        return format_schedules(store.list())
    if action == "delete":
        return "Đã xoá lịch." if store.remove(str(payload)) else f"Không có lịch id={payload}."
    if action == "add":
        when, command = payload
        try:
            if when is None:
                rule, command = split_when(command, now)
            else:
                rule = parse_when(when, now)
            if not command.strip():
                raise WhenError("Thiếu lệnh cần chạy sau thời gian.")
            item = store.add(rule, command, chat_id, user_id, now)
        except ValueError as exc:
            return f"{exc}\n\n{HELP}"
        return (f"Đã lên lịch {item.id}: {item.when} chạy `{item.command}`.\n"
                f"Lần tới: {fmt_at(item.next_at)} · gửi kết quả về {targets_text()}.")
    return HELP


# --------------------------------------------------------------------------- results: VS Code inbox, Telegram
class Inbox:
    """Results waiting for the VS Code panel (it asks every few seconds while open)."""

    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else data_dir() / "schedule_inbox.json"
        self._lock = threading.Lock()
        self._file_lock = _FileLock(self.path.with_suffix(".lock"))

    def _read(self) -> list[dict]:
        try:
            rows = json.loads(self.path.read_text(encoding="utf-8"))
            return rows if isinstance(rows, list) else []
        except (OSError, ValueError):
            return []

    def _write(self, rows: list[dict]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.path)

    def add(self, item: Schedule, text: str, now: datetime | None = None) -> None:
        now = now or datetime.now()
        oldest = (now - timedelta(days=INBOX_DAYS)).isoformat()
        with self._lock, self._file_lock:
            rows = [r for r in self._read() if r.get("at", "") >= oldest]
            rows.append({"id": uuid.uuid4().hex[:8], "schedule": item.id, "at": now.isoformat(timespec="seconds"),
                         "title": f"⏰ {item.when} · {item.command}", "text": text})
            self._write(rows[-MAX_INBOX:])

    def add_text(self, title: str, text: str, now: datetime | None = None) -> None:
        """A message without a /schedule job behind it (reminder, watched page, finished video)."""
        now = now or datetime.now()
        with self._lock, self._file_lock:
            rows = [*self._read(), {"id": uuid.uuid4().hex[:8], "schedule": "", "at": now.isoformat(timespec="seconds"),
                                    "title": title, "text": text}]
            self._write(rows[-MAX_INBOX:])

    def take(self) -> list[dict]:
        with self._lock, self._file_lock:
            rows = self._read()
            if rows:
                self._write([])
            return rows


def inbox_for(store: ScheduleStore) -> Inbox:
    return Inbox(store.path.parent / "schedule_inbox.json")


def missed_text(item: Schedule) -> str:
    return (f"Lịch lúc {item.due_at:%H:%M %d/%m} chưa chạy: lúc đó hub không hoạt động và đã quá {catchup_minutes()} phút. "
            f"Vẫn cần thì bạn gửi lại: `{item.command}`")


def telegram_ready() -> bool:
    return bool(os.getenv("HUB_TELEGRAM_BOT_TOKEN", "").strip() and _allowed_chat())


def _allowed_chat() -> int:
    try:
        return int(os.getenv("HUB_TELEGRAM_ALLOWED_USER_ID", "").strip() or 0)
    except ValueError:
        return 0


def send_telegram_file(chat_id: int, path, token: str) -> None:
    """One file through the Bot API: a picture as a photo, anything else as a document (multipart by hand)."""
    import urllib.request
    path = Path(path)
    photo = path.suffix.lower() in {".png", ".jpg", ".jpeg"} and path.stat().st_size < 9_000_000
    method, field_name = ("sendPhoto", "photo") if photo else ("sendDocument", "document")
    mark = uuid.uuid4().hex
    name = path.name.replace('"', "_")
    body = (f"--{mark}\r\nContent-Disposition: form-data; name=\"chat_id\"\r\n\r\n{chat_id}\r\n"
            f"--{mark}\r\nContent-Disposition: form-data; name=\"{field_name}\"; filename=\"{name}\"\r\n"
            "Content-Type: application/octet-stream\r\n\r\n").encode("utf-8") + path.read_bytes() + \
        f"\r\n--{mark}--\r\n".encode("ascii")
    request = urllib.request.Request(f"https://api.telegram.org/bot{token}/{method}", data=body,
                                     headers={"Content-Type": f"multipart/form-data; boundary={mark}"})
    with urllib.request.urlopen(request, timeout=120) as response:
        response.read()


def send_telegram(chat_id: int, text: str, post=None, buttons=None, files=None, send_file=send_telegram_file) -> bool:
    """Send a result through the Bot API over HTTP (used when the job ran outside the Telegram bot).
    ``buttons``: rows of (label, quick command); ``files``: paths sent after the text."""
    token = os.getenv("HUB_TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = chat_id or _allowed_chat()
    if not token or not chat_id:
        return False
    if post is None:
        import urllib.request

        def post(url: str, payload: dict) -> None:
            request = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"),
                                             headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(request, timeout=20) as response:
                response.read()
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    try:
        for start in range(0, max(len(text), 1), 3900):
            payload = {"chat_id": chat_id, "text": text[start:start + 3900], "disable_web_page_preview": True}
            if buttons and start + 3900 >= len(text):
                payload["reply_markup"] = {"inline_keyboard": [
                    [{"text": label, "callback_data": f"q|{command}"} for label, command in row] for row in buttons]}
            post(url, payload)
        for path in files or []:
            send_file(chat_id, path, token)
    except Exception:
        swallowed()
        return False
    return True


def run_due(runner, *, now: datetime | None = None, store: ScheduleStore | None = None,
            inbox: Inbox | None = None, telegram=send_telegram, users: set[int] | None = None) -> int:
    """One tick outside the Telegram bot (VS Code backend): run due jobs, put each result in the VS Code inbox
    and send it to Telegram. ``runner(command, schedule)`` returns the reply text."""
    store = store or ScheduleStore()
    inbox = inbox or inbox_for(store)
    ran, missed = 0, []
    try:
        ready = store.due(now, users=users if users is not None else {0, _allowed_chat()}, missed=missed)
    except StoreDamaged as exc:
        inbox.add_text("⚠️ Lịch chạy", str(exc), now)
        telegram(0, f"⚠️ {exc}")
        return 0
    for item in missed:
        inbox.add(item, missed_text(item), now)
        telegram(item.chat_id, f"⏰ {item.when} · {item.command}\n\n{missed_text(item)}")
    for item in ready:
        try:
            reply = runner(item.command, item)
        except Exception as exc:              # one broken job must not stop the others
            reply = f"Lịch {item.id} lỗi: {type(exc).__name__}: {exc}"
        inbox.add(item, reply, now)
        telegram(item.chat_id, f"⏰ {item.when} · {item.command}\n\n{reply}")
        ran += 1
    return ran
