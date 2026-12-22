"""Tell the user something before they ask (0 requests): the battery is low, a disk is almost full.

    /alerts                              what is on
    /alerts tắt pin · bật pin            one kind: pin, ổ đĩa (or tất cả)
    /alerts pin 15 · ổ đĩa 20            percent, free GB
    /alerts im 22h-7h · im tắt           quiet hours

Quiet hours and the daily limit hold back everything. Each thing is announced once.
Settings: ``<data dir>/alerts.json``; what was announced: ``alerts_state.json``.
"""
from __future__ import annotations

import json
import re
from datetime import datetime

from .memory.store import data_dir
from .schedules import _FileLock, fold

KINDS = {"pin": "pin", "o dia": "ổ đĩa"}
EVERY = {"pin": 120, "o dia": 1800}             # seconds between looks
MAX_PER_DAY = 12
DEFAULTS = {"off": [], "battery": 20, "free_gb": 10, "quiet": [22, 7]}
HELP = ("Đổi: `/alerts tắt pin` · `/alerts bật pin` · `/alerts pin 15` (%) · "
        "`/alerts ổ đĩa 20` (GB) · `/alerts im 22h-7h` · `/alerts im tắt`")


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


LOOKS = {"pin": _battery, "o dia": _disks}


def quiet(now: datetime, hours) -> bool:
    if not hours or hours[0] == hours[1]:
        return False
    first, last = hours
    return first <= now.hour < last if first < last else now.hour >= first or now.hour < last


def due(now: datetime | None = None, looks=None) -> list[str]:
    """Look at what is due and return the new messages; each is given once."""
    now = now or datetime.now()
    chosen, looks = settings(), looks or LOOKS
    today = f"{now:%Y-%m-%d}"
    if quiet(now, chosen["quiet"]) or _read("alerts_state.json", {}).get("sent", {}).get(today, 0) >= MAX_PER_DAY:
        return []
    kinds = [k for k in looks if k not in chosen["off"]]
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
            count = state.get("sent", {}).get(today, 0) + len(messages)
            _write("alerts_state.json", {**state, **changes, "sent": {today: count}})
        out += messages
    if failed is not None and not out:
        raise failed
    return out


# ----------------------------------------------------------------------------- /alerts
def _kind(text: str) -> str | None:
    text = fold(text).strip()
    names = {"pin": "pin", "battery": "pin", "o dia": "o dia", "o cung": "o dia", "dia": "o dia", "disk": "o dia"}
    return names.get(text)


def _overview(chosen: dict, title: str = "🔔 **Chủ động báo**") -> str:
    from .quick import Reply
    details = {
        "pin": f"khi còn {chosen['battery']}% mà chưa cắm sạc",
        "o dia": f"khi ổ còn dưới {chosen['free_gb']} GB"}
    lines = [f"- {'🔕' if k in chosen['off'] else '✅'} {KINDS[k].capitalize()}: {'đang tắt' if k in chosen['off'] else details[k]}"
             for k in KINDS]
    hours = chosen["quiet"]
    lines.append(f"- 🌙 Giờ im lặng: {hours[0]}h–{hours[1]}h " if hours else "- 🌙 Không có giờ im lặng")
    buttons = [(f"{'Bật' if k in chosen['off'] else 'Tắt'} {KINDS[k]}", f"/alerts {'bật' if k in chosen['off'] else 'tắt'} {KINDS[k]}")
               for k in KINDS]
    return Reply(f"{title}\n" + "\n".join(lines) + f"\n\n{HELP}", buttons=[buttons])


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
    elif number := re.fullmatch(r"(pin|o dia|o cung)(?: truoc| duoi| con)? (\d{1,3})(?: ?(?:%|gb))?", folded):
        key, low, high = ("battery", 5, 90) if number[1] == "pin" else ("free_gb", 1, 500)
        if not low <= int(number[2]) <= high:
            return f"Số phải từ {low} đến {high}."
        chosen[key] = int(number[2])
        chosen["off"] = [k for k in chosen["off"] if k != _kind(number[1])]
    else:
        return HELP
    _write("alerts.json", chosen)
    return _overview(chosen, "🔔 **Đã đổi**")


_SWITCH = re.compile(r"(?P<do>bat|tat|dung) (?:thong bao|canh bao|chu dong bao|bao) (?P<what>pin|o dia|o cung|tat ca)(?: (?:di|nhe|nha|giup toi|cho toi))?")


def natural(text: str, ctx) -> str | None:
    if found := _SWITCH.fullmatch(fold(" ".join((text or "").split()).strip(" .!?"))):
        return alerts_command(f"{'bật' if found['do'] == 'bat' else 'tắt'} {found['what']}", ctx)
    return None
