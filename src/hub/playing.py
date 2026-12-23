"""What YouTube on the screen does, told in words that match what is really on the screen (0 requests).

    "full màn hình" · "thoát toàn màn hình" · "đưa youtube lên màn hình" · "chưa thấy youtube đâu" · "đóng youtube"
    "tua tới" · "phát lại từ đầu" · "đang phát gì"

Every reply is written from the state read back after the action, never from the wish. ``tv()`` is where it plays: a tab of
the user's Chrome (``hub.chrome``), or the hub's own window (``hub.player``) with HUB_YOUTUBE_WINDOW=1.
"""
from __future__ import annotations

import json
import re
import time

from . import chrome, intent, player, windows
from .memory.store import data_dir
from .schedules import fold

HOME = "https://www.youtube.com"
CALM = re.compile(r"\b(?:nhac|bai hat|ca khuc|lofi|podcast|radio|audio|am thanh|tieng mua)\b")        # listened to, not watched
_WATCHED = re.compile(r"\b(?:hoat hinh|thieu nhi|cho be|phim|mv|music video|karaoke|lyrics?|cartoon|3d)\b")
KEYS = {"play_pause": "toggle", "volume_up": "up", "volume_down": "down"}      # media key names → player's
WINDOW_ACTIONS = {"full", "exit_full", "show", "close", "forward", "back", "restart", "status"}      # no media key for these


def calm(words: str) -> bool:
    """Something to listen to while doing other things: no full screen unless asked."""
    words = fold(words)
    return bool(CALM.search(words)) and not _WATCHED.search(words)


def tv():
    """The module that plays: both have the same functions."""
    return player if player.enabled() else chrome


def ready() -> bool:
    """The hub can look at what it opens, and control it."""
    from .opener import enabled
    return enabled() and tv().available()


def is_open() -> bool:
    return ready() and tv()._page() is not None


# --------------------------------------------------------------------------- the last video, to open it again
def _last_path():
    return data_dir() / "player_last.json"


def _last() -> str:
    try:
        saved = json.loads(_last_path().read_text(encoding="utf-8"))
        return saved["url"] if time.time() - saved["at"] < 12 * 3600 else ""
    except (OSError, ValueError, KeyError, TypeError):
        return ""


def _remember(url: str) -> None:
    _last_path().parent.mkdir(parents=True, exist_ok=True)
    _last_path().write_text(json.dumps({"url": url, "at": time.time()}), encoding="utf-8")


# --------------------------------------------------------------------------- words
def _clock(seconds: float) -> str:
    minutes, rest = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02d}:{rest:02d}" if hours else f"{minutes}:{rest:02d}"


def buttons(more: bool = False) -> list:
    rows = [[("⏯ Dừng/Phát", "/media toggle"), ("⏭ Tiếp", "/media next")],
            [("⛶ Toàn màn hình", "/media full"), ("✖ Đóng", "/media close")]]
    return [[("📋 Chọn video khác", "/youtube khác")], *rows] if more else rows


def hidden_note(state: player.State) -> str:
    if state.in_front or not windows.supported():
        return ""
    if windows.locked():
        return "\n🔒 Máy đang khoá màn hình nên chưa nhìn thấy được; mở khoá là thấy."
    return "\n⚠️ YouTube chưa lên trước được, đang nằm sau cửa sổ khác. Nhắn «đưa youtube lên màn hình» để thử lại."


def describe(state: player.State | None, extra: str = "") -> str:
    """One honest line or two about the window."""
    if state is None:
        return "YouTube đang đóng."
    if state.error:
        return f"❌ YouTube không phát được video này: {state.error}"
    if not state.video:
        return f"🌐 Đang mở YouTube trên màn hình, chưa phát video nào.{hidden_note(state)}"
    how = " toàn màn hình" if state.fullscreen else ""
    at = f" ({extra})" if extra else f" ({_clock(state.time)}/{_clock(state.length)})" if state.length else ""
    head = f"⏸ Đang dừng{how}" if state.paused else f"▶️ Đang phát{how}"
    notes = "\n(Đang chạy quảng cáo, hết sẽ vào video.)" if state.ad else ""
    notes += "\n🔇 Đang tắt tiếng." if state.muted else ""
    return f"{head}: «{state.title}»{at}{notes}{hidden_note(state)}"


