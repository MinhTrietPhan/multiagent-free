"""The user's calendar from its private ICS address, read-only (0 requests).

    /calendar [hôm nay | ngày mai | tuần này | tuần sau | 14]     · "hôm nay tôi có lịch gì"

HUB_CALENDAR_ICS holds one or more addresses (``;`` between them): Google Calendar → Settings → the calendar →
"Secret address in iCal format". Whoever has that address can read the calendar, so it stays in .env and is never shown.
"""
from __future__ import annotations

import os
import re
import time
from datetime import date, datetime, timedelta, timezone

from .schedules import DAY_NAMES, fold

CACHE_SECONDS = 600
MAX_BYTES = 8_000_000
SETUP = ("Chưa cài lịch. Trên máy tính: Google Calendar → Cài đặt → chọn lịch → **Địa chỉ bí mật ở định dạng iCal**, "
         "dán vào `HUB_CALENDAR_ICS` trong Cài đặt (VS Code) hoặc .env rồi khởi động lại bot. "
         "Đừng gửi địa chỉ đó qua chat: ai có nó đều xem được lịch của bạn.")
_cache: dict[str, tuple[float, str]] = {}


class CalendarError(RuntimeError):
    pass


def _download(url: str) -> str:
    import requests
    if not url.startswith("https://"):
        raise CalendarError("địa chỉ lịch phải bắt đầu bằng https:// hoặc webcal://")
    try:
        response = requests.get(url, timeout=20, stream=True, headers={"User-Agent": "agent-hub"})
        response.raise_for_status()
        data = response.raw.read(MAX_BYTES, decode_content=True)
    except requests.RequestException as exc:           # its message holds the secret address
        raise CalendarError(f"không tải được lịch ({type(exc).__name__})") from None
    return data.decode("utf-8", "replace")


def configured() -> bool:
    return bool(os.getenv("HUB_CALENDAR_ICS", "").strip())


def _texts(download=None) -> list[str]:
    out = []
    for url in os.getenv("HUB_CALENDAR_ICS", "").split(";"):
        url = re.sub(r"^webcal://", "https://", url.strip())
        if not url:
            continue
        hit = _cache.get(url)
        if not hit or time.monotonic() - hit[0] > CACHE_SECONDS:
            hit = _cache[url] = (time.monotonic(), (download or _download)(url))
        out.append(hit[1])
    return out


def _unescape(text: str) -> str:
    return re.sub(r"\\([nN,;\\])", lambda m: " " if m.group(1) in "nN" else m.group(1), text).strip()


def _time(value: str, params: str) -> tuple[datetime, bool]:
    """(local naive time, all day)"""
    value = value.strip()
    if re.fullmatch(r"\d{8}", value):
        return datetime.strptime(value, "%Y%m%d"), True
    at = datetime.strptime(value.rstrip("Z"), "%Y%m%dT%H%M%S")
    if value.endswith("Z"):
        return at.replace(tzinfo=timezone.utc).astimezone().replace(tzinfo=None), False
    zone = re.search(r"TZID=\"?([^;:\"]+)", params, re.IGNORECASE)
    if zone:
        from zoneinfo import ZoneInfo
        try:
            return at.replace(tzinfo=ZoneInfo(zone.group(1))).astimezone().replace(tzinfo=None), False
        except (KeyError, ValueError, OSError):         # a Windows zone name: taken as local time
            pass
    return at, False


def _set(event: dict, name: str, params: str, value: str) -> None:
    if name == "SUMMARY":
        event["title"] = _unescape(value) or event["title"]
    elif name == "LOCATION":
        event["where"] = _unescape(value)[:80]
    elif name == "UID":
        event["uid"] = value
    elif name == "DTSTART":
        event["start"], event["all_day"] = _time(value, params)
    elif name == "DTEND":
        event["end"] = _time(value, params)[0]
    elif name == "RRULE":
        event["rule"] = value
    elif name == "EXDATE":
        event["skip"] += [_time(v, params)[0] for v in value.split(",") if v]
    elif name == "RECURRENCE-ID":
        event["replaces"] = _time(value, params)[0]
    elif name == "STATUS":
        event["cancelled"] = value.strip().upper() == "CANCELLED"


def parse(text: str) -> list[dict]:
    """Every VEVENT; ``replaces`` is set on one changed (or cancelled) occurrence of a repeating event."""
    events, current, inner = [], None, 0
    for line in re.sub(r"\r?\n[ \t]", "", text).splitlines():
        if line == "BEGIN:VEVENT":
            current, inner = {"uid": "", "title": "(không tiêu đề)", "where": "", "rule": "", "skip": [], "all_day": False,
                              "start": None, "end": None, "replaces": None, "cancelled": False}, 0
        elif current is None:
            continue
        elif line == "END:VEVENT":
            if current["start"]:
                if current["end"] is None or current["end"] < current["start"]:
                    current["end"] = current["start"] + timedelta(days=1 if current["all_day"] else 0)
                events.append(current)
            current = None
        elif line.startswith("BEGIN:"):                  # VALARM inside an event
            inner += 1
        elif line.startswith("END:"):
            inner -= 1
        elif not inner and ":" in line:
            head, _, value = line.partition(":")
            name, _, params = head.partition(";")
            try:
                _set(current, name, params, value)
            except ValueError:
                continue
    return events


