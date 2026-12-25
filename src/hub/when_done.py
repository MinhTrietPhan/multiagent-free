"""«khi nào xong thì báo tôi»: wait for something by code, then tell the user or put the computer to rest (hub.until).

    "khi nào pmt studio render xong thì báo tôi" · "render xong chưa"        a window: its title, the words in it, or it closes
    "tắt máy sau khi tải xong"                                              the files that are coming into Downloads
    "theo dõi giá bitcoin, dưới 60k thì báo tôi"                            a coin or a currency, every 10 minutes
    "hết phim này thì tắt máy"                                              the YouTube video on the screen
    /canh · /canh bo <số | hết>                                             what is being waited for

The computer is never turned off by a sentence with a condition that code cannot follow: the user is told so.
"""
from __future__ import annotations

import re

from . import activity, facts, pc, playing, until, windows
from .reminders import _POWER, action_of
from .schedules import fold

_ME = r"(?:toi|minh|em|tui|tao|to)"
_TELL = (rf"(?:nho |hay |nhan tin |nhan |goi |lam on )*(?:bao|nhan|nhac|goi|thong bao|noi|alo|ping)(?: tin| lai| ngay| cho| voi)* {_ME}(?: (?:biet|nhe|nha|voi|mot tieng|mot cau|lien|ngay|a|di|luon|cai))*"
         r"|(?:nho |hay )*(?:bao|thong bao|bao tin)(?: (?:lai|nhe|nha|ngay|di))*")
_WHEN = r"(?:khi nao|bao gio|chung nao|luc nao|khi|sau khi|den khi|cho toi khi|cho den khi|ngay khi|neu|doi|cho|luc|sau luc|toi khi)"
_FIRST = re.compile(rf"(?:{_WHEN} )?(?P<what>.+?)[ ,]+(?:thi |roi |la )*(?P<act>{_TELL}|(?P<rest>(?:tu dong |hay |cho )*(?:tat|khoa|ngu|sleep|shutdown|may|laptop|khoi dong|dua|che do)\b.*))")
_LAST = re.compile(rf"(?P<act>{_TELL}|(?P<rest>(?:tu dong |hay |cho )*(?:tat|khoa|ngu|sleep|shutdown|may|laptop|khoi dong)\b.*?)) {_WHEN} (?P<what>.+)")
_ORDER = re.compile(rf"(?:(?:hay|ban|giup(?: {_ME})?|cho {_ME}|lam on) )*(?:(?:tat|mo|bat|tam dung|chup)\b(?!.*\b(?:sau khi|khi|neu)\b)|(?:dong|dung|giam|tang|chinh|chuyen|gui|thu nho|khoa)\b(?!.*\b(?:xong|sau khi|khi|neu|hoan tat)\b))")
_WATCH = re.compile(rf"^(?:(?:hay|ban|nho|giup(?: {_ME})?) )*(?:theo doi|canh|canh chung|trong|de y)(?: (?:giup|ho|cho)(?: {_ME})?)? ")
_DONE = r"(?:xong(?: het)?(?: (?:viec|roi|xuoi))*|hoan tat|hoan thanh|ket thuc|chay het|done|dong(?: lai)?|tat|xong 100%|100%)"
_WORK = r"(?:dang|da|duoc|bi|no|cai|may|viec|lam|chay|render|xuat|export|tao|dung|xu ly|cai dat|cai|nen|giai nen|convert|chuyen doi|quet|build|copy|chep|video|phim|clip|file|anh|cho|toi|minh|em|giup|ho|voi|xong|het|tren|cua|ung dung|phan mem|app|cua so|chuong trinh|do|nay|kia|hien tai)"
_DOWNLOAD = re.compile(r"\b(?:tai|download|dow|down)\b(?! khoan| lieu)")
_ASK = re.compile(r"(?P<what>.+?) (?:da )?(?:xong|hoan tat|hoan thanh|done)(?: het)? ?(?:chua|chua vay|chua the|roi a|roi ha|khong)(?: (?:vay|the|nhi|a|roi|ha|ban))*|(?P<bare>xong) (?:chua|chua vay)")
_OVER = re.compile(rf"(?P<what>.*?)\b(?P<how>xuong duoi|nho hon|thap hon|giam con|giam xuong|giam toi|giam duoi|xuong con|xuong toi|xuong|duoi|<|vuot qua|vuot|len tren|len toi|len|tang len|tang toi|tren|cao hon|lon hon|qua|cham|toi|>) ?(?:muc |moc )?\$?(?P<n>{facts._AMOUNT[6:-1]}|\d[\d.,]*) ?(?P<unit>usd|do|\$|dong|vnd|d)?")
_LIST = re.compile(r"(?:(?:hub|ban|may) )?(?:dang|co) (?:dang )?(?:canh|theo doi|cho)(?: (?:nhung|cac))? (?:gi|cai gi|viec gi|nhung gi)(?: (?:vay|the|khong|a|ho toi|cho toi))*")
_STOP = re.compile(r"(?:thoi|dung|khoi|khong can|ngung|huy|bo)(?: (?:thoi|khoi|viec|khong|can|co))* (?:canh|theo doi)(?: (?:nua|di|giup|toi|het|viec|do|cai do|no|nhe|roi|a))*")