# --------------------------------------------------------------------------- doing
def open_video(url: str, full: bool = True, more: bool = False, extra: str = "") -> str:
    """Play this video in the window; the reply says what is really there afterwards."""
    from .quick import Reply
    state = tv().open_page(url, full=full)
    _remember(url)
    if state.error:
        return Reply(describe(state) + "\nChọn video khác giúp tôi nhé.", buttons=buttons(more)[:1] if more else [], ok=False)
    text = describe(state, extra)
    if state.video and state.paused:
        text += "\nVideo chưa tự chạy; bấm ⏯ để phát."
    return Reply(text, buttons=buttons(more), ok=state.in_front or not windows.supported())


def open_youtube(url: str = HOME, query: str = "") -> str:
    from .quick import Reply
    state = tv().open_page(url)
    name = f"YouTube Kids, tìm «{query}»" if query else "YouTube"
    return Reply(f"🌐 Đã mở {name} {'trên Chrome' if tv() is chrome else 'trên màn hình máy tính'}.{hidden_note(state)}", ok=state.in_front or not windows.supported())


_TIMES = {"gio": 3600, "tieng": 3600, "phut": 60, "giay": 1}


def seconds_in(text: str) -> int:
    """"tua tới 2 phút" → 120; 0 when no length is said."""
    return sum(int(n) * _TIMES[unit] for n, unit in re.findall(r"\b(\d{1,3}) ?(gio|tieng|phut|giay)\b", fold(text)))


def act(action: str, times: int = 1, seconds: int = 0) -> str | None:
    """Do it in the window. None: no window of ours shows a video, use the media keys instead."""
    from .quick import Reply
    action = KEYS.get(action, action)
    if not ready():
        return None
    if action == "close":
        return "✖ Đã đóng YouTube." if tv().close() else None
    if action == "status":
        return Reply(describe(tv().state()), buttons=buttons() if is_open() else [])
    if action in {"show", "full"}:
        if not is_open():
            last = _last()
            return open_video(last) if last else open_youtube()
        full = action == "full"
        state = tv().state()
        if state.video and full:
            tv().fullscreen(True)
        else:
            tv().show()
        state = tv().state()
        if full and not state.video:
            return Reply(describe(state) + "\nChọn một video trước đã, ví dụ «tìm video hoạt hình».", ok=False)
        return Reply(describe(state), buttons=buttons(), ok=state.in_front or not windows.supported())
    if not is_open():
        return None
    if action == "exit_full":
        tv().fullscreen(False)
        return Reply(describe(tv().state()), buttons=buttons())
    state = None
    for _ in range(max(1, min(times, 10)) if action in {"up", "down"} else 1):
        state = tv().control(action, seconds) if seconds else tv().control(action)
    if state is None:
        return None
    if action in {"up", "down"}:
        return f"{'🔊' if action == 'up' else '🔉'} Âm lượng video: {state.volume}%."
    if action == "mute":
        return "🔇 Đã tắt tiếng video." if state.muted else "🔊 Đã bật tiếng video."
    if state.video_id and action in {"next", "prev"}:
        _remember(state.url)
    return Reply(describe(state), buttons=buttons(), ok=not state.error)


def safe(work, *args, **kwargs) -> str | None:
    """Run one of the functions above; a browser that fails is told to the user, never hidden."""
    from .quick import Reply
    try:
        return work(*args, **kwargs)
    except Exception as exc:
        return Reply(f"❌ YouTube không trả lời ({type(exc).__name__}: {exc}). Nhắn lại để tôi mở lại.", ok=False)