def _starts(event: dict, first: datetime, last: datetime) -> list[datetime]:
    if not event["rule"]:
        return [event["start"]]
    from dateutil.rrule import rrulestr
    rule = event["rule"]
    until = re.search(r"UNTIL=(\d{8}(?:T\d{6}Z?)?)", rule)               # dateutil wants UNTIL like DTSTART: local, naive
    if until:
        at, whole_day = _time(until.group(1), "")
        at += timedelta(hours=23, minutes=59) if whole_day else timedelta(0)
        rule = rule.replace(until.group(0), f"UNTIL={at:%Y%m%dT%H%M%S}")
    return list(rrulestr(rule, dtstart=event["start"]).between(first - (event["end"] - event["start"]), last, inc=True))


def events_between(first: datetime, last: datetime, download=None) -> list[dict]:
    out = []
    for text in _texts(download):
        events = parse(text)
        changed = {(e["uid"], e["replaces"]) for e in events if e["replaces"]}
        for event in events:
            if event["cancelled"]:
                continue
            length = event["end"] - event["start"]
            try:
                starts = _starts(event, first, last)
            except (ValueError, TypeError, ImportError):
                starts = [event["start"]]
            for start in starts:
                if start in event["skip"] or event["rule"] and (event["uid"], start) in changed:
                    continue
                if start < last and (start >= first or start + length > first):
                    out.append({"title": event["title"], "where": event["where"], "all_day": event["all_day"],
                                "start": start, "end": start + length})
    return sorted(out, key=lambda e: (e["start"], e["title"]))


def events_on(day: date, download=None) -> list[dict]:
    first = datetime.combine(day, datetime.min.time())
    return events_between(first, first + timedelta(days=1), download)


def _range(arg: str, today: date) -> tuple[date, int, str]:
    folded = fold(arg)
    if re.search(r"\b(?:ngay )?mai\b|tomorrow", folded):
        return today + timedelta(days=1), 1, "ngày mai"
    if "tuan sau" in folded or "tuan toi" in folded:
        return today + timedelta(days=7 - today.weekday()), 7, "tuần sau"
    if "tuan" in folded:
        return today, 7 - today.weekday(), "từ nay tới hết tuần"
    if days := re.search(r"\b(\d{1,2})\b", folded):
        return today, min(60, max(1, int(days.group(1)))), f"{days.group(1)} ngày tới"
    return (today, 1, "hôm nay") if "hom nay" in folded else (today, 7, "7 ngày tới")


def calendar_command(arg: str, _ctx, now: datetime | None = None, download=None) -> str:
    if not configured():
        return SETUP
    first, days, label = _range(arg, (now or datetime.now()).date())
    start = datetime.combine(first, datetime.min.time())
    try:
        events = events_between(start, start + timedelta(days=days), download)
    except CalendarError as exc:
        return f"📅 Không đọc được lịch: {exc}."
    if not events:
        return f"📅 Không có lịch {label}."
    lines, shown = [f"📅 **Lịch {label}**"], None
    for event in events[:60]:
        day = max(event["start"].date(), first)
        if day != shown:
            shown = day
            lines.append(f"**{DAY_NAMES[day.weekday()].capitalize()} {day:%d/%m}**")
        at = "cả ngày" if event["all_day"] else f"{event['start']:%H:%M}–{event['end']:%H:%M}"
        lines.append(f"- {at} · {event['title']}" + (f" · {event['where']}" if event["where"] else ""))
    return "\n".join(lines)


_WHEN = r"(?:hom nay|ngay mai|mai|tuan nay|tuan sau|tuan toi)"
_ASK = re.compile(rf"(?:xem )?lich (?:cua (?:toi|minh) )?(?P<a>{_WHEN})(?: (?:co gi|the nao))?(?: (?:khong|ko))?"
                  rf"|(?P<b>{_WHEN})(?: (?:toi|minh))? co (?:lich|hen|cuoc hen|cuoc hop|hop)(?: (?:gi|nao))?(?: (?:khong|ko))?"
                  rf"|(?:toi|minh) co (?:lich|hen|cuoc hen|cuoc hop)(?: gi)? (?P<c>{_WHEN})(?: (?:khong|ko))?")


def natural(text: str, ctx) -> str | None:
    found = _ASK.fullmatch(fold(" ".join((text or "").split())).strip(" .!?"))
    if not found or not configured():
        return None
    return calendar_command(found["a"] or found["b"] or found["c"], ctx)
