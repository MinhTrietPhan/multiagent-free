"""More wishes about the YouTube video on the screen (0 requests), next to those of ``hub.playing``.

    "tua tới phút 2" · "tua đến 1:30"             an exact place ("tua tới 2 phút" stays: two minutes further)
    "tốc độ 1.5" · "tốc độ bình thường"           0.25 to 2
    "bật phụ đề" · "tắt phụ đề"
    "lặp lại bài này" · "thôi lặp lại"            the hub starts it again at its end (hub.until)
    "xong bài này thì mở bài …"                   and the next one, in the order they were asked for
"""
from __future__ import annotations

import re

from . import intent, playing, until
from .schedules import fold

_THING = r"(?:(?:video|bai(?: hat)?|clip|phim|nhac|youtube|ca khuc)(?: (?:nay|do|dang (?:phat|mo|xem)|hien tai))?|no|cai nay)"
_NICE = r"(?: (?:di|nhe|nha|a|giup (?:toi|minh)|cho (?:toi|minh)|ho (?:toi|minh)|len|lai|luon|ngay|voi|thoi|cua (?:video|bai)(?: nay)?|" + _THING + r"))*"
_LEAD = r"(?:(?:hay|ban|giup(?: (?:toi|minh))?|cho|lam on|ok|oke|gio|bay gio|a|" + _THING + r")[ ,]+)*"
_PLACE = r"(?:(?P<h>\d{1,2}):)?(?P<m>\d{1,3}):(?P<s>\d{2})|(?:gio (?:thu )?(?P<h2>\d{1,2}) )?phut (?:thu )?(?P<m2>\d{1,3})(?:(?: giay)? (?P<s2>\d{1,2})(?: giay)?| giay (?:thu )?(?P<s4>\d{1,2}))?|giay (?:thu )?(?P<s3>\d{1,4})"
_AT = re.compile(rf"{_LEAD}(?:tua|nhay|chuyen|toi|den|qua|chay|phat|xem|mo|bat|ve|lui)(?: (?:{_THING}|lai|nhanh|thang))*(?: (?:toi|den|sang|qua|ve|tu|o|vao))*(?: doan| cho)? (?:{_PLACE}){_NICE}")
_NUMBER = r"x? ?(?P<n>\d(?:[.,]\d{1,2})?)(?: ?(?:x|lan))?"
_SPEED = re.compile(rf"{_LEAD}(?:(?:chinh|doi|dat|tang|giam|de|chuyen|phat|chay|mo|bat|cho|xem|voi|o) )*(?:(?:toc do|speed)(?: (?:phat|{_THING}))*(?: (?:len|xuong|thanh|ve|la|sang))*|(?:{_THING} )?(?:nhanh|cham)(?: gap)?) (?:{_NUMBER}|(?P<word>binh thuong|goc|chuan|gap doi|gap ruoi|mot nua)){_NICE}"
                    rf"|{_LEAD}tua nhanh (?P<twice>gap doi){_NICE}")
_SUBS = re.compile(rf"{_LEAD}(?P<on>bat|mo|hien|them|tat|bo|an|go)(?: (?:cai|phan))? (?:phu de|sub(?:title)?s?|cc|caption)(?: (?:tieng viet|tieng anh))?{_NICE}")
_AGAIN = r"(?:lap(?: di)?(?: lap)? lai|lap lai lien tuc|loop|repeat|phat di phat lai|nghe di nghe lai|xem di xem lai|phat lap lai|phat lai lien tuc)"
_END = r"(?: (?:hoai|mai|lien tuc|mai mai|suot|vo han|hoai luon|ca ngay|nua))*"
_LOOP = re.compile(rf"{_LEAD}(?:(?:bat|mo|de|phat|che do|tu dong|cho)(?: che do)? )*{_AGAIN}(?: {_THING})?{_END}{_NICE}{_END}")
_NO_LOOP = re.compile(rf"{_LEAD}(?:tat|thoi|bo|dung|huy|ngung|khong|khoi)(?: (?:che do|phat|can))* {_AGAIN}(?: {_THING})?(?: nua)?{_NICE}(?: nua)?{_NICE}")
_THIS = r"(?:bai|video|clip|phim|ban|tap|cai)(?: hat| nhac)?(?: (?:nay|do|dang (?:phat|nghe|xem)|hien tai))?"
_THEN = re.compile(rf"(?:(?:(?:khi(?: nao)?|sau khi|luc nao|doi|cho|neu|den khi) )?(?:(?:phat|nghe|xem|chay|hat) )?(?:xong|het)(?: {_THIS})|(?:khi(?: nao)?|sau khi|doi|cho|den khi) {_THIS}(?: (?:phat|chay|hat))? (?:xong|het|ket thuc)|sau {_THIS}|(?:bai|video|clip) (?:tiep theo|ke tiep|sau))[ ,]+"
                   r"(?:(?:thi|hay|roi|la|minh|toi|cho|giup) )*(?:(?:mo|phat|bat|chuyen(?: sang| qua)?|play|nghe|xem|chay)(?: (?:tiep|sang|cho (?:toi|minh)))*) (?P<next>.+)")