_STOP_ONE = re.compile(r"(?:(?:thoi|dung|khoi|khong can|ngung|huy|bo|tat) )+(?:canh|theo doi|giam sat)(?: (?:repo|github|server|tien trinh|chuong trinh|file|gia|viec))* (?P<name>.+?)(?: (?:nua|di|nhe|giup toi|cho toi))*")


def _about(row: dict, name: str) -> bool:
    """The user means this watch: its name (or the last part of "owner/name") stands in the sentence."""
    said, about = fold(re.sub(r"https?://github\.com/", "", name)), fold(f"{row.get('repo') or row['about']}")
    return bool(said) and (said in about or about in said or about.split("/")[-1] in said.split())


def _look_for(what: str):
    """The window this is about, and how it was found: by name, by what is being worked on, by what was just talked about."""
    shown = [w for w in windows.open_windows() if not w.title.startswith("Agent Hub")]
    name = " ".join(w for w in re.sub(rf"\b{_DONE}\b", " ", what).split() if not re.fullmatch(_WORK, w))
    if name:
        from .window_control import find
        found = find(name, shown)
        return found[0] if found else None
    busy = [w for w in shown if until.progress(w.title)]
    if len(busy) == 1:
        return busy[0]
    return None


def _talked_about(ctx):
    """The program named in the last things done in this chat ("pmt studio" … "khi nào xong thì báo tôi")."""
    shown = [w for w in windows.open_windows() if not w.title.startswith("Agent Hub")]
    for item in reversed(activity.recent(ctx)[-3:]):
        said = f"{item['said']} {item['done']}"
        for window in shown:
            names = {fold(window.program), fold(re.split(r"\s+[-–—|]\s+", window.title)[-1]), fold(re.split(r"\s+[-–—|]\s+", window.title)[0])}
            if any(len(n) > 3 and re.search(rf"\b{re.escape(n)}\b", fold(said)) for n in names):
                return window
    return None


def _name(window) -> str:
    """"PMT Studio" of "PMT Studio - Rendering 45%", "Word" of "bai.docx - Word"."""
    parts = [p.strip() for p in re.split(r"\s+[-–—|]\s+", window.title) if p.strip()]
    program = re.sub(r"[^a-z0-9]", "", fold(window.program))
    best = next((p for p in parts if re.sub(r"[^a-z0-9]", "", fold(p)) in program or program in re.sub(r"[^a-z0-9]", "", fold(p))), "")
    return best[:50] or parts[-1][:50] if parts else window.program


def _then(act: str) -> str:
    return "" if not act else {"shutdown": "tắt máy", "sleep": "cho máy ngủ", "lock": "khoá máy", "restart": "khởi động lại máy", "hibernate": "cho máy ngủ đông"}[act]


def _said(row: dict, start: str, ctx, act: str) -> str:
    from .quick import Reply
    from .tv_words import _who
    end = f"{_then(act)} (có 1 phút để huỷ)" if act in {"shutdown", "restart"} else _then(act) if act else "nhắn bạn"
    return Reply(f"👀 {start} Xong tôi sẽ {end}.{_who(ctx)}", buttons=[[("✖ Thôi canh", f"/canh bo {row['id']}")]])


def watch_window(window, act: str, ctx) -> str:
    name = _name(window)
    row = until.add("window", ctx, name, act=act, handle=window.handle, pid=window.pid, title=window.title, first=20, **until.words_in(window))
    now = f"đang ghi «{window.title[:80]}»" if until.progress(window.title) else "chưa thấy ghi tiến độ trên tiêu đề, nên tôi chờ nó báo xong hoặc đóng lại"
    return _said(row, f"Tôi canh {name}: {now}.", ctx, act)


def watch_download(act: str, ctx) -> str:
    from .quick import Reply
    parts = until.partials()
    if not parts:
        return Reply("Tôi không thấy file nào đang tải dở trong thư mục Downloads" + (f", nên chưa hẹn {_then(act)}" if act else "") + ". Nếu tải bằng ứng dụng khác (Steam, IDM, torrent), nói tên nó, "
                     f"ví dụ «steam tải xong thì {_then(act) or 'báo tôi'}».", ok=False)
    names = [until.clean_name(p) for p in parts]
    row = until.add("download", ctx, "file đang tải", act=act, names=names, first=15)
    return _said(row, f"Đang tải {len(parts)} file: {', '.join(names[:3])}.", ctx, act)


