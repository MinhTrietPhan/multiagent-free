"""A sentence with several wishes, done as a whole (0 requests).

    "tạm dừng nhạc, giảm độ sáng còn 30 với chụp màn hình gửi tôi"      three acts, three results in one reply
    "đóng zalo với word"                                               one verb, two programs
    "tắt nhạc rồi viết cho tôi một bài thơ"                             the chat agent's: it reads the sentence whole

The readers of ``hub.quick`` take one wish each, and some look for their words anywhere in the sentence: they did the part
they knew and dropped the rest without a word. So the sentence is cut here first, and a part counts only when a reader
knows it (``known`` looks, it never acts). All known: each is done, in order, the ones that lock or stop the computer last.
Some known: nothing is done here, and ``leftover`` keeps the loose readers away from the sentence.
"""
from __future__ import annotations

import re
from itertools import groupby

from .schedules import fold

MAX_PARTS = 6
_CUT = re.compile(r"\s*[,;]\s*(?:(?:và|va|rồi|roi|xong|sau đó|sau do|với|voi|cùng với|đồng thời|dong thoi|xong rồi|kèm|kem)\s+)*"
                  r"|\s+(?:và|va|rồi|roi|xong|sau đó|sau do|với|voi|cùng với|cung voi|đồng thời|dong thoi|kèm|kem|xong rồi|xong roi)\s+(?:(?:thì|thi|sau đó|sau do|cũng|cung|hãy)\s+)?", re.IGNORECASE)
# a part that starts like this is a wish of its own, not the rest of a title or of a list
_ACT = re.compile(r"^(?:(?:hay|nho|giup|cho|ho)(?: (?:toi|minh))? )?(?:mo|dong|tat|bat|thoat|tang|giam|chinh|chuyen|doi|chup|quay|gui|tao|viet|soan|tim|nhac (?:toi|minh)|dich|tinh|tom tat|luu|xoa|xem|doc|"
                  r"kiem tra|khoa|cho may|phat|tam dung|dung|tua|copy|chep|in|goi|dat|ghi|lay|bao|noi|ke|liet ke|tra|nen|giai nen|lam|don|nhan|go|nhap|bam|dang|tai|up|upload|sap xep|len lich|theo doi|cai|chay|so sanh|giai thich) ")
_LISTED = re.compile(r"^(?:(?:hay|ban|lam on) )*(?P<verb>dong|tat|thoat|mo|bat)\b")
_POWER = {"lock", "sleep", "shutdown", "restart", "hibernate"}


def _pieces(text: str) -> list[str]:
    return [p for p in _CUT.split(" ".join((text or "").split()).strip(" .!")) if p.strip()]


def _alone(part: str, ctx) -> str:
    """The kind of the one wish this part is, or "" when no reader here knows it. Looks only, never acts."""
    from . import controls, desktop, opener, playing, reminders, understand, window_control, windows
    folded = fold(part).strip(" .!")
    if action := reminders.action_of(part):
        return f"pc {action}"
    if wish := controls.read(part):
        shown = windows.open_windows() if windows.supported() else []
        if all(window_control.find(v, shown) for k, v in wish[1].items() if k.startswith("app")):       # "tăng âm lượng" is no program "lượng"
            return f"set {wish[0]}"
    if desktop._SCREEN.fullmatch(folded):
        return "screen"
    if understand.volume(part):
        return "volume"
    if found := window_control._CLOSE.match(folded) or window_control._SHOW.match(folded):
        name = next((v for v in found.groupdict().values() if v), "")
        shown = windows.open_windows() if windows.supported() else []
        if name and any(window_control._is_program(name, w.program) for w in window_control.find(name, shown)):
            return f"window {name}"
    if opener.parse_control(part) or playing.action_of(part):
        return "player"
    if opener.parse_natural(part):
        return "open"
    if (found := desktop._OPEN_APP.match(folded)) and (apps := desktop.match_apps(re.sub(r"(?: (?:len|ra|di))+$", "", found["name"]), desktop.installed_apps())) and apps[0][0] >= 80:
        return "app"
    return ""


def split(text: str, ctx) -> tuple[list[tuple[str, str]], list[str]]:
    """([(part, its kind)], the parts nobody here knows). One part when the sentence is a single wish."""
    pieces = _pieces(text)
    if not 2 <= len(pieces) <= MAX_PARTS:
        return [(text, "")], []
    from . import controls, window_control
    if (controls.read(text) or ("",))[0] == "both" or window_control._CLOSE_ALL.match(fold(text)):     # "chia đôi zalo và word", "đóng hết trừ zalo và word"
        return [(text, "")], []
    parts, unknown, verb = [], [], ""
    for piece in pieces:
        kind, folded = _alone(piece, ctx), fold(piece)
        if kind == "open" and not _ACT.match(folded + " "):
            kind = ""
        if not kind and verb and not _ACT.match(folded + " "):
            same = _alone(f"{verb} {piece}", ctx)                       # "đóng zalo, word", "tắt bluetooth và mic": the same verb
            if same == "app" or same.startswith("set ") or same in {f"window {n}" for n in (folded, _bare(folded))}:
                kind, piece = same, f"{verb} {piece}"
        if kind:
            found = _LISTED.match(folded)
            verb = piece.split()[0] if found else verb
            parts.append((piece, kind))
        else:
            unknown.append(piece)
    return parts, unknown


def _bare(name: str) -> str:
    return re.sub(r"(?: (?:di|giup toi|ho toi|nhe|luon|lai|giup|voi))+$", "", name)


def _timed(text: str) -> bool:
    """A time belongs to reminders, which know what "rồi" means there."""
    from .reminders import find_time
    try:
        return find_time(text) is not None
    except ValueError:
        return True


def leftover(text: str, ctx=None) -> bool:
    """Part of this sentence is a wish that nobody here knows: whoever takes the rest would drop it."""
    parts, unknown = split(text, ctx)
    return bool(parts) and any(len(u.split()) > 1 and _ACT.match(fold(u) + " ") for u in unknown)


def natural(text: str, ctx) -> str | None:
    from . import intent, quick
    if len(text or "") > 200 or "?" in (text or "") or "\n" in (text or "").strip() or len(_pieces(text)) < 2 or intent.no_wish(text) or _timed(text):
        return None
    parts, unknown = split(text, ctx)
    kinds = [kind for _part, kind in parts]
    if unknown or len(parts) < 2 or kinds.count("open") and all(k in {"open", "player", "volume", "pc pause", "pc mute"} for k in kinds):
        return None                                                     # a new video takes the place of the old one: hub.opener knows
    if all(k == "app" for k in kinds):
        return None                                                     # hub.desktop opens several programs together
    parts = [next(same) for _kind, same in groupby(parts, key=lambda p: p[1])]           # "khoá máy rồi tắt màn hình" is one act
    parts.sort(key=lambda p: p[1].removeprefix("pc ") in _POWER)
    replies = [(part, quick.natural(part, ctx)) for part, _kind in parts]
    lines = [str(reply) if reply else f"⚠️ Chưa làm được phần «{part}»." for part, reply in replies]
    done = [reply for _part, reply in replies if reply]
    return quick.Reply("\n".join(lines), files=[f for r in done for f in getattr(r, "files", ())],
                       buttons=[row for r in done for row in getattr(r, "buttons", [])][:6], ok=len(done) == len(replies) and all(getattr(r, "ok", True) for r in done))