_QUEUE = re.compile(r"(?:(?:hay|cho|giup)(?: (?:toi|minh))? )*(?:them|cho|xep|dua) (?P<next>.+?) (?:vao|vo) (?:danh sach|hang)(?: (?:cho|doi|phat|nhac|tiep theo|ke tiep))*(?: (?:di|nhe|nha|giup toi))*")
_NOT_A_SONG = re.compile(r"(?:may|cua so|den|loa|file|word|excel|zalo|chrome|thu muc|gmail)\b")
_LATER_END = re.compile(r"(?: (?:cho (?:tôi|toi|mình|minh)|giúp tôi|giup toi|nhé|nhe|luôn|luon))+$", re.IGNORECASE)


def _seconds(found: re.Match) -> int:
    g = {k: int(v) for k, v in found.groupdict().items() if v and k[0] in "hms"}
    return (g.get("h", 0) or g.get("h2", 0)) * 3600 + (g.get("m", 0) or g.get("m2", 0)) * 60 + sum(g.get(k, 0) for k in ("s", "s2", "s3", "s4"))


def do(what: str, value: int = 0) -> str | None:
    """"at" (seconds) · "speed" (percent) · "subs_on" · "subs_off" on the video of the screen. None: there is none."""
    from .quick import Reply
    if not playing.is_open() or (state := playing.tv().state()) is None or not state.video:
        return None
    if what == "speed":
        value = max(25, min(200, round(value / 25) * 25))
    if what == "at" and state.length and value >= state.length:
        return Reply(f"Video này chỉ dài {playing._clock(state.length)}, không có đoạn {playing._clock(value)}.", ok=False)
    state = playing.tv().control(what, value)
    if state is None:
        return None
    if what == "at":
        return Reply(playing.describe(state), buttons=playing.buttons())
    if what == "speed":
        return Reply(f"⏩ Đã chỉnh tốc độ {value / 100:g}x cho «{state.title}».", buttons=[[(f"{v / 100:g}x", f"/media toc do {v / 100:g}") for v in (100, 125, 150, 200) if v != value]])
    on = what == "subs_on"
    sure = playing.tv() is playing.player
    return Reply(f"💬 Đã {'bật' if on else 'tắt'} phụ đề." if sure else f"💬 Đã bấm phím {'bật' if on else 'tắt'} phụ đề. Nếu ngược ý thì bấm lần nữa; video không có phụ đề thì sẽ không hiện.",
                 buttons=[] if sure else [[("💬 Bấm lần nữa", "/media phu de")]])


def loop(on: bool, ctx) -> str:
    from .quick import Reply
    old = until.drop(lambda r: r["kind"] == "video" and not r["then"])
    if not on:
        return "➡️ Đã thôi lặp lại." if old else "Hiện không có bài nào đang lặp lại."
    state = playing.tv().state() if playing.is_open() else None
    if state is None or not state.video:
        return Reply("Chưa có video nào đang phát để lặp lại.", ok=False)
    until.add("video", ctx, f"«{state.title}» lặp lại", title=state.title, first=_first(state))
    return Reply(f"🔁 Sẽ lặp lại «{state.title}» tới khi bạn đổi bài hoặc nhắn «thôi lặp lại».{_who(ctx)}", buttons=[[("➡️ Thôi lặp", "/media thoi lap")]])


