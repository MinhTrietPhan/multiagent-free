"""Open a page or play a YouTube video on the computer that runs the hub, by code (0 Gemini requests).

    /open youtube · /open gmail · /open vnexpress.net · /open thời tiết hôm nay (Google search)
    /youtube hoạt hình cho bé           finds the top video and plays it
    /youtube tìm hoạt hình · "tìm video hoạt hình"      lists 5 videos to choose from: a button, or "chọn 2"
    "mở youtube bài hát thiếu nhi", "bật nhạc thư giãn", "cho bé xem hoạt hình", "mở gmail giúp tôi"

The page opens in the default browser of the machine running the hub (from Telegram: the computer at home).
Natural sentences are taken only when they clearly ask to open a known site or to play something; anything about
files, code, errors or localhost stays with the agents (/browse, /code…). ``HUB_OPEN=0`` turns it off (a server
with no screen). ``HUB_OPEN_SITES="truong=https://school.example;..."`` adds names of your own.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
import webbrowser
from dataclasses import dataclass

from . import intent
from .schedules import fold

SITES = {
    "youtube": "https://www.youtube.com", "yt": "https://www.youtube.com",
    "youtube kids": "https://www.youtubekids.com", "youtube music": "https://music.youtube.com",
    "gmail": "https://mail.google.com", "mail": "https://mail.google.com", "google": "https://www.google.com",
    "google drive": "https://drive.google.com", "drive": "https://drive.google.com",
    "google docs": "https://docs.google.com", "google sheets": "https://sheets.google.com",
    "google calendar": "https://calendar.google.com", "lich google": "https://calendar.google.com",
    "google maps": "https://maps.google.com", "maps": "https://maps.google.com", "ban do": "https://maps.google.com",
    "google dich": "https://translate.google.com", "dich": "https://translate.google.com",
    "translate": "https://translate.google.com", "google translate": "https://translate.google.com",
    "facebook": "https://www.facebook.com", "fb": "https://www.facebook.com", "messenger": "https://www.messenger.com",
    "zalo": "https://chat.zalo.me", "tiktok": "https://www.tiktok.com", "instagram": "https://www.instagram.com",
    "spotify": "https://open.spotify.com", "zing mp3": "https://zingmp3.vn", "zingmp3": "https://zingmp3.vn",
    "netflix": "https://www.netflix.com", "shopee": "https://shopee.vn", "lazada": "https://www.lazada.vn",
    "tiki": "https://tiki.vn", "github": "https://github.com", "chatgpt": "https://chatgpt.com",
    "gemini": "https://gemini.google.com", "claude": "https://claude.ai", "vnexpress": "https://vnexpress.net",
    "tuoi tre": "https://tuoitre.vn", "dan tri": "https://dantri.com.vn", "thanh nien": "https://thanhnien.vn",
}
BROWSERS = {"chrome", "msedge", "firefox", "brave", "opera", "vivaldi", "browser", "coccoc"}
NAMES = {"https://www.youtube.com": "YouTube", "https://www.youtubekids.com": "YouTube Kids",
         "https://mail.google.com": "Gmail", "https://chat.zalo.me": "Zalo Web"}

# Longest first: "mở cho bé xem" must not stop at "mở".
_VERB = re.compile(r"^(?:(?:hay|vui long|lam on)\s+)?(?:(?:mo|bat|phat) cho (?:be|con|em|chau)(?: xem)?|"
                   r"cho (?:be|con|em|chau) xem|(?:cho (?:toi|minh|tui) )?nghe(?= (?:bai|nhac|ca khuc|podcast)\b)|mo|bat|phat|chieu|vao|open|play)(?:\s+(?:giup|gium|ho|cho)"
                   r"(?:\s+(?:toi|minh|tui))?)?\s+")
_POLITE = re.compile(r"(?:\s+(?:giup|gium|ho)(?:\s+(?:toi|minh|tui))?)?(?:\s+(?:voi|di|nhe|nha|a|please))?$")
_YOUTUBE = re.compile(r"\b(?:youtube|yt)\b")
_MEDIA = re.compile(r"^(?:nhac|bai hat|bai(?! (?:tap|giang|viet|van|hoc|thi|lam|bao|thuyet|kiem|toan|doc|dang|nay|do|kia)\b)(?= \w+ \w)|ca khuc|video|clip|phim hoat hinh|hoat hinh|chuong trinh|ca nhac|truyen co tich|"
                    r"phim|mv|karaoke|lofi|podcast)\b")
_KIDS = re.compile(r"\b(?:be|con|tre em|thieu nhi|em be|chau|kids?)\b")
_NOT_OURS = re.compile(r"\b(?:file|tep|thu muc|folder|du an|project|localhost|code|ma nguon|terminal|cmd|"
                       r"powershell|git|branch|server|port|(?:bi|bao|sua|xem) loi)\b|[\\/]|https?:|"
                       r"\.(?:py|js|ts|md|json)\b")
_QUESTION = re.compile(r"\b(?:the nao|lam sao|duoc khong|co duoc|o dau|la gi|bao gio|tai sao|vi sao)\b")
_POINTLESS = re.compile(r"\b(?:lam gi|it thoi|thi sao|chua)(?: (?:vay|nhi|the|a|ha))*$")         # "mở youtube làm gì"
_TRAILING = re.compile(r"[\s.!,;:…]+$")


@dataclass
class Video:
    id: str
    title: str
    channel: str = ""
    length: str = ""

    @property
    def url(self) -> str:
        return f"https://www.youtube.com/watch?v={self.id}"


def enabled() -> bool:
    return os.getenv("HUB_OPEN", "1").strip().lower() not in {"0", "false", "no", "off"}


def sites() -> dict[str, str]:
    found = dict(SITES)
    for entry in os.getenv("HUB_OPEN_SITES", "").split(";"):
        name, sep, url = entry.partition("=")
        if sep and name.strip() and url.strip().startswith(("http://", "https://")):
            found[fold(" ".join(name.split()))] = url.strip()
    return found


def _display_problem() -> str:
    if not enabled():
        return "Mở trang đang tắt (HUB_OPEN=0 trong .env)."
    if sys.platform.startswith("linux") and not (os.getenv("DISPLAY") or os.getenv("WAYLAND_DISPLAY")):
        return "Máy chạy hub không có màn hình (server): không mở trang được."
    return ""


def _raise_browser(before: set[int], opener) -> str:
    """Bring the browser in front after a page was opened in it; a note when it stays behind."""
    from . import player, windows
    if opener is not None or not windows.supported():
        return ""
    own = player.window() if player.enabled() else None      # the YouTube window is the same program
    window = windows.wait_new(before, lambda w: w.program in BROWSERS and (own is None or w.handle != own.handle), 5)
    if window and windows.show(window.handle):
        return ""
    return "\n🔒 Máy đang khoá màn hình nên chưa nhìn thấy được." if windows.locked() else \
        "\n⚠️ Trình duyệt chưa lên trước được, có thể đang nằm sau cửa sổ khác."


def open_in_front(url: str, label: str, opener=None) -> str:
    """Open a page in the default browser and bring that browser to the front."""
    from . import windows
    from .quick import Reply
    before = {w.handle for w in windows.open_windows()} if opener is None else set()
    if error := open_url(url, opener):
        return Reply(error, ok=False)
    note = _raise_browser(before, opener)
    return Reply(f"🌐 Đã mở {label} trên máy tính.{note}", ok=not note)


def open_url(url: str, opener=None) -> str:
    """'' when the browser was asked to open it, else why not."""
    if urllib.parse.urlsplit(url).scheme not in {"http", "https"}:
        return "Chỉ mở được link http/https."
    if problem := _display_problem():
        return problem
    try:
        ok = (opener or webbrowser.open)(url, new=2)
    except Exception as exc:
        return f"Không mở được trình duyệt: {type(exc).__name__}: {exc}"
    return "" if ok is not False else "Không tìm thấy trình duyệt trên máy này."


def resolve(target: str) -> tuple[str, str]:
    """(url, label) for `/open <target>`: a known name, a link or domain, else a Google search."""
    target = target.strip().strip("\"'«»“”")
    known = sites().get(fold(" ".join(target.split())))
    if known:
        return known, NAMES.get(known, target)
    if re.match(r"^https?://\S+$", target):
        return target, target
    if re.match(r"^[\w-]+(\.[\w-]+)+(/\S*)?$", target):
        return "https://" + target, target
    return "https://www.google.com/search?q=" + urllib.parse.quote_plus(target), f"Google: {target}"


# ------------------------------------------------------------------ YouTube
_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
       "Chrome/124.0 Safari/537.36")


def _search_page(query: str) -> str:
    return youtube_page("https://www.youtube.com/results?search_query=" + urllib.parse.quote_plus(query)
                        + "&sp=EgIQAQ%253D%253D")          # videos only (no channels, playlists, shorts shelf)


def youtube_page(url: str) -> str:
    """A public page of YouTube in Vietnamese: titles as they were written, not translated."""
    request = urllib.request.Request(url, headers={"User-Agent": _UA, "Accept-Language": "vi,en;q=0.8",
                                                   "Cookie": "CONSENT=YES+1; SOCS=CAI"})
    with urllib.request.urlopen(request, timeout=12) as response:
        return response.read(3_000_000).decode("utf-8", errors="replace")


def _renderers(node):
    if isinstance(node, dict):
        if "videoRenderer" in node and isinstance(node["videoRenderer"], dict):
            yield node["videoRenderer"]
        for value in node.values():
            yield from _renderers(value)
    elif isinstance(node, list):
        for value in node:
            yield from _renderers(value)


def _text(field) -> str:
    if not isinstance(field, dict):
        return ""
    if "simpleText" in field:
        return str(field["simpleText"])
    return "".join(str(run.get("text", "")) for run in field.get("runs", []) if isinstance(run, dict))


def search_youtube(query: str, fetch=_search_page) -> list[Video]:
    """Top videos for a query, from the public results page (no API key, no Gemini request)."""
    page = fetch(query)
    start = page.find("ytInitialData")
    start = page.find("{", start) if start != -1 else -1
    if start == -1:
        return []
    try:
        data, _ = json.JSONDecoder().raw_decode(page[start:])
    except ValueError:
        return []
    videos = []
    for item in _renderers(data):
        vid = item.get("videoId")
        if not vid or not re.match(r"^[\w-]{11}$", str(vid)) or not item.get("lengthText"):
            continue                                        # no length: a live stream or an upcoming premiere
        videos.append(Video(str(vid), _text(item.get("title")) or "(không tên)", _text(item.get("ownerText")),
                            _text(item.get("lengthText"))))
        if len(videos) >= 5:
            break
    return videos


def kids_mode() -> bool:
    return os.getenv("HUB_YOUTUBE_KIDS", "0").strip().lower() in {"1", "true", "yes", "on"}


# ------------------------------------------------------------------ choosing a video
PICK_SECONDS = 2 * 3600                  # how long "chọn 2" still means the last list of this chat
_LIST = re.compile(r"^(?:tim|chon|liet ke|list|search)(?: (?:giup|gium|ho|cho) (?:toi|minh|tui))?(?: (?:video|clip))?(?: ve)? +(?=\S)")
# "tìm video …", "mở youtube rồi cho tôi chọn video …": a list; "tìm video trong Downloads" is a file (/find)
_ASK_LIST = re.compile(r"^(?:(?:mo|vao|len|tren) (?:youtube|yt)(?: (?:va|roi))?(?: (?:cho|de) (?:toi|minh|tui))? (?:tim|chon)(?: (?:video|clip|phim|nhac))?|"
                       r"(?:tim|chon)(?: (?:giup|gium|ho|cho) (?:toi|minh|tui))?(?: (?:vai|mot so|may|\d))? (?:video|clip)|"
                       r"(?:tim|chon)(?= .*\b(?:tren|o) (?:youtube|yt)$))(?: ve)? (?=\S)")
_OWN_FILE = re.compile(r"\b(?:trong|downloads?|desktop|documents?|may tinh|tren may|o may|file|tep|thu muc|da quay|da luu|da tai|gui|hom qua|gan nhat|moi nhat trong)\b")
_PICK = re.compile(r"^(?:(?:chon|mo|phat|xem|bat)(?: (?:video|clip|bai|cai))?(?: (?:so|thu))?|(?:video|clip)(?: (?:so|thu))?|so) ([1-5])$")


def _lists_path():
    from .memory.store import data_dir
    return data_dir() / "youtube_lists.json"


def _lists() -> dict:
    try:
        saved = json.loads(_lists_path().read_text(encoding="utf-8"))
        return saved if isinstance(saved, dict) else {}
    except (OSError, ValueError):
        return {}


def _remember(key: str, query: str, videos: list[Video]) -> None:
    """The last list of a chat, for "chọn 2" and the "Chọn video khác" button."""
    kept = {k: v for k, v in list(_lists().items())[-19:] if k != key}
    kept[key] = {"at": time.time(), "query": query, "videos": [vars(v) for v in videos]}
    try:
        _lists_path().parent.mkdir(parents=True, exist_ok=True)
        _lists_path().write_text(json.dumps(kept, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass                                                # the buttons still work without it


def _recall(key: str) -> tuple[str, list[Video]]:
    saved = _lists().get(key) or {}
    if time.time() - saved.get("at", 0) > PICK_SECONDS:
        return "", []
    return saved["query"], [Video(**v) for v in saved["videos"]]


def _show_list(query: str, videos: list[Video]) -> str:
    from .quick import Reply
    lines = [f"🔎 **{len(videos)} video cho «{query}»**"]
    for number, video in enumerate(videos, 1):
        extra = " · ".join(x for x in (video.channel, video.length) if x)
        lines.append(f"{number}. {video.title}" + (f" ({extra})" if extra else ""))
    lines.append("\nBấm nút hoặc nhắn «chọn 2» để phát trên máy tính.")
    return Reply("\n".join(lines), buttons=[[(f"{n}. {v.title[:42]} · {v.length}", f"/youtube id:{v.id}")]
                                            for n, v in enumerate(videos, 1)])


def list_youtube(query: str, key: str = "", opener=None, fetch=_search_page) -> str:
    """Up to 5 videos to choose from; nothing opens until the user picks one."""
    query = " ".join((query or "").split())
    if problem := _display_problem():
        return problem
    if _KIDS.search(fold(query)) and kids_mode():           # a child's request stays inside YouTube Kids
        return play_youtube(query, kids=True, opener=opener, fetch=fetch)
    try:
        videos = search_youtube(query, fetch)
    except Exception as exc:
        return f"Chưa tìm được trên YouTube ({type(exc).__name__}). Thử lại sau."
    if not videos:
        return f"Không thấy video nào cho «{query}»."
    _remember(key, query, videos)
    return _show_list(query, videos)


def _play(video: Video, opener=None, more: bool = False, full: bool | None = None) -> str:
    from . import playing
    from .quick import Reply
    extra = " · ".join(x for x in (video.channel, video.length) if x)
    if opener is None and playing.ready():                  # the same tab every time, in front
        return playing.safe(playing.open_video, video.url, full=not playing.calm(video.title) if full is None else full, more=more, extra=extra)
    if error := open_url(video.url, opener):
        return Reply(error, ok=False)
    return Reply(f"▶️ Đang phát trên máy tính: «{video.title}»" + (f" ({extra})" if extra else "") + f"\n{video.url}",
                 buttons=[[("📋 Chọn video khác", "/youtube khác")]] if more else [])


def pick_youtube(choice: str, key: str = "", opener=None) -> str:
    """Play one video of the list: its number, or the id a button carries (works for an old list too)."""
    if problem := _display_problem():
        return problem
    _query, videos = _recall(key)
    if choice.isdigit() and len(choice) == 1:
        if not 1 <= int(choice) <= len(videos):
            return "Danh sách này không có số đó." if videos else "Danh sách đã cũ; tìm lại bằng `/youtube tìm <từ khoá>`."
        return _play(videos[int(choice) - 1], opener, more=True)
    video = next((v for v in videos if v.id == choice), None)
    return _play(video or Video(choice, "video đã chọn"), opener, more=bool(videos))


def _list_request(text: str) -> str | None:
    """The search words of "tìm video hoạt hình", "mở youtube rồi chọn video hoạt hình", else None."""
    raw = re.sub(r"[\s.!,;:…]+$", "", " ".join((text or "").split()))
    folded = fold(raw)
    if not raw or "?" in (text or "") or len(raw) > 160 or _NOT_OURS.search(folded) or _OWN_FILE.search(folded) \
            or _QUESTION.search(folded):
        return None
    found = _ASK_LIST.match(folded)
    if not found:
        return None
    rest = _POLITE.sub("", re.sub(r" (?:tren|o) (?:youtube|yt)\b", "", folded[found.end():])).strip()
    skip = len(folded[:found.end()].split())
    return " ".join(raw.split(" ")[skip:skip + len(rest.split())]) or None


def natural_choice(text: str, ctx, opener=None, fetch=_search_page) -> str | None:
    """"tìm video hoạt hình" → a list; "chọn 2" → plays it, only while this chat has a recent list."""
    if not enabled():
        return None
    key = chat_key(ctx)
    picked = _PICK.match(re.sub(r"[\s.!]+$", "", fold(" ".join((text or "").split()))))
    if picked:
        return pick_youtube(picked.group(1), key, opener) if _recall(key)[1] else None
    query = _list_request(text)
    return list_youtube(query, key, opener, fetch) if query else None


def chat_key(ctx) -> str:
    return f"{ctx.interface}:{ctx.chat_id or ctx.thread}" if ctx is not None else ""


def play_youtube(query: str, *, kids: bool = False, opener=None, fetch=_search_page, key: str = "", full: bool | None = None) -> str:
    from . import playing
    query = " ".join((query or "").split())
    if problem := _display_problem():
        return problem
    watched = opener is None and playing.ready()
    if not query:
        if watched:                                         # already open: show it, do not lose what is playing
            return playing.safe(playing.act, "full" if full else "show") if playing.is_open() else playing.safe(playing.open_youtube)
        return open_in_front("https://www.youtube.com", "YouTube", opener)
    if kids and kids_mode():
        url = "https://www.youtubekids.com/search?q=" + urllib.parse.quote_plus(query)
        if watched:
            return playing.safe(playing.open_youtube, url, query)
        error = open_url(url, opener)
        return error or f"🧸 Đã mở YouTube Kids, tìm «{query}» (chọn video trên màn hình)."
    try:
        videos = search_youtube(query, fetch)
    except Exception as exc:
        videos, why = [], f"{type(exc).__name__}"
    else:
        why = "không thấy video"
    if not videos:
        url = "https://www.youtube.com/results?search_query=" + urllib.parse.quote_plus(query)
        error = open_url(url, opener)
        return error or f"🔎 Đã mở trang tìm «{query}» trên YouTube ({why}: chọn video trên màn hình)."
    _remember(key, query, videos)
    if full is None and playing.calm(query):
        full = False
    return _play(videos[0], opener, more=len(videos) > 1, full=full)


def open_command(arg: str, opener=None, fetch=_search_page) -> str:
    """Reply of `/open <tên trang | link | từ khoá>`."""
    target = (arg or "").strip()
    if not target:
        names = ", ".join(sorted({k for k in sites() if " " not in k and len(k) > 2})[:24])
        return ("Dùng: /open <tên trang | link | từ khoá>. Ví dụ: /open youtube, /open vnexpress.net, "
                f"/open thời tiết hôm nay.\nTên có sẵn: {names}… (thêm tên riêng bằng HUB_OPEN_SITES)")
    folded = fold(target)
    from . import browser_tab
    if folded in browser_tab.NEW_TAB:                          # not words to search for
        return browser_tab.new()
    if _YOUTUBE.search(folded) and folded not in sites():      # "/open let it go trên youtube": play it
        query = " ".join(w for w, f in zip(target.split(), folded.split())
                         if f not in {"youtube", "yt"} and not (f in {"tren", "tu", "o"}
                                                                 and folded.split()[-1] in {"youtube", "yt"}))
        return play_youtube(query, kids=bool(_KIDS.search(folded)), opener=opener, fetch=fetch)
    url, label = resolve(target)
    reply = open_in_front(url, label, opener)
    return reply.with_text(f"{reply}\n{url}") if "🌐" in reply else reply


def youtube_command(arg: str, opener=None, fetch=_search_page, key: str = "") -> str:
    """Reply of `/youtube <từ khoá>` (plays the top video), `/youtube tìm <từ khoá>` (a list), `/youtube 2` (from it)."""
    arg = " ".join((arg or "").split())
    folded = fold(arg)
    if found := re.fullmatch(r"id:([\w-]{11})", arg):
        return pick_youtube(found.group(1), key, opener)
    if re.fullmatch(r"[1-5]", arg) and _recall(key)[1]:
        return pick_youtube(arg, key, opener)
    if folded == "khac":
        query, videos = _recall(key)
        return _show_list(query, videos) if videos else "Danh sách đã cũ; tìm lại bằng `/youtube tìm <từ khoá>`."
    if found := _LIST.match(folded):
        return list_youtube(" ".join(arg.split(" ")[len(folded[:found.end()].split()):]), key, opener, fetch)
    return play_youtube(arg, kids=bool(_KIDS.search(folded)), opener=opener, fetch=fetch, key=key)


def youtube_quick(arg: str, ctx) -> str:
    return youtube_command(arg, key=chat_key(ctx))


# ------------------------------------------------------------------ media keys (the video that is playing)
# The keyboard's media keys: Chrome hands them to the YouTube tab that plays (Next = the next video in the queue or
# "Up next"), like the keys of a laptop or headphones. Windows: keybd_event; Linux: playerctl.
MEDIA_KEYS = {"next": 0xB0, "prev": 0xB1, "play_pause": 0xB3, "mute": 0xAD, "volume_down": 0xAE, "volume_up": 0xAF}
_PLAYERCTL = {"next": ["next"], "prev": ["previous"], "play_pause": ["play-pause"]}
MEDIA_DONE = {
    "next": "⏭ Đã chuyển sang video tiếp theo.", "prev": "⏮ Đã quay lại video trước.",
    "play_pause": "⏯ Đã bấm Tạm dừng/Phát (nhắn lại lần nữa để đổi lại).", "mute": "🔇 Đã bật/tắt tiếng.",
    "volume_down": "🔉 Đã giảm âm lượng.", "volume_up": "🔊 Đã tăng âm lượng.",
}


def press_media(action: str, times: int = 1) -> str:
    """'' when the key was sent, else why not."""
    if problem := _display_problem():
        return problem
    vk = MEDIA_KEYS[action]
    if os.name == "nt":
        import ctypes
        user32 = ctypes.windll.user32
        for _ in range(max(1, min(times, 10))):
            user32.keybd_event(vk, 0, 1, 0)            # KEYEVENTF_EXTENDEDKEY: key down
            user32.keybd_event(vk, 0, 1 | 2, 0)        # + KEYEVENTF_KEYUP
        return ""
    import shutil
    import subprocess
    if action in _PLAYERCTL and shutil.which("playerctl"):
        result = subprocess.run(["playerctl", *_PLAYERCTL[action]], capture_output=True, timeout=5)
        return "" if result.returncode == 0 else "Không tìm thấy trình phát đang chạy (playerctl)."
    return "Điều khiển video đang phát mới hỗ trợ Windows (Linux: cài playerctl)."


def volume_to(text: str) -> int | None:
    """"tăng lên 100% âm lượng", "âm lượng 30%", "tăng tối đa âm lượng" → the level; else None."""
    from .understand import volume
    wish = volume(text)
    return wish[1] if wish and wish[0] == "set" else None


def set_volume(percent: int, press=None) -> str:
    """The computer's volume at this level: down to 0, then up in steps of 2% (the size of a Windows volume key)."""
    percent = max(0, min(100, int(percent)))
    if press is None and os.name != "nt":
        import shutil
        import subprocess
        if shutil.which("pactl"):
            done = subprocess.run(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{percent}%"], capture_output=True, timeout=5)
            return f"🔊 Âm lượng máy: {percent}%." if done.returncode == 0 else "Không chỉnh được âm lượng (pactl lỗi)."
        return "Đặt âm lượng theo % mới hỗ trợ Windows (Linux: cần pactl)."
    if press is None and not enabled():
        return "Điều khiển máy đang tắt (HUB_PC=0 trong .env)."
    press = press or press_media
    error = ""
    for _ in range(5):                                  # a call presses a key at most 10 times
        error = error or press("volume_down", 10)
    if not error and percent:
        for left in range(round(percent / 2), 0, -10):
            error = error or press("volume_up", min(10, left))
    return error or ("🔇 Âm lượng máy: 0%." if not percent else f"🔊 Âm lượng máy: {percent}%.")


_MEDIA_NOUN = re.compile(r"\b(?:youtube|yt|video|clip|bai|nhac|phim|tap)\b")
_CONTROL = [
    ("prev", re.compile(r"\b(?:(?:video|bai|clip|tap|phim) truoc(?: do)?|quay (?:lai|ve) (?:video|bai|clip|tap)|"
                        r"previous|prev)\b")),
    ("next", re.compile(r"\b(?:(?:video|bai|clip|tap|phim)? ?(?:tiep theo|ke tiep|khac)|(?:video|bai|clip|tap|phim) ke|next|skip|bo qua|"
                        r"chuyen (?:sang |qua )?(?:video|bai|clip|tap)|chuyen (?:tiep|di|bai)|qua (?:video|bai|clip|tap))\b")),
    ("volume_up", re.compile(r"\b(?:tang (?:am luong|tieng|volume)|(?:mo|bat|vang) to(?: len| hon)?|(?:to|lon) (?:tieng )?(?:len|hon)|"
                             r"lon (?:len|hon)|volume up)\b")),
    ("volume_down", re.compile(r"\b(?:giam (?:am luong|tieng|volume)|(?:van|mo|bat) nho(?: lai| xuong| hon)?|"
                               r"nho (?:lai|xuong|hon|tieng)|be (?:lai|xuong)|volume down)\b")),
    ("mute", re.compile(r"\b(?:tat tieng|tat am|im lang|mute|unmute|bat (?:lai )?tieng)\b")),
    ("play_pause", re.compile(r"\b(?:tam dung|dung (?:lai|video|nhac|phat|xem)|pause|tiep tuc(?: phat| xem)?|"
                              r"phat tiep|xem tiep|resume|tat (?:video|nhac|youtube))\b")),
]


_BARE_PLAY = re.compile(r"(?:phat|play|pause|dung|tam dung|phat di|phat lai|chay|chay tiep)(?: video| nhac| di| nhe)?")


# "tăng tiếng anh", "chuyển bài này sang tiếng Anh", "qua bài tiếp theo của khoá học": school and writing, not the player
_LESSON = re.compile(r"\btieng (?:anh|viet|phap|nhat|trung|han|duc|nga|y|on)\b|\b(?:khoa hoc|lop hoc|bai (?:tap|hoc|viet|giang|van|bao|thi))\b")
_PLAIN = frozenset("di nhe nha a giup gium ho toi minh cai nay do no luon voi thoi lai ok oke bay gio ngay hien tai hay ban please".split())


def _only_that(folded: str, pattern: re.Pattern) -> bool:
    return all(w in _PLAIN for w in re.findall(r"\w+", pattern.sub(" ", folded)))


def parse_control(text: str) -> tuple[str, int] | None:
    """("next" | "prev" | "play_pause" | "mute" | "volume_up" | "volume_down", times) for a short sentence about the
    video that is playing ("chuyển sang video tiếp theo", "tạm dừng", "to tiếng lên"), else None."""
    raw = " ".join((text or "").split())
    if not raw or raw.startswith("/") or "?" in raw or len(raw) > 140:
        return None
    folded = _TRAILING.sub("", fold(raw))
    if _NOT_OURS.search(folded) or _QUESTION.search(folded) or len(folded.split()) > 18 or intent.no_wish(raw) or _LESSON.search(folded):
        return None
    if _BARE_PLAY.fullmatch(folded):                 # "phát", "dừng", "play": the whole message is the key
        return "play_pause", 1
    if re.search(r"\bdung (?:co )?(?:tang|giam|chinh|bat|tat|mo|chuyen|bo)\b", folded):
        return None                                  # "đừng tăng âm lượng"
    for action, pattern in _CONTROL:
        if not pattern.search(folded):
            continue
        volume = action.startswith("volume") or action == "mute"
        if action.startswith("volume") and (not re.search(r"\b(?:am luong|am thanh|tieng|volume|loa|nhac|video|youtube|bai|phim)\b", folded)
                                            and not _short_volume(folded) or re.search(r"\d(?! ?(?:nac|lan))", folded)):
            return None                      # "nhỏ lại font chữ", or a number nobody explained: the chat agent reads it
        # "next"/"pause" words are common in other talk: they need a video word, or a very short message.
        if not volume and not _MEDIA_NOUN.search(folded) and (len(folded.split()) > 4 or action in {"next", "prev"} and not _only_that(folded, pattern)):
            return None                      # "bỏ qua lỗi này", "chuyển tiếp email"
        if action == "next" and re.search(r"\bkhac\b", folded) and not _MEDIA_NOUN.search(folded):
            return None
        if action == "play_pause" and re.search(r"\btiep tuc\b", folded) and not _MEDIA_NOUN.search(folded) \
                and not re.search(r"\btiep tuc (?:phat|xem)\b", folded):
            return None                      # "tiếp tục" alone: the user asks an agent to go on
        times = 1
        if volume and action != "mute":
            count = re.search(r"\b(\d{1,2})\s*(?:nac|lan|muc)?\b", folded)
            times = int(count.group(1)) if count else (5 if re.search(r"\b(?:nhieu|han|het co)\b", folded) else 3)
        return action, times
    return None


def _short_volume(folded: str) -> bool:
    from .understand import volume
    return volume(folded) is not None


_RESUME = re.compile(r"\b(?:tiep tuc|(?:phat|xem|chay) (?:tiep|lai)|resume)\b|^(?:phat|play|chay)\b")


def _go_on(text: str, key: str) -> bool:
    """"tiếp tục" alone means the paused video, right after the video was the subject; else it is for an agent."""
    from . import activity, playing
    if not re.fullmatch(r"tiep tuc(?: (?:di|nhe|nao))?", fold(" ".join((text or "").split())).strip(" .!")) or not playing.is_open():
        return False
    now, last = playing.tv().state(), activity.last_at(key)
    return bool(now and now.video and now.paused and time.time() - last < 600)


def control_reply(text: str, press=None, key: str = "") -> str | None:
    from . import understand
    if (wish := understand.volume(text)) and wish[0] == "set":
        return set_volume(wish[1], press=press)
    found = parse_control(text) or (("play_pause", 1) if press is None and _go_on(text, key) else None)
    if found is None:
        return None
    action, times = found
    if action == "play_pause":                               # in our window "dừng" never starts a video that was paused
        action = "play" if _RESUME.search(fold(text)) else "pause"
    return media(action, times, press=press, key=key)


def _next_of_list(key: str) -> str | None:
    """"video tiếp theo": the next one of this chat's list while one of them is on the screen."""
    from . import playing
    _query, videos = _recall(key)
    if not videos or not playing.is_open():
        return None
    now = playing.tv().state()
    at = next((n for n, v in enumerate(videos) if now and v.id == now.video_id), None)
    return _play(videos[at + 1], more=True, full=now.fullscreen) if at is not None and at + 1 < len(videos) else None


def media(action: str, times: int = 1, press=None, key: str = "") -> str:
    """Control what plays: exactly, when YouTube is on the screen; with the keyboard's media keys when it plays elsewhere."""
    from . import playing
    if press is None and action == "next" and (done := playing.safe(_next_of_list, key)):
        return done
    if press is None and (done := playing.safe(playing.act, action, times)):
        return done
    action = {"pause": "play_pause", "play": "play_pause", "toggle": "play_pause"}.get(action, action)
    if action in playing.WINDOW_ACTIONS:
        from .quick import Reply
        return Reply("Chưa thấy YouTube đang mở trên màn hình. Nhắn «mở youtube …» hoặc «tìm video …» trước.", ok=False)
    error = (press or press_media)(action, times)
    return error or MEDIA_DONE[action]


# ------------------------------------------------------------------ natural sentences
def parse_natural(text: str) -> tuple[str, str] | None:
    """("youtube", query) / ("site", url) when the sentence clearly asks to open or play something, else None."""
    raw = " ".join((text or "").split())
    if not raw or raw.startswith("/") or "?" in raw or len(raw) > 160 or "\n" in (text or "").strip():
        return None
    folded = _TRAILING.sub("", fold(raw))
    if _NOT_OURS.search(folded) or _QUESTION.search(folded) or _POINTLESS.search(folded) and intent.asks_or_tells(raw):
        return None
    verb = _VERB.match(folded + " ")
    if not verb:
        return None
    # Words map one to one between the folded and the original text: keep the user's accents in the query.
    words = raw.split(" ")
    rest_f = folded[verb.end():].strip() if verb.end() <= len(folded) else ""
    rest_f = _POLITE.sub("", rest_f).strip()
    if not rest_f:
        return None
    skip = len(folded[:verb.end()].split())
    original = " ".join(words[skip:skip + len(rest_f.split())])
    known = sites()
    page = re.sub(r"^(?:trang(?: web)?|web|website|bao) | (?:len|ra)$", "", re.sub(r" (?:len|ra)$", "", rest_f))      # "mở trang vnexpress lên"
    if page in known and not _YOUTUBE.fullmatch(page):
        return ("site", known[page])
    if rest_f in known and not _YOUTUBE.fullmatch(rest_f):
        return ("site", known[rest_f])
    if _YOUTUBE.search(rest_f):
        kept: list[str] = []
        for word, f in zip(original.split(" "), rest_f.split(" ")):
            if f in {"youtube", "yt"}:
                if kept and fold(kept[-1]) in {"tren", "tu", "o"}:
                    kept.pop()                              # "… trên youtube"
                continue
            kept.append(word)
        return ("youtube", " ".join(kept).strip())
    if _MEDIA.match(rest_f):
        return ("youtube", original)
    return None


_NOT_WORDS = re.compile(r"(?:(?:len|ra) )?(?:(?:cho|giup|ho) (?:toi|minh|tui) )?(?:(?:xem|coi) )?")
_NO_QUERY = {"", "lai", "video", "clip", "phim", "lai video", "video lai", "len", "ra", "no"}


def natural_reply(text: str, opener=None, fetch=_search_page, press=None, key: str = "") -> str | None:
    """Control the video that plays ("video tiếp theo", "tạm dừng"), or open a site / play a video."""
    # The reply when the hub should just open/play/control something (0 requests); None means "not for us".
    if not enabled() or intent.no_wish(text or ""):
        return None
    from . import playing, whole
    if press is None and opener is None and whole.leftover(text):
        return None                                          # "tắt nhạc rồi viết một bài thơ": the chat agent does both
    asked, on_screen = playing.strip_screen_words(" ".join((text or "").split()))       # "… rồi chiếu lên màn hình"
    if opener is None and playing.ready() and (window := playing.action_of(text)):
        rest = parse_natural(asked)                          # "mở youtube Doraemon full màn hình" still names a video
        if not (window in {"full", "show"} and rest and rest[0] == "youtube" and fold(rest[1]) not in _NO_QUERY) \
                and (done := playing.safe(playing.act, window, seconds=playing.seconds_in(text))):
            return done
    if on_screen:
        text = asked
    clauses = split_clauses(text)
    opens = [(c, parse_natural(c)) for c in clauses]
    target = next(((c, found) for c, found in opens if found), None)
    if target is None:
        return control_reply(text, press, key)
    # "mở video X và tắt video hiện tại": stop what plays first, so two videos never play over each other.
    replies = []
    for clause, found in opens:
        if found:
            continue
        from . import understand
        if press is None and (wish := understand.volume(clause)) and wish[0] == "set":
            replies.append(set_volume(wish[1]))
            continue
        control = parse_control(clause)
        if control and press is None and playing.is_open():
            if control[0] != "play_pause":                   # the new video takes the place of the one that plays
                replies.append(media(*control))
        elif control and control[0] not in {"next", "prev"}:
            error = (press or press_media)(*control)
            replies.append(error or ("⏸ Đã tạm dừng video đang phát." if control[0] == "play_pause"
                                     else MEDIA_DONE[control[0]]))
    clause, (kind, value) = target
    if kind == "youtube" and (said := _NOT_WORDS.match(fold(value) + " ")):       # "mở youtube lên cho tôi xem"
        value = " ".join(value.split(" ")[len(said.group(0).split()):])
    if kind == "youtube" and len(value.split(" ")) > 2:                             # "mở nhạc chill lên": "lên" is not searched for
        value = re.sub(r"(?: (?:lên|len|giùm|gium|giúp|luôn))+$", "", value, flags=re.IGNORECASE)
    if fold(value) in _NO_QUERY:                             # "mở youtube lên", "mở lại youtube": nothing to search for
        value = ""
    if kind == "site":
        replies.append(open_in_front(value, NAMES.get(value, value), opener))
    else:
        replies.append(play_youtube(value, kids=bool(_KIDS.search(fold(clause))), opener=opener, fetch=fetch, key=key,
                                    full=True if on_screen else None))
    from .quick import Reply
    return Reply("\n".join(replies), buttons=getattr(replies[-1], "buttons", []), ok=getattr(replies[-1], "ok", True))


_SOME_BROWSER = r"(?:(?:trinh duyet )?(?:google )?chrome|trinh duyet(?: web)?)"
_FIRST_BROWSER = re.compile(rf"^(?:(?:hay|ban|lam on) )*(?:mo|bat|vao|khoi dong) {_SOME_BROWSER}(?: len| ra)?(?: (?:cho|giup|ho) (?:toi|minh))?(?: (?:va|roi|xong|de|sau do))*"
                            r" (?:(?P<verb>mo|bat|vao|len|phat|xem|chieu)(?: (?:cho|giup|ho) (?:toi|minh))? |(?=(?:youtube|yt)\b|(?:tim|chon) .*\b(?:youtube|yt|video|clip)\b))")
_IN_BROWSER = re.compile(rf" (?:bang|tren|trong|o|qua|voi|ben) {_SOME_BROWSER}(?: cua (?:toi|minh))?(?= |$)|(?<=\byoutube) chrome$")


def without_browser(text: str) -> str:
    """"mở chrome bật youtube", "mở youtube trên chrome" → "mở youtube": pages open in the browser anyway, and "chrome" is
    not a word to search for. Word for word, so accents stay; a sentence about something else comes back unchanged."""
    words = (text or "").split()
    folded = " ".join(re.sub(r"[,;.!]+$", "", fold(w)) or "-" for w in words)
    if len(folded.split(" ")) != len(words) or "?" in (text or ""):
        return text
    if re.fullmatch(r"(?:mo|bat|khoi dong) trinh duyet (?:google )?chrome(?: .{0,12})?", folded):
        return " ".join([words[0], *words[3:]])                # the program's name is "chrome"
    if found := _FIRST_BROWSER.match(folded):
        skip = len(found.group(0).split())
        words, folded = [*(["mở"] if found["verb"] else []), *words[skip:]], " ".join([*(["mo"] if found["verb"] else []), *folded.split(" ")[skip:]])
    if re.match(r"(?:mo|vao|bat|phat|xem)\b", folded) or re.search(r"\b(?:youtube|yt|video|nhac|phim)\b", folded):
        if (found := _IN_BROWSER.search(folded)) and not (                       # "mở word với chrome": two programs
                found.group(0).startswith(" voi") and not re.search(r"\b(?:youtube|yt|video|nhac|phim|trang|web)\b", folded)):
            first = len(folded[:found.start()].split())
            del words[first:first + len(found.group(0).split())]
    return " ".join(words) if len(words) < len(text.split()) and len(words) > 1 else text


_JOIN = {"va", "roi", "xong", "sau", "and", "then"}


def split_clauses(text: str) -> list[str]:
    """ "mở X và tắt Y" -> ["mở X", "tắt Y"] (on và / rồi / xong / sau đó / , / ;)."""
    clauses, current = [], []
    words = " ".join((text or "").split()).split(" ")
    index = 0
    while index < len(words):
        word = words[index]
        key = fold(word).strip(",;")
        if key in _JOIN and (current or clauses):            # a joining word, also right after a comma
            if key == "sau" and index + 1 < len(words) and fold(words[index + 1]).startswith("do"):
                index += 1                                   # "sau đó"
            elif key == "sau":
                current.append(word)
                index += 1
                continue
            if current:
                clauses.append(" ".join(current))
            current = []
        else:
            bare = word.rstrip(",;")
            current.append(bare)
            if bare != word and current:
                clauses.append(" ".join(current))
                current = []
        index += 1
    if current:
        clauses.append(" ".join(current))
    return [c for c in clauses if c.strip()] or [text]
