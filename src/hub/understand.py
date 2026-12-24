"""Sentences whose meaning depends on numbers or on what was just done, read in one place (0 requests).

    "nhỏ lại còn 30 thôi" · "tăng âm lượng tối đa" · "to quá" · "nữa đi"          the volume
    "chưa đóng mà" · "chưa thấy đâu" · "nó vẫn chạy" · "vẫn chưa full"            the last thing did not work: look again
    "cái khác đi" · "quay lại cái cũ" · "tắt đi" · "bật lại"                       more of the video just talked about

Two rules hold for all of them, because a wrong act is worse than a question:

* every word has to be one this module knows. One word too many ("nhỏ lại font chữ còn 12") and it is not ours: the chat
  agent reads the sentence with the whole conversation (one request).
* a complaint never repeats an act blindly. The hub looks at the computer first, then says or does what fits.
"""
from __future__ import annotations

import re

from . import activity, intent
from .schedules import fold

FRESH = 600                                     # seconds: how long "nữa đi" still means the last act

# --------------------------------------------------------------------------- the volume
_VOLUME = r"(?:am luong|am thanh|volume|vol|tieng|loa)"
_LOUD = re.compile(rf"\b(?:tang|to|lon|them|vang)\b|\b(?:mo|bat|van)\b(?=.* (?:to|lon|len)\b)|{_VOLUME} len\b")
_SOFT = re.compile(r"\b(?:giam|nho|ha|bot|xuong)\b|\bbe (?:lai|xuong|hon|bot|tieng)\b")          # "be" is also "bé", the child
_ABOUT_VOLUME = re.compile(rf"\b{_VOLUME}\b|\b(?:van|mo|bat|de|cho|vang) (?:to|nho)\b|\b(?:to|nho|be) (?:len|lai|xuong|hon|bot|qua|the|tieng)\b"
                           r"|^(?:tang|giam)(?: len| xuong| them| bot| con| toi)* \d+ ?(?:%|phan tram|nac)(?: nua| di| luon| nhe| thoi)*$"
                           r"|\bnho qua\b.*\bnghe\b|\bnghe\b.*\bnho qua\b|\bnghe nho\b")
_MAX = re.compile(r"\b(?:toi da|max|maximum|het (?:co|muc|nac|cung)|(?:to|lon|cao) nhat|kich tran)\b")
_NUMBER = re.compile(r"(?P<to>\b(?:con|xuong|len|ve|toi|den|muc|o|thanh|bang|khoang|la) )?\b(?P<n>\d{1,3})\b ?(?P<unit>%|phan tram|diem|nac|lan)?")
_FILLERS = frozenset("""a ah oi u uh um ok oke nay ne ma nhe nha nhi di thoi luon voi giup gium dum ho cho toi minh tui em anh be con ban may tinh cai nay do no
    len xuong lai con ve toi den muc o thanh bang khoang la them bot hon nua chut ti teo xiu it nhieu han qua lam the vay kia roi van
    dang hay lam on hien tai cua sao khong chang ro duoc va de thi mot video nhac phim bai clip youtube yt dang phat xem nghe dau gi chinh dat dieu ngay bay gio""".split())
_VOLUME_WORDS = frozenset("""am luong thanh volume vol tieng loa tang giam to nho lon be ha van vang mo bat vua phai toi da max maximum het co nac cung nhat cao kich tran phan tram lan diem""".split())


def _words(text: str) -> str:
    return re.sub(r"[.,!;:…]+(?=\s|$)", " ", fold(" ".join((text or "").replace("%", " % ").split()))).replace(" %", "%").strip()


def _only(folded: str, *known) -> bool:
    """Every word is a known one (numbers aside)."""
    vocabulary = frozenset().union(*known)
    return all(w in vocabulary for w in re.findall(r"[^\W\d_]+", folded))