def watch_price(what: str, found: re.Match, act: str, ctx) -> str | None:
    from .quick import Reply
    coin = next((c for c, names in facts._COINS.items() if re.search(rf"\b(?:{names})\b", what)), "")
    code = "" if coin else next((c for c, names in sorted(facts._CURRENCIES.items(), key=lambda kv: kv[0] == "USD") if re.search(rf"(?<!\w)(?:{fold(names)})(?!\w)", what)), "")
    limit = facts.amount(found["n"])
    if not (coin or code) or not limit:
        return None
    below = bool(re.match(r"(?:xuong|nho|thap|giam|duoi|<)", found["how"]))
    unit = "vnd" if code or (found["unit"] or "") in {"dong", "vnd", "d"} else "usd"
    now = until.price(coin, code, unit)
    name = coin.capitalize() or code
    sign, money = "dưới" if below else "trên", "USD" if unit == "usd" else "₫"
    if (now < limit) if below else (now > limit):
        return f"🔔 {name} đã {sign} {facts._vn(limit)} {money} rồi: hiện {facts._vn(now)} {money}."
    row = until.add("price", ctx, f"{name} {sign} {facts._vn(limit)} {money}", act=act, coin=coin, code=code, unit=unit, limit=limit, below=below, first=600)
    return Reply(f"👀 Tôi xem giá mỗi 10 phút, {name} {sign} {facts._vn(limit)} {money} thì nhắn bạn. Hiện {facts._vn(now)} {money}.", buttons=[[("✖ Thôi canh", f"/canh bo {row['id']}")]])


def watch_video(act: str, ctx) -> str | None:
    from .tv_words import _first
    state = playing.tv().state() if playing.is_open() else None
    if state is None or not state.video:
        return None
    until.drop(lambda r: r["kind"] == "video" and not r["then"])
    row = until.add("video", ctx, f"«{state.title}» hết", act=act or "notify", title=state.title, first=_first(state))
    return _said(row, f"Tôi canh «{state.title}» phát hết.", ctx, act)


def _parts(said: str) -> tuple[str, str] | None:
    """(what is waited for, "" to tell or the power action) of a sentence with a condition."""
    watched = _WATCH.match(said)
    body = said[watched.end():] if watched else said
    if not watched and _ORDER.match(body):
        return None                                                            # "tắt nhạc rồi khoá máy": two things to do now, nothing to wait for
    for pattern in (_FIRST, _LAST):
        if found := pattern.fullmatch(body):
            act = action_of(re.sub(r"^(?:(?:tu dong|hay|cho) )+(?=(?:tat|khoa)\b)", "", found["rest"])) if found["rest"] else ""
            if act is None or act and act not in _POWER:
                continue
            return " ".join(found["what"].replace(",", " ").split()), act
    return None


def ask(what: str, act: str, ctx) -> str | None:
    """Start waiting for ``what``. None: not something code can follow."""
    from .quick import Reply
    if (found := _OVER.fullmatch(what)) and (done := watch_price(found["what"] or what, found, act, ctx)):
        return done
    if re.search(rf"\b(?:{_THIS_VIDEO})\b", what) and re.search(r"\b(?:het|xong|ket thuc)\b", what) and (done := watch_video(act, ctx)):
        return done
    if not re.search(rf"\b{_DONE}\b", what):
        return None
    if _DOWNLOAD.search(what) and not _look_for(re.sub(r"\b(?:tai|download|dow|down)\b", " ", what) if len(what.split()) > 3 else "?"):
        return watch_download(act, ctx)
    rest = " ".join(w for w in re.sub(rf"\b{_DONE}\b", " ", what).split() if not re.fullmatch(_WORK, w))
    window = _look_for(what) or (None if rest else _talked_about(ctx))
    if window:
        return watch_window(window, act, ctx)
    if rest and not act:
        return None                                                            # "khi nào mẹ về xong …": nothing on this computer
    if rest or act and not windows.open_windows():
        return Reply(f"Tôi chưa canh được việc này nên chưa hẹn {_then(act)}. Tôi canh được: ứng dụng đang mở (nói tên nó), file đang tải trong Downloads, video YouTube đang phát. "
                     f"Hoặc hẹn theo giờ: «2 tiếng nữa {_then(act)}».", ok=False)
    shown = [w for w in windows.open_windows() if not w.title.startswith("Agent Hub")][:6]
    if not shown:
        return None
    return Reply(f"Bạn muốn tôi canh cái nào{f' để {_then(act)}' if act else ''}?", buttons=[[(_name(w)[:40], f"/canh id:{w.handle} {act}".strip())] for w in shown], ok=False)