def then_play(wanted: str, ctx) -> str:
    """Play this when the video on the screen (and those already waiting) is over; right now when nothing plays."""
    from . import opener
    from .quick import Reply
    wanted = _LATER_END.sub("", wanted.strip(" .,!«»\""))
    state = playing.tv().state() if playing.is_open() else None
    if state is None or not state.video:
        return opener.play_youtube(wanted, key=opener.chat_key(ctx))
    until.drop(lambda r: r["kind"] == "video" and not r["then"])               # a loop would never end
    waiting = [r for r in until.load() if r["kind"] == "video"]
    until.add("video", ctx, f"«{state.title}» hết thì mở «{wanted}»", wanted, title=state.title, first=_first(state))
    after = waiting[-1]["then"] if waiting else state.title
    return Reply(f"⏭ Hết «{after}» tôi sẽ mở «{wanted}».{_who(ctx)}", buttons=[[("✖ Bỏ", "/media bo sau"), ("▶️ Mở luôn", "/media next")] if not waiting else [("✖ Bỏ hết bài chờ", "/media bo sau")]])


def _first(state) -> float:
    left = state.length - state.time if state.length else 60
    return min(60.0, max(0.0, left / 2 - 5))


def _who(ctx) -> str:
    from .background import nobody_listening
    note = nobody_listening(ctx) if ctx is not None else ""
    return f"\n{note}" if note else ""


def command(arg: str, ctx) -> str | None:
    """The part of /media for these wishes: "den 2:10" · "toc do 1.5" · "phu de [tat]" · "lap" · "thoi lap" · "sau <bài>" · "bo sau"."""
    said = fold(arg)
    if found := re.fullmatch(rf"(?:den|toi|at) (?:{_PLACE})", said):
        return do("at", _seconds(found)) or _NOTHING
    if found := re.fullmatch(r"(?:toc do|speed) x?(\d(?:[.,]\d{1,2})?)x?", said):
        return do("speed", round(float(found[1].replace(",", ".")) * 100)) or _NOTHING
    if found := re.fullmatch(r"(?:phu de|sub)(?: (bat|tat|on|off))?", said):
        return do("subs_off" if found[1] in {"tat", "off"} else "subs_on") or _NOTHING
    if said in {"lap", "lap lai", "loop"}:
        return loop(True, ctx)
    if said in {"thoi lap", "thoi lap lai", "khong lap"}:
        return loop(False, ctx)
    if said == "bo sau":
        return "✖ Đã bỏ bài chờ phát." if until.drop(lambda r: r["kind"] == "video" and r["then"]) else "Không có bài nào đang chờ."
    if said.startswith("sau ") and len(arg.split()) > 1:
        return then_play(arg.split(None, 1)[1], ctx)
    return None


_NOTHING = "Chưa thấy video YouTube nào đang phát trên màn hình."


def natural(text: str, ctx) -> str | None:
    raw = " ".join((text or "").split()).strip(" .!")
    said = fold(raw)
    if not said or len(said) > 140 or "?" in raw or "\n" in (text or "").strip() or not playing.ready():
        return None
    if _NO_LOOP.fullmatch(said):
        return playing.safe(loop, False, ctx) if until.load() or playing.is_open() else None
    if intent.no_wish(text):
        return None
    if (found := _THEN.fullmatch(said) or _QUEUE.fullmatch(said)) and len(said) == len(raw):
        wanted = raw[found.start("next"):found.end("next")]
        if _NOT_A_SONG.match(found["next"]) or found.re is _QUEUE and not (playing.is_open() or re.match(r"(?:bai|video|nhac)\b", found["next"])):
            return None
        return playing.safe(then_play, wanted, ctx)
    if not playing.is_open():
        return None
    if found := _AT.fullmatch(said):
        return playing.safe(do, "at", _seconds(found))
    if found := _SPEED.fullmatch(said):
        named = {"gap doi": 200, "gap ruoi": 150, "mot nua": 50}.get(found["word"] or found["twice"] or "", 100)
        return playing.safe(do, "speed", round(float(found["n"].replace(",", ".")) * 100) if found["n"] else named)
    if found := _SUBS.fullmatch(said):
        return playing.safe(do, "subs_on" if found["on"] in {"bat", "mo", "hien", "them"} else "subs_off")
    if _LOOP.fullmatch(said):
        return playing.safe(loop, True, ctx)
    return None