def volume(text: str, last: str = "") -> tuple[str, int] | None:
    """("set", percent) or ("up" | "down", steps); steps 0 = the usual amount. ``last``: the volume was just talked about
    ("up", "down", "set"), so "nữa đi" or "70 thôi" are about it too."""
    folded = _words(text)
    if intent.refused(text or "") and not re.search(r"\b(?:to|nho) qua\b", folded):                  # "không tăng âm lượng"; "đừng to quá" is a wish
        return None
    if re.search(r"\btieng (?:anh(?! oi)|on)\b", folded):                    # "tăng tiếng anh", "giảm tiếng ồn"
        return None
    if not folded or "?" in (text or "") or len(folded.split()) > 14 or not _only(folded, _FILLERS, _VOLUME_WORDS):
        return None
    if re.search(r"\b(?:tat|bat|mo) (?:lai )?(?:tieng|am thanh|am)(?: lai| len)?$|\b(?:gio|phut|giay)\b|\b(?:mot|phan) nua\b", folded):
        return None                                                      # mute is a media key; a time is a timer; half of what?
    if re.search(r"\b(?:bao nhieu|la gi|(?<!nghe )gi|dau)$|\bdung (?:tang|giam|chinh)\b", folded):
        return None                                                      # a question, or an act not wanted
    bare = re.sub(r"\b(?:di|thoi|nhe|nha|luon|a|ma|nua|cho toi|giup toi)\b", " ", folded).split()
    about = bool(_ABOUT_VOLUME.search(folded)) or bool(last) and len(folded.split()) <= 5
    if not about or re.search(r"\bqua\b", folded) and not last and len(folded.split()) > 3 \
            and not re.search(rf"\b(?:{_VOLUME}|nghe|nhac|video|phim|bai|youtube)\b", folded):
        return None                                                      # "cái bàn to quá"
    if _MAX.search(folded):
        return ("set", 100)
    if re.search(r"\b(?:to|lon) qua\b|\b(?:van|con|sao)(?: van| con)? (?:to|lon)\b", folded):
        return ("down", 0)                                               # "to quá" complains: the other way
    if re.search(r"\b(?:nho|be) qua\b|\bnghe nho\b|\b(?:van|con|sao)(?: van| con)? (?:nho|be)\b(?! lai| xuong)|\bkhong nghe (?:gi|ro|duoc)\b", folded):
        return ("up", 0)
    way = "down" if _SOFT.search(folded) else "up" if _LOUD.search(folded) else ""
    numbers = list(_NUMBER.finditer(folded))
    if len(numbers) > 1:
        return None                                                      # "từ 30 lên 50": rare enough for the model
    if numbers:
        found = numbers[0]
        n, unit, to = int(found["n"]), found["unit"] or "", found["to"] or ""
        if unit in {"nac", "lan"}:
            return (way or last if way or last in {"up", "down"} else "up", max(1, n))
        percent = unit in {"%", "phan tram", "diem"}
        change = re.search(r"\b(?:them|bot)\b", folded) or percent and way and not to and n <= 25
        if way and change:
            return (way, -n)                                             # negative: percent, not steps
        if way and not to and not percent and n <= 10:
            return (way, max(1, n))                                      # "tăng âm lượng 5"
        return ("set", min(100, n)) if n <= 100 else None
    if way and re.search(r"\b(?:chut|ti|xiu|teo|it)\b", folded):
        return (way, -10)                                                # a little: a share of the scale, not three big steps
    if way:
        return (way, 5 if re.search(r"\b(?:nhieu|han)\b", folded) else 0)
    if last in {"up", "down"} and re.search(r"\bnua\b", folded) and not [w for w in bare if w not in {"chut", "ti", "xiu", "them", "mot", "it"}]:
        return (last, 0)
    return None


def set_volume(wish: tuple[str, int], key: str = "") -> str:
    from . import chrome, opener, playing
    how, amount = wish
    if how == "set":
        return opener.set_volume(amount)
    if amount < 0:                                # a share of the scale: 15 a step in the hub's own window, 2 for a volume key
        amount = max(1, round(-amount / (15 if playing.is_open() and playing.tv() is not chrome else 2)))
    amount, reply = amount or 3, ""
    while amount > 0:                                                    # one call presses at most 10 times
        reply, amount = opener.media(f"volume_{how}", min(10, amount), key=key), amount - 10
    return reply


# --------------------------------------------------------------------------- after the last act
def kind(item: dict | None) -> str:
    """What the last act was: closed | shown | playing | paused | full | up | down | set | mute | ''."""
    done = (item or {}).get("done", "")
    if done.startswith("✖"):
        return "closed"
    if "Âm lượng" in done[:12] or "âm lượng" in done[:22]:
        return "set" if "máy:" in done else "down" if done.startswith("🔉") else "up"
    if done.startswith("🔇") or "bật tiếng" in done[:20]:
        return "mute"
    if done.startswith("⏸"):
        return "paused"
    if done.startswith("▶"):
        return "full" if "toàn màn hình" in done[:40] else "playing"
    if done.startswith(("🚀", "🪟", "🌐")):
        return "shown"
    return ""