_THIS_VIDEO = r"(?:bai|video|phim|clip|tap)(?: (?:hat|nhac))?(?: (?:nay|do|dang (?:phat|xem|nghe|chieu)|hien tai))"


def is_it_done(what: str, ctx) -> str | None:
    """"render xong chưa": the window's own words, when its title tells how far it is."""
    from .quick import Reply
    if _DOWNLOAD.search(what):
        parts = until.partials()
        if parts:
            return Reply(f"⏳ Chưa xong, còn {len(parts)} file đang tải: " + ", ".join(f"{until.clean_name(p)} ({p.stat().st_size / 2**20:.0f} MB)" for p in parts[:5]), buttons=[[("👀 Xong thì báo tôi", "/canh tai xong")]])
        return "✅ Không còn file nào đang tải trong Downloads."
    window = _look_for(what) or (_talked_about(ctx) if not what or all(re.fullmatch(_WORK, w) for w in what.split()) else None)
    if window is None or not until.progress(window.title):
        return None                                                            # the /pc agent can look inside
    return Reply(f"⏳ Chưa xong: {_name(window)} đang ghi «{window.title[:90]}».", buttons=[[("👀 Xong thì báo tôi", f"/canh id:{window.handle}")]])


def listing() -> str:
    from .agents.pc import watch
    from .quick import Reply
    rows = until.load()
    lines = [f"- {r['about']}" + (f" → {_then(r['act'])}" if r.get("act") and r["act"] != "notify" else "") for r in rows]
    lines += [line for line in watch.running().splitlines() if line.startswith("- ")] if watch.load() else []
    if not lines:
        return "Tôi không canh gì cả. Ví dụ: «render xong thì báo tôi», «tải xong thì tắt máy», «bitcoin dưới 60k thì báo tôi»."
    return Reply("👀 Đang canh:\n" + "\n".join(lines), buttons=[[(f"✖ {r['about'][:32]}", f"/canh bo {r['id']}")] for r in rows[:6]])


def canh_command(arg: str, ctx) -> str:
    """/canh [câu | bo <id | hết>]"""
    said = fold(" ".join((arg or "").split())).strip(" .!")
    if not said:
        return listing()
    if found := re.fullmatch(r"(?:bo|xoa|huy|thoi) (\w+)", said):
        everything = found[1] in {"het", "tat"}
        gone = until.drop(lambda r: everything or r["id"] == found[1])
        if everything:
            from .agents.pc import watch
            watch.clear()
        return f"✖ Đã thôi canh {', '.join(r['about'] for r in gone)}." if gone else "Không có việc canh đó."
    if not pc.enabled():
        return "Điều khiển máy đang tắt (HUB_PC=0 trong .env)."
    if found := re.fullmatch(r"(pid:|chay )(\w+)", said):
        from . import proc_watch
        return proc_watch.run_again(found[2], ctx) if found[1] == "chay " else proc_watch.by_pid(int(found[2]), ctx) if found[2].isdigit() else "Số tiến trình không đúng."
    if found := re.fullmatch(r"id:(\d+)(?: (shutdown|sleep|lock|restart|hibernate))?", said):
        window = next((w for w in windows.open_windows() if w.handle == int(found[1])), None)
        return watch_window(window, found[2] or "", ctx) if window else "Cửa sổ đó đã đóng rồi."
    from .limits import watched
    if done := watched(" ".join(arg.split()), said, ctx):
        return done
    what, act = _parts(said) or (_WATCH.sub("", said), "")
    done = ask(what, act, ctx) or ask(f"{what} xong", act, ctx)
    return done or "Tôi chưa canh được việc này. Tôi canh được: ứng dụng đang mở, server hay script chạy nền, repo GitHub, file đang tải, video đang phát, giá coin và ngoại tệ."


def natural(text: str, ctx) -> str | None:
    raw = " ".join((text or "").split())
    said = fold(raw).strip(" .!?")
    if not said or len(said) > 160 or "\n" in (text or "").strip() or not pc.enabled():
        return None
    if _LIST.fullmatch(said):
        return listing()
    if _STOP.fullmatch(said):
        return canh_command("bo het", ctx) if until.load() else None
    if (found := _STOP_ONE.fullmatch(said)) and (gone := until.drop(lambda r: _about(r, found["name"]))):
        return f"✖ Đã thôi canh {', '.join(r['about'] for r in gone)}."
    if (found := _ASK.fullmatch(said)) and not re.search(r"\bbao cao\b", said):
        return is_it_done(found["what"] or "", ctx)
    if "?" in raw or not (found := _parts(said)):
        return None
    from .intent import no_wish
    from .reminders import find_time
    if no_wish(raw) or find_time(raw) and not _OVER.fullmatch(found[0]):       # "8h tối nhắc tôi khi xong việc"
        return None
    return ask(*found, ctx)