# --------------------------------------------------------------------------- sentences
_SCREEN = r"(?:man hinh|screen)"
_NAMES = r"(?:youtube|yt|video|phim|clip)"
_WORDS = [
    ("exit_full", re.compile(rf"\b(?:thoat|tat|bo|huy)(?: khoi)?(?: che do)? (?:full|toan)(?: {_SCREEN})?\b|\bthu nho (?:lai |cua so )?(?:{_NAMES}|man hinh|lai)\b")),
    ("full", re.compile(rf"\b(?:full|toan|day|kin) {_SCREEN}|\bfullscreen\b|\bphong to (?:{_NAMES}|man hinh|len|ra)\b")),
    ("close", re.compile(r"^(?:(?:dong|tat|thoat)(?: cua so| trang| tab| cai)? (?:youtube|yt)|dong (?:cua so |tab )?(?:video|phim|clip)|tat han video)(?: (?:di|lai|giup toi|ho toi|nhe|luon|hien tai))*$")),
    ("show", re.compile(rf"\b(?:chua|khong|chang) (?:thay|hien(?: thi| len)?|len|mo|co)\b.*\b(?:youtube|yt|video)\b"
                        rf"|\b(?:youtube|yt|video)\b.* (?:chua|khong|chang) (?:thay|hien|len|mo)\b"
                        rf"|\b(?:dua|chieu|hien(?: thi)?|keo|mang|bat|cho|de|phat|mo)\b.*\b{_NAMES}\b.*\b(?:len|ra|tren|o)(?: tren| truoc| ngoai)? (?:{_SCREEN}|truoc|tren cung)\b"
                        rf"|\b(?:dua|chieu|hien|keo|mang)\b.*\b(?:len|ra|tren) {_SCREEN}\b"
                        r"|^(?:mo|bat|hien) lai (?:cai )?(?:youtube|yt|video)\b")),
    ("restart", re.compile(r"\b(?:phat|xem|chay|mo|tua)(?: lai)? (?:tu|ve) dau\b(?! den)")),
    ("forward", re.compile(r"\btua (?:toi|nhanh|di|qua|them|len)\b")),
    ("back", re.compile(r"\btua (?:lui|lai|nguoc|ve)\b")),
    ("status", re.compile(r"^(?:dang (?:phat|chieu|mo|xem|chay) (?:video |bai |phim )?(?:gi|nao)|video (?:gi|nao) dang (?:phat|chay|chieu)|youtube dang (?:phat|mo|chieu) gi)\b")),
]
_OTHER_THING = re.compile(r"^(?:mo|bat|khoi dong|open) (?!len\b|full|toan|man hinh|no\b|lai\b)")
# Words that only say where to show it: "mở youtube rồi chiếu lên màn hình hiện tại" searches for nothing
ON_SCREEN = re.compile(
    r"(?: (?:roi|va|xong|de))?(?: (?:hay|cho)(?: (?:toi|minh|be|con|ca nha))?)?(?: (?:chieu|hien(?: thi)?|dua|phat|mo|xem|bat|chuyen|phong to|phong))?(?: (?:no|video|youtube|yt))?(?: (?:o |sang )?che do)?"
    r"(?: (?:len|tren|ra|o|full|toan|day|kin))+ (?:man hinh|screen)(?: (?:hien tai|may tinh|chinh|luon|lon|may|cua toi|video|youtube|giup toi|di|nhe))*"
    r"| fullscreen| full(?= *$)")


def action_of(text: str) -> str | None:
    """The window action a short sentence asks for, else None."""
    from .opener import _NOT_OURS
    if intent.no_wish(text or ""):
        return None                                          # "đừng full màn hình"
    folded = " ".join(fold(text or "").split()).strip(" .!,;:…?")
    if not folded or folded.startswith("/") or len(folded.split()) > 20 or _NOT_OURS.search(folded):
        return None
    action = next((name for name, pattern in _WORDS if pattern.search(folded)), None)
    if action in {"full", "show"} and _OTHER_THING.match(folded) and not re.search(rf"\b{_NAMES}\b", folded):
        return None                                          # "mở word full màn hình"
    return action


def strip_screen_words(raw: str) -> tuple[str, bool]:
    """(the sentence without "lên màn hình", "full màn hình"…, whether there were any). Word for word: accents stay."""
    words, folded = raw.split(" "), " " + fold(raw)
    found = ON_SCREEN.search(folded)
    if not found or len(folded.split()) != len(words):
        return raw, False
    first = len(folded[:found.start()].split())
    count = len(found.group(0).split())
    return " ".join(words[:first] + words[first + count:]).strip(" ,"), True