_LEAD = re.compile(r"^(?:(?:u|uh|um|o|ua|e|nay|ne|a|oi|ban|ban oi|bro|sao|ma|roi|thoi|ok|oke|khong|the|vay) )+(?=\S)")
_STILL = r"(?:van(?: con| chua)?|chua|con|khong(?: he)?|co .{0,12}dau|dau co|dau)"
_NOT_CLOSED = re.compile(r"\b(?:chua|van chua|dau (?:co|da)|co) ?(?:dong|tat|thoat|duoc|mat|het)\b.*|\b(?:van|con)(?: con| dang)* (?:mo|hien|do|chay|day|nguyen|thay|bat)\b.*")
_NOT_SEEN = re.compile(r"\b(?:chua|khong|dau|co)(?: he| co)? (?:thay|hien|len|mo|duoc|xuat hien|chay)\b.*|\b(?:o|dang) dau(?: roi| vay)?$|\bthay dau$")
_NOT_PAUSED = re.compile(r"\b(?:van|con|chua)(?: con| dang)? (?:chay|phat|dung|nghe|keu|tat|hat)\b.*")
_NOT_FULL = re.compile(r"\b(?:chua|khong|van chua|van|con)(?: duoc| co)? (?:full|toan|to|kin|day|phong|nho)\b.*")
_FOLLOW_WORDS = frozenset("""chua khong he dong tat thoat duoc mat het mo hien day nguyen thay bat ua sao co dau da xuat chay dung keu hat full toan man hinh kin phong
    khac doi thich cu truoc quay tiep theo truoc bo khoi thong ghet hay lui tua nhanh cai kia nay phai trong tren may ca the xong tuc nao da khi doi tap tinh tu cu""".split())
_COMPLAINT = re.compile(rf"\b{_STILL}\b")


def _next_wish(folded: str) -> str:
    """The plain order a short follow-up about a video stands for."""
    rest = _LEAD.sub("", folded)
    if re.search(r"\b(?:cai|bai|video|doi|kiem|mo|cho)(?: cai| bai| video)? khac\b|^khac\b|\bkhong (?:thich|phai)(?: xem| nghe)? (?:cai|bai|video)? ?(?:nay|do|kia)\b", folded):
        return "video tiếp theo"
    if re.search(r"\b(?:quay lai|lai|tro lai|mo lai) (?:cai|bai|video) (?:cu|truoc|hoi nay|luc nay|do)\b|^(?:cai|bai) (?:cu|truoc)\b", folded):
        return "video trước"
    if re.search(r"^(?:tat|bo|dung)(?: no| di| luon| giup| toi| nhe| chut| ti| xiu| lai| da| mot)*$|\bkhoi (?:xem|nghe|phat)\b", rest):
        return "tạm dừng"
    if re.fullmatch(r"(?:lui|tua lui|quay)(?: lai)?(?: mot)?(?: chut| ti| xiu| teo)*(?: nua| di| nhe)*", rest):
        return "tua lùi"
    if re.fullmatch(r"(?:tua|nhanh)(?: toi| len| di)*(?: mot)?(?: chut| ti| xiu)*(?: nua| di| nhe)*", rest):
        return "tua tới"
    return ""


def after(text: str, item: dict, ctx) -> str | None:
    """A short sentence right after ``item`` (the last act of this chat), or None."""
    from . import opener, playing
    from .quick import Reply
    folded = _words(text)
    if not folded or "?" in (text or "") or len(folded.split()) > 9 or not _only(folded, _FILLERS, _VOLUME_WORDS, _FOLLOW_WORDS):
        return None
    was, key = kind(item), opener.chat_key(ctx)
    if (found := _AT_THE_END.fullmatch(_LEAD.sub("", folded))) and playing.is_open():
        return _at_the_end(found["what"] or "", ctx)
    screen = [("📷 Chụp màn hình", "/screen")]
    if was == "closed" and _NOT_CLOSED.search(folded):
        return _close_again(item, ctx)
    if was in {"shown", "playing", "full", "paused"} and _COMPLAINT.search(folded):
        if was == "paused" and _NOT_PAUSED.search(folded):
            state = playing.tv().state() if playing.is_open() else None
            if state is None or state.paused:
                return Reply((playing.describe(state) if state else "YouTube đang đóng, không có video nào của tôi đang phát.")
                             + "\nNếu vẫn nghe tiếng thì nó phát từ chỗ khác. Bấm để tôi tạm dừng bằng phím media.",
                             buttons=[[("⏯ Phím Dừng/Phát", "/media toggle")], screen])
            return playing.safe(playing.act, "pause")
        if was in {"full", "playing"} and _NOT_FULL.search(folded) and not _NOT_SEEN.search(folded):
            return playing.safe(playing.act, "full")
        if _NOT_SEEN.search(folded):
            if was == "shown" and (name := re.search(r"«([^»]+)»|Đã mở ([^,.\n]{2,40})", item["done"])) and "YouTube" not in item["done"]:
                from .window_control import show_command
                reply = show_command((name.group(1) or name.group(2)).strip(), ctx)
            else:
                reply = playing.safe(playing.act, "show")
            return Reply(str(reply), getattr(reply, "files", ()), [*getattr(reply, "buttons", []), screen], getattr(reply, "ok", True)) if reply else None
    if was == "mute" and item["done"].startswith("🔇") and re.fullmatch(r"(?:(?:bat|mo) )(?:tieng )?(?:lai|len)(?: di| nhe)*", _LEAD.sub("", folded)):
        return opener.media("mute", key=key)
    if was == "paused" and playing.is_open() and re.fullmatch(r"(?:(?:xem|nghe|phat|chay|mo|bat) )?(?:tiep(?: tuc)?|lai)(?: (?:di|nhe|nha|luon|thoi|nao|no))*", folded):
        return playing.safe(playing.act, "play")
    if was in {"playing", "full", "paused"} and playing.is_open() and (wish := _next_wish(folded)):
        return opener.natural_reply(wish, key=key)
    return None


# "xem xong rồi tắt giùm", "hết phim thì tắt máy": when the video ends, not now
_AT_THE_END = re.compile(r"(?:khi(?: nao)? |chung nao |doi |cho |de )?(?:(?:xem|nghe|chay|chieu|phat)(?: (?:xong|het))+|het|xong)(?: (?:phim|video|bai|nhac|clip|tap))?(?: (?:nay|do))?"
                         r" (?:roi |thi |xong )*(?:hay |cu |tu )?tat(?: (?P<what>may(?: tinh)?|video|youtube|phim|nhac))?(?: (?:di|luon|giup|gium|dum|ho|toi|minh|nhe|nha|cho))*")


def _at_the_end(what: str, ctx) -> str:
    from datetime import datetime, timedelta

    from . import playing, reminders
    from .quick import Reply
    state = playing.tv().state()
    if state is None or not state.length or state.length <= state.time:
        return Reply("Tôi chưa biết video này còn bao lâu. Bạn muốn tắt lúc nào? Ví dụ: \"30 phút nữa tắt video\".",
                     buttons=[[("30 phút nữa", "/timer 30 phút tắt video"), ("1 tiếng nữa", "/timer 1 tiếng tắt video")]])
    left = int(state.length - state.time) + 5
    at = (datetime.now() + timedelta(seconds=left)).replace(microsecond=0)
    action = "shutdown" if what.startswith("may") else "pause"
    done = reminders.create(("do", {"kind": "at", "at": at.isoformat(timespec="seconds")}, action), ctx)
    minutes = max(1, round(left / 60))
    more = [] if action == "shutdown" else [[("Tắt luôn máy tính", f"/timer {minutes + 1} phút tắt máy")]]
    return Reply(f"{done}\n(Video còn khoảng {minutes} phút.)", buttons=[*getattr(done, "buttons", []), *more])


def _close_again(item: dict, ctx) -> str:
    """The user still sees it. Close it when it really is there; never guess at another window."""
    from . import windows
    from .opener import BROWSERS
    from .quick import Reply
    from .window_control import _CLOSE, close_command, find
    said = fold(item["said"]).strip(" .!").removeprefix("/close ").removeprefix("/media close")
    named = _CLOSE.match(said)
    name = (named["name"] if named else said) or "youtube"
    shown = windows.open_windows() if windows.supported() else []
    title = next(iter(re.findall(r"«([^»]+)»", item["done"])), "")
    same = [w for w in shown if title and w.title[:80] == title]
    if len(same) == 1:                                                   # it really is still there
        return close_command(f"id:{same[0].handle}", ctx)
    left = same or find(name, shown)                                     # another window of that program: the user picks
    browsers = [w for w in shown if w.program in BROWSERS]
    offer = left or (browsers if "youtube" in name or "YouTube" in item["done"] or "trinh duyet" in name else []) or shown
    gone = f"{'«' + title[:60] + '»' if title else 'cửa sổ đó'} đã đóng rồi, không còn trên máy"
    seen = f"Tôi vừa kiểm tra lại: {gone}{f', nhưng còn {len(left)} cửa sổ khác cùng loại' if left else ''}."
    if not offer:
        return Reply(seen + " Không có cửa sổ nào khác đang mở.", buttons=[[("📷 Chụp màn hình", "/screen")]])
    return Reply(seen + " Cái bạn đang thấy là cái nào? Bấm để đóng:",
                 buttons=[*[[(w.title[:45], f"/close id:{w.handle}")] for w in offer[:6]], [("📷 Chụp màn hình", "/screen")]])


# --------------------------------------------------------------------------- the reader of hub.quick
def natural(text: str, ctx) -> str | None:
    from . import opener
    if not opener.enabled() or len(text or "") > 120:
        return None
    item = activity.latest(ctx, FRESH)
    was = kind(item)
    if wish := volume(text, was if was in {"up", "down", "set"} else ""):
        return set_volume(wish, opener.chat_key(ctx))
    if item is None or getattr(ctx, "interface", "") == "schedule":
        return None
    return after(text, item, ctx)
