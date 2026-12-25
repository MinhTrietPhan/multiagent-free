"""/viral: the videos that did far better than what their own channel usually gets.

    kênh @tenkenh video nào vượt trội · /viral https://www.youtube.com/@tenkenh        one or more channels
    tìm video vượt trội ngách what if đời thường · /viral what if đời thường            the channels YouTube finds for a topic
    /viral xem 2                                                                       Gemini watches that one: why (1 request)

View counts alone rank big channels. Every video is compared with the median of the newest videos of its channel, so a
small channel with one hit is found too. Read from the public pages of YouTube: no key, 0 requests.
"""
from __future__ import annotations

import json
import re
import statistics
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path
from urllib.parse import quote, quote_plus, unquote, urlparse

from . import video
from .faults import swallowed
from .progress import report
from .schedules import fold

LEAST_VIDEOS, YOUNG, OLD = 6, 3, 365        # videos a median needs; days a video needs to collect its views; too old to show what works in a topic now
TIMES, LEAST_VIEWS = 2.0, 1000              # what counts as "vượt trội"; below this a few friends make a hit
MOST_CHANNELS, SHOWN, PER_CHANNEL = 8, 8, 3
FRESH, KEPT = 24 * 3600, 30
SITE = "https://www.youtube.com"


class ViralError(RuntimeError):
    """For the user."""


@dataclass
class Clip:
    id: str
    title: str
    views: int
    days: float | None = None               # age; None = not on the page (Shorts)
    length: str = ""
    channel: str = ""
    usual: int = 0                          # the median of its channel
    times: float = 0.0

    @property
    def url(self) -> str:
        return f"https://youtu.be/{self.id}"


@dataclass
class Channel:
    address: str                            # "/@name"
    name: str
    clips: list[Clip]                       # the newest, at most 30
    subscribers: int = 0
    videos: int = 0                         # all it has
    about: str = ""                         # its own words (keywords, description): YouTube translates the titles, not these


@dataclass
class Trend:
    word: str
    before: int                             # usual views of the older half
    now: int                                # and of the newer half


# --------------------------------------------------------------------------- the pages of YouTube
def _every(node, name: str):
    if isinstance(node, dict):
        if name in node:
            yield node[name]
        for value in node.values():
            yield from _every(value, name)
    elif isinstance(node, list):
        for value in node:
            yield from _every(value, name)


_COUNT = re.compile(r"([\d.,]+) ?(k|m|b|n|tr|t|nghin|ngan|trieu|ty|thousand|million|billion)?(?: ?(?:views?|luot xem|lan xem))?")
_SIZE = {"k": 1e3, "n": 1e3, "nghin": 1e3, "ngan": 1e3, "thousand": 1e3, "m": 1e6, "tr": 1e6, "trieu": 1e6, "million": 1e6,
         "b": 1e9, "t": 1e9, "ty": 1e9, "billion": 1e9}


def views_of(text: str) -> int | None:
    """"1.1M", "228,666 views", "1,2 Tr lượt xem" → a number; None = no view count."""
    found = _COUNT.fullmatch(" ".join(fold(text or "").replace("\u00a0", " ").casefold().split()))
    if not found:
        return None
    digits, unit = found[1].strip(".,"), found[2]
    try:
        if unit:
            return round(float(digits.replace(",", ".")) * _SIZE[unit])
        return int(re.sub(r"[.,]", "", digits))
    except ValueError:
        return None


_AGE = re.compile(r"(\d+) ?(mo|months?|thang|min|minutes?|m|phut|h|hours?|gio|d|days?|ngay|w|weeks?|tuan|y|years?|nam|s|seconds?|giay)\b(?: (?:ago|truoc))")
_DAYS = {"mo": 30, "th": 30, "mi": 1 / 1440, "m": 1 / 1440, "ph": 1 / 1440, "h": 1 / 24, "gi": 1 / 24, "d": 1, "ng": 1, "w": 7, "tu": 7, "y": 365, "na": 365, "s": 0}


def days_of(text: str) -> float | None:
    """"8d ago", "Streamed 1 month ago", "3 tuần trước" → days."""
    found = _AGE.search(fold(text or "").casefold())
    if not found:
        return None
    unit = found[2]
    if unit == "giay":
        return 0.0
    return int(found[1]) * next(_DAYS[key] for key in (unit[:2], unit[:1]) if key in _DAYS)


def clips_in(data: dict) -> list[Clip]:
    """The videos of a channel page (tab Videos or Shorts)."""
    clips = []
    for item in _every(data, "lockupViewModel"):
        about = (item.get("metadata") or {}).get("lockupMetadataViewModel") or {}
        parts = [str((p.get("text") or {}).get("content") or "") for row in _every(about.get("metadata"), "metadataParts") for p in row if isinstance(p, dict)]
        views = next((v for p in parts if (v := views_of(p)) is not None), None)
        if views is None or item.get("contentType") not in {None, "LOCKUP_CONTENT_TYPE_VIDEO"}:        # live now, not out yet, a playlist
            continue
        badges = [str(b.get("text") or "") for b in _every(item.get("contentImage"), "thumbnailBadgeViewModel")]
        clips.append(Clip(str(item.get("contentId") or ""), str((about.get("title") or {}).get("content") or ""), views,
                          next((d for p in parts if (d := days_of(p)) is not None), None), next((b for b in badges if re.fullmatch(r"[\d:]+", b)), "")))
    for item in _every(data, "shortsLockupViewModel"):
        shown = item.get("overlayMetadata") or {}
        views = views_of(str((shown.get("secondaryText") or {}).get("content") or "") or next((str((p.get("text") or {}).get("content") or "").split("·")[0].strip()
                         for row in _every(shown, "metadataParts") for p in row if isinstance(p, dict)), ""))
        found = next((str(v) for v in _every(item.get("onTap"), "videoId")), "")
        if views is not None:
            clips.append(Clip(found, str((shown.get("primaryText") or {}).get("content") or ""), views))
    for item in _every(data, "gridVideoRenderer"):                         # the older layout, still served now and then
        views = views_of(_plain(item.get("viewCountText")))
        if views is not None:
            clips.append(Clip(str(item.get("videoId") or ""), _plain(item.get("title")), views, days_of(_plain(item.get("publishedTimeText")))))
    return list({c.id: c for c in clips if re.fullmatch(r"[\w-]{11}", c.id) and c.title}.values())


def _plain(field) -> str:
    from .opener import _text
    return _text(field)


def _fetch(url: str) -> dict:
    """The data YouTube puts into a public page."""
    from .agents.research.collectors.sites import _embedded_json
    from .opener import youtube_page
    return _embedded_json(youtube_page(url), "ytInitialData") or {}


def with_scheme(text: str) -> str:
    """"youtube.com/@abc" as people type it → a link."""
    return re.sub(r"(?<![\w/.@-])((?:www\.|m\.)?youtube\.com/\S+)", r"https://\1", text)


def address_in(link: str) -> str:
    """The channel in a link ("/@name", "/channel/UC…"), else ""."""
    parsed = urlparse(link if "://" in link else f"https://{link}")
    if (parsed.hostname or "").lower().removeprefix("www.").removeprefix("m.") != "youtube.com":
        return ""
    found = re.match(r"/(@[^/\s]+|(?:channel|c|user)/[^/\s]+)", unquote(parsed.path))
    return f"/{found[1]}" if found else ""


def _owner(link: str, fetch) -> str:
    """The channel of a video."""
    data = fetch(f"{SITE}/watch?v={video_id(link)}")
    for owner in _every(data, "videoOwnerRenderer"):
        for end in _every(owner, "browseEndpoint"):
            if end.get("canonicalBaseUrl") or end.get("browseId"):
                return end.get("canonicalBaseUrl") or f"/channel/{end['browseId']}"
    raise ViralError("Không đọc được kênh của video này. Bạn dán link kênh giúp tôi.")


def video_id(link: str) -> str:
    from .agents.research.collectors.sites import youtube_id
    return youtube_id(link) or ""


def _named_channel(name: str, fetch) -> str:
    for item in _every(fetch(f"{SITE}/results?search_query={quote_plus(name)}&sp=EgIQAg%253D%253D"), "channelRenderer"):      # channels only
        end = next(_every(item.get("navigationEndpoint"), "browseEndpoint"), {})
        if address := end.get("canonicalBaseUrl") or (f"/channel/{item['channelId']}" if item.get("channelId") else ""):
            return address
    raise ViralError(f"YouTube không tìm thấy kênh «{name}». Bạn dán link kênh giúp tôi.")


def _of_topic(topic: str, fetch) -> list[str]:
    """The channels whose videos YouTube shows for these words."""
    found = []
    for item in _every(fetch(f"{SITE}/results?search_query={quote_plus(topic)}&sp=EgIQAQ%253D%253D"), "videoRenderer"):          # videos only
        end = next(_every(item.get("ownerText"), "browseEndpoint"), {})
        if address := end.get("canonicalBaseUrl") or (f"/channel/{end['browseId']}" if end.get("browseId") else ""):
            found.append(address)
    return list(dict.fromkeys(found))[:MOST_CHANNELS]


# --------------------------------------------------------------------------- comparing
def open_channel(address: str, shorts: bool = False, fetch=_fetch) -> Channel:
    data = fetch(f"{SITE}{quote(address, safe='/@%')}/{'shorts' if shorts else 'videos'}")
    own = next(_every(data, "channelMetadataRenderer"), {})
    name, about = str(own.get("title") or unquote(address).strip("/")), " ".join(f"{own.get('keywords') or ''} {own.get('description') or ''}".split())[:200]
    people = videos = 0
    for label in _every(next(_every(data, "pageHeaderViewModel"), {}).get("metadata"), "accessibilityLabel"):       # "418 nghìn người đăng ký, 35 video"
        for part in re.split(r", (?=\d)", fold(str(label)).casefold()):
            count = views_of(re.sub(r" (?:nguoi dang ky|subscribers?|videos?)$", "", part.strip())) or 0
            people, videos = (count, videos) if re.search(r"dang ky|subscriber", part) else (people, count) if "video" in part else (people, videos)
    return Channel(address, name, clips_in(data), people, videos, about)


def trend(clips: list[Clip]) -> Trend | None:
    """The newer half of its videos against the older half. New videos had less time, so a fall only counts when they are not that new."""
    old = sorted((c for c in clips if c.days is not None and c.days >= YOUNG), key=lambda c: c.days)
    if len(old) < 2 * LEAST_VIDEOS - 2:
        return None
    half = len(old) // 2
    now, before = (round(statistics.median(c.views for c in part)) for part in (old[:half], old[half:]))
    if now >= 1.5 * before:
        word = "đang lên"
    elif now > before / 1.5:
        word = "ổn định"
    else:
        word = "đang xuống" if statistics.median(c.days for c in old[:half]) >= 21 else ""          # they may still catch up: say nothing
    return Trend(word, before, now) if word else None


def pace(clips: list[Clip]) -> str:
    """How often it posts."""
    ages = sorted(c.days for c in clips if c.days is not None)
    if len(ages) < 3 or ages[-1] < 7:
        return ""
    a_week = len(ages) / ages[-1] * 7
    return f"{round(a_week)} video/tuần" if a_week >= 1.5 else f"{max(1, round(a_week * 30 / 7))} video/tháng"


def usual_views(clips: list[Clip]) -> int:
    """What a video of this channel gets; 0 = too few videos to say."""
    old = [c.views for c in clips if c.days is None or c.days >= YOUNG]
    return round(statistics.median(old)) if len(old) >= LEAST_VIDEOS else 0


def rank(channels: list[tuple[str, list[Clip]]], times: float = TIMES) -> list[Clip]:
    """The videos far above the usual of their channel, best first."""
    best = []
    for name, clips in channels:
        if not (usual := usual_views(clips)):
            continue
        for clip in clips:
            clip.channel, clip.usual, clip.times = name, usual, clip.views / usual
        above = sorted((c for c in clips if c.times >= times and c.views >= LEAST_VIEWS and (len(channels) == 1 or (c.days or 0) < OLD)), key=lambda c: -c.times)
        best += above if len(channels) == 1 else above[:PER_CHANNEL]
    return sorted(best, key=lambda c: -c.times)[:SHOWN]


# --------------------------------------------------------------------------- the answer
def _views(number: int) -> str:
    for size, unit in ((1e9, " tỷ"), (1e6, " triệu"), (1e3, " nghìn")):
        if number >= size:
            value = number / size
            return (f"{value:.1f}".rstrip("0").rstrip(".").replace(".", ",") if value < 100 else f"{value:.0f}") + unit
    return str(number)


def _ago(days: float | None) -> str:
    if days is None:
        return ""
    for size, unit in ((365, "năm"), (30, "tháng"), (7, "tuần"), (1, "ngày")):
        if days >= size:
            return f"{int(days // size)} {unit} trước"
    return "hôm nay"


def _title(text: str) -> str:
    """Without the signs that would break the link or the bold text around it."""
    return " ".join(text.translate(str.maketrans({"[": "(", "]": ")", "*": "", "`": "'", "|": "–", "<": "‹", ">": "›"})).split())[:110]


def render(best: list[Clip], channels: list[Channel], about: str, shorts: bool, missed: int = 0, searched: bool = False) -> str:
    read = [(c.name, c.clips, usual_views(c.clips)) for c in channels]
    counted = [r for r in read if r[2]]
    kind = "Short" if shorts else "video"
    lines = [f"## 🚀 Video vượt trội: {about}", ""]
    if len(counted) == 1:
        name, clips, usual = counted[0]
        one, way = next(c for c in channels if c.name == name), trend(clips)
        facts = [f"{_views(one.subscribers)} người đăng ký" if one.subscribers else "", f"{one.videos} video" if one.videos else "", pace(clips),
                 f"{way.word} ({_views(way.before)} → {_views(way.now)} lượt xem mỗi video)" if way else ""]
        lines += [" · ".join(f for f in facts if f), ""] if any(facts) else []
        lines += [f"Kênh **{_title(name)}**: {kind} thường được khoảng **{_views(usual)}** lượt xem (trung vị của {len(clips)} {kind} mới nhất).", ""]
    elif counted:
        lines += [f"So {sum(len(r[1]) for r in counted)} {kind} mới nhất của {len(counted)} kênh, mỗi {kind} so với mức thường của chính kênh đó. Chỉ hiện {kind} trong 1 năm gần đây.", ""]
    if not best:
        lines.append(f"Không có {kind} nào gấp {TIMES:.0f} lần mức thường trở lên (và từ {_views(LEAST_VIEWS)} lượt xem).")
    for number, clip in enumerate(best, 1):
        facts = [f"{_views(clip.views)} lượt xem"] + ([f"kênh {_title(clip.channel)}, thường {_views(clip.usual)}"] if len(counted) > 1 else []) \
            + [x for x in (_ago(clip.days), clip.length) if x]
        lines.append(f"{number}. **Gấp {f'{clip.times:.1f}'.removesuffix('.0').replace('.', ',') if clip.times < 10 else round(clip.times)} lần** · [{_title(clip.title)}]({clip.url})\n   {' · '.join(facts)}")
    left = [f"{len(read) - len(counted)} kênh có dưới {LEAST_VIDEOS} {kind} nên không tính được mức thường"] if len(read) > len(counted) else []
    left += [f"{missed} kênh không mở được"] if missed else []
    if searched:
        lines += ["", "*Các kênh lấy từ kết quả tìm của YouTube nên có thể lẫn kênh ngoài chủ đề. Muốn chính xác hơn, gửi tôi @tên các kênh bạn chọn.*"]
    if left:
        lines += ["", f"*Bỏ qua: {'; '.join(left)}.*"]
    if best:
        lines += ["", "Bấm nút dưới đây hoặc nhắn «vì sao video số 1 nhiều người xem»: tôi xem video đó rồi phân tích vì sao nhiều người xem (1 request)."]
    return "\n".join(lines)


# --------------------------------------------------------------------------- the list of a chat
def _memory() -> Path:
    from .memory.store import data_dir
    return data_dir() / "viral_last.json"


def _load() -> dict:
    try:
        saved = json.loads(_memory().read_text(encoding="utf-8"))
        return saved if isinstance(saved, dict) else {}
    except (OSError, ValueError):
        return {}


def remember(ctx, best: list[Clip], channel: str = "") -> None:
    """The numbered videos of this chat, and the channel "ngách này" is about."""
    from .opener import chat_key
    if (key := chat_key(ctx)) and (best or channel):
        kept = sorted({**_load(), key: {"clips": [asdict(c) for c in best], "channel": channel, "at": time.time()}}.items(), key=lambda kv: -kv[1]["at"])[:KEPT]
        _memory().write_text(json.dumps(dict(kept), ensure_ascii=False), encoding="utf-8")


def recent(ctx, fresh: float = FRESH) -> list[Clip]:
    from .opener import chat_key
    item = _load().get(chat_key(ctx)) if ctx is not None else None
    return [Clip(**c) for c in item["clips"]] if item and time.time() - item.get("at", 0) < fresh else []


def about_last(ctx, fresh: float = FRESH) -> str:
    """The channel this chat looked at last ("/@name"), else ""."""
    from .opener import chat_key
    item = _load().get(chat_key(ctx)) if ctx is not None else None
    return str(item.get("channel") or "") if item and time.time() - item.get("at", 0) < fresh else ""


# --------------------------------------------------------------------------- the channel of the user
_ME = r"(?:tôi|toi|mình|tui|(?:của|cua) (?:em|minh))"                         # not "Minh": "kênh Minh Anh" is a name
MINE = re.compile(rf"\b(?:kênh|kenh|ngách|ngach|niche)(?: (?:youtube|hiện tại|hien tai|hiện nay|hien nay|của|cua|kênh|kenh))* {_ME}\b"
                  r"(?! (?:vừa|vua|mới|moi|đã|da|muốn|muon|thích|thich|hay xem|gửi|gui|đang xem|dang xem|tìm|tim)\b)", re.IGNORECASE)
_IS_MINE = rf"(?:kênh|kenh)(?: youtube)?(?: (?:của|cua))? {_ME}"
_DECLARES = re.compile(rf"\0[\s,:(\-–]*(?:(?:đây|day|đó|do|này|nay) )?(?:(?:là|la|chính là) )?(?:cái )?{_IS_MINE}\b(?! (?:vừa|vua|mới|moi|muốn|muon|thích|thich)\b)"
                       rf"|\b(?:(?:đây|day|đó) )?(?:(?:là|la) )?{_IS_MINE}(?: (?:là|la|nè|ne|đây|day|nha|này))*[\s,:(\-–]*\0", re.IGNORECASE)
_COMPARES = re.compile(r"\b(?:so (?:voi|sanh)|giong|khac|nhu)\b")
ASK_LINK = "Tôi chưa biết kênh của bạn. Bạn gửi link kênh kèm câu «đây là kênh của tôi», tôi sẽ nhớ luôn cho các lần sau."
_NOTE = "Kênh YouTube của tôi: "


def without_declaration(raw: str) -> tuple[bool, str]:
    """(the message says that this link is the user's own channel, what else it says)."""
    from .agents.research.link import URL_RE
    marked = _HANDLE.sub("\0", URL_RE.sub("\0", raw))
    left = " ".join(_DECLARES.sub(" ", marked).replace("\0", " ").split()).strip(" ,.:;!-–")
    if marked.count("\0") != 1 or not _DECLARES.search(marked) or _COMPARES.search(fold(marked.partition("\0")[0]).casefold()):
        return False, " ".join(marked.replace("\0", " ").split())
    return True, left


def my_channel(ctx) -> str:
    """The user's own channel ("/@name"), from what the hub was asked to remember; "" = not known, or a group chat."""
    from .agents.research.link import URL_RE
    from .memory.store import MemoryStore
    if ctx is None or ctx.in_group:
        return ""
    for line in reversed((ctx.store or MemoryStore()).read_user_memory().splitlines()):
        if MINE.search(line) and (address := next((address_in(u) for u in URL_RE.findall(line) if address_in(u)), "")):
            return address
    return ""


def keep_mine(ctx, name: str, address: str) -> tuple[str, list]:
    """Remember the user's channel for every later chat, in place of the one kept before: (what to say, its buttons)."""
    from .memory.about import _mark
    from .memory.store import MemoryStore
    if ctx is None or ctx.in_group or my_channel(ctx).casefold() == address.casefold():
        return "", []
    store = ctx.store or MemoryStore()
    note = f"{_NOTE}{_title(name)[:60]} {SITE}{address}"
    lines = [line for line in store.read_user_memory().splitlines() if line.strip() and not line.lstrip("-* ").startswith(_NOTE)]
    store.user_memory_path.write_text("".join(f"{line}\n" for line in [*lines, f"- {note}"]), encoding="utf-8")
    return f"💾 Đã nhớ **{_title(name)}** là kênh của bạn. Lần sau cứ nói «kênh tôi», không cần gửi link.", [[("↩ Đừng nhớ kênh này", f"/memory quên {_mark(note)}")]]


# --------------------------------------------------------------------------- the sentences
_HIT = r"(?:vuot troi|noi bat|viral|outlier|bung no|dot pha|nhieu (?:view|luot xem|nguoi xem) (?:nhat|bat thuong|hon (?:han|binh thuong|muc thuong)))"
_WHERE = r"(?:kenh|ngach|chu de|de tai|linh vuc|mang)"
_ASK = re.compile(rf"\b(?:video|clip|shorts?|kenh)\b.*\b{_HIT}\b|\b{_HIT}\b.*\b(?:video|clip|kenh)\b")
_NOT = re.compile(r"\b(?:cach|lam sao|the nao|la gi|mo|phat|(?<!noi )bat(?! thuong)|xem giup|viet|kich ban|lam video|tao video)\b")
_NOISE = re.compile(rf"\b(?:hay|ban|giup|cho|toi|minh|em|tim|kiem|xem|liet ke|phan tich|quet|soi|cac|nhung|may|video|clip|shorts?|nao|dang|bi|duoc|co|la|{_HIT}|"
                    r"trong|cua|tren|youtube|ve|o|thuoc|nhat|gan day|hien nay|bay gio|di|nhe|voi|a|vay|the|dau|"
                    r"kenh|ngach|chu de|de tai|linh vuc|mang)\b")
_NUMBER = re.compile(r"(?:(?:hay|ban|giup|cho|toi|minh) )*(?:vi sao|tai sao|sao|phan tich|xem|tom tat)(?: (?:cho|giup) (?:toi|minh))?(?: (?:video|clip|cai))? (?:so|thu) (\d)\b(?: (?:lai )?(?:nhieu|duoc|co|hot|viral|vuot|noi|thang|di|nhe|voi|giup)\b.*)?")
_LOOK = re.compile(r"(?:(?:hay|ban|giup|cho|toi|minh) )*(?:xem|kiem tra|check|cap nhat|thong ke)(?: (?:lai|giup|thu|cho toi))* kenh(?: youtube)?(?: cua)? (?:toi|minh|em|tui)(?: (?:di|xem|voi|nhe|nha|the nao|sao roi))*")
_HANDLE = re.compile(r"(?<![\w@./])@[\w.\-·]{2,60}")


def as_command(text: str, ctx) -> str | None:
    """"kênh @abc video nào vượt trội", "tìm video vượt trội ngách nấu ăn", "vì sao video số 2 nhiều người xem" → "/viral …"."""
    from .agents.research.link import URL_RE
    raw = with_scheme(" ".join((text or "").split()).strip(" .!?"))
    if not raw or len(raw) > 400:
        return None
    folded = fold(raw).casefold()
    if number := _NUMBER.fullmatch(folded):
        return f"/viral xem {number[1]}" if recent(ctx, 3600) else None
    links = [u for u in URL_RE.findall(raw) if address_in(u) or video_id(u)]
    rest = fold(_HANDLE.sub(" ", URL_RE.sub(" ", raw))).casefold()
    if not links and MINE.search(raw) and (own := my_channel(ctx)) and (_ASK.search(rest) and not _NOT.search(rest) or _LOOK.fullmatch(rest.strip(" .!?"))):
        return f"/viral {SITE}{own}"
    if not _ASK.search(rest) and not (links and re.search(rf"\b{_HIT}\b", rest)) or _NOT.search(rest):
        return None
    if not links and not _HANDLE.search(raw) and not re.search(rf"\b{_WHERE}\b", rest):
        return None                                                        # "tìm video viral": a search on YouTube
    return f"/viral {raw}" if links or _HANDLE.search(raw) or _topic(raw) else None


def _topic(raw: str) -> str:
    """The words of the message that name the topic or the channel, as they were written."""
    words, folded = raw.split(), [re.sub(r"[^\w]+", "", fold(w).casefold()) for w in raw.split()]
    line, spots = "", []
    for word in folded:
        spots.append(len(line))
        line += word + " "
    if found := re.search(rf"\b{_WHERE} (?=\S)", line):                    # "ngách nấu ăn": what follows, up to "video nào …"
        tail = line[found.end():]
        end = re.search(rf"\b(?:(?:co )?(?:video|clip|shorts?)(?: \w+)? (?:nao|dang|{_HIT})|{_HIT}|nao|gan day|hien nay|tren youtube)\b", tail)
        start, stop = found.end(), found.end() + (end.start() if end else len(tail))
        if kept := [w for w, at in zip(words, spots) if start <= at < stop]:
            return " ".join(kept).strip(" ,.:?!\"“”")
    kept = _NOISE.sub(lambda m: "\0" * len(m[0]), line)
    return " ".join(w for w, at in zip(words, spots) if kept[at:at + 1] not in {"\0", " ", ""}).strip(" ,.:?!\"“”")


USAGE = ("Dùng: `/viral <link kênh hoặc @tên>` (nhiều kênh thì cách nhau dấu cách), `/viral kênh <tên>`, hoặc `/viral <chủ đề>`, ví dụ `/viral nấu ăn cho bé`. "
         "Thêm chữ `shorts` để xem Shorts.")


def viral_command(arg: str, ctx, fetch=_fetch, llm_factory=None) -> str:
    from .agents.research.link import URL_RE
    from .quick import Reply
    arg = with_scheme(" ".join((arg or "").split()))
    if watch := re.fullmatch(r"xem ([\w-]{11})", arg):
        return _why(next((c for c in recent(ctx) if c.id == watch[1]), Clip(watch[1], "", 0)), ctx, llm_factory)
    if watch := re.fullmatch(r"xem(?: (?:video )?(?:số )?(\d+))?", arg):
        return _why(int(watch[1] or 1), ctx, llm_factory)
    if not arg:
        return Reply(USAGE, ok=False)
    shorts = bool(re.search(r"\bshorts?\b", URL_RE.sub(" ", arg), re.IGNORECASE)) or "/shorts" in arg and not video_id(arg)
    arg = " ".join(re.sub(r"(?<![/\w])shorts?\b", " ", arg, flags=re.IGNORECASE).split())
    try:
        report("Tìm kênh trên YouTube…")
        links = [u.rstrip(".,;)") for u in URL_RE.findall(arg)]
        places = [address_in(u) or (_owner(u, fetch) if video_id(u) else "") for u in links] + [f"/{h}" for h in _HANDLE.findall(URL_RE.sub(" ", arg))]
        places, about = list(dict.fromkeys(p for p in places if p))[:MOST_CHANNELS], ""
        if not places and not links and MINE.search(arg):
            raise ViralError(ASK_LINK)
        if links and not places:
            raise ViralError("Link này không phải kênh hay video YouTube.")
        if not places:
            about = _topic(arg) or arg
            one = re.search(r"\bkenh\b", fold(arg).casefold()) and not re.search(r"\b(?:ngach|chu de|de tai|linh vuc|mang|cac kenh|nhung kenh)\b", fold(arg).casefold())
            places = [_named_channel(about, fetch)] if one else _of_topic(about, fetch)
        if not places:
            raise ViralError(f"YouTube không có kết quả nào cho «{about}».")
        channels, missed = _read_all(places, shorts, fetch)
    except ViralError as exc:
        return Reply(f"🚀 {exc}", ok=False)
    except Exception as exc:
        swallowed()
        return Reply(f"🚀 Không mở được YouTube lúc này ({_reason(exc)}). Bạn thử lại sau ít phút.", ok=False)
    if not channels:
        return Reply("🚀 Không mở được kênh nào: link hoặc tên kênh sai, hoặc YouTube đang chặn.", ok=False)
    best, alone = rank([(c.name, c.clips) for c in channels]), len(channels) == 1
    remember(ctx, best, channels[0].address if alone else "")
    said, undo = keep_mine(ctx, channels[0].name, channels[0].address) if alone and without_declaration(arg)[0] else ("", [])
    shown = render(best, channels, _title(about if about and len(places) > 1 else ", ".join(c.name for c in channels[:3])), shorts, missed, len(places) > 1 and bool(about))
    rows = buttons(best[:4])
    if alone:
        shown += "\n\nHỏi «ngách này còn làm tốt không» để tôi so với các kênh cùng ngách (2 request)."
        rows.append([("🔎 Nghiên cứu ngách này", f"/niche {SITE}{channels[0].address}")])
    if said:
        shown, rows = f"{shown}\n\n{said}", rows + undo
    return Reply(shown, buttons=rows, ok=any(usual_views(c.clips) for c in channels))


def buttons(best: list[Clip]) -> list[list[tuple[str, str]]]:
    """One row a video, by its name. The command has its id: a button of an older list still means the video it names."""
    rows = []
    for clip in best:
        name = _title(re.split(r" [|｜] ", clip.title)[0])
        rows.append([(f"🎬 Phân tích: {name if len(name) <= 45 else name[:45].rsplit(' ', 1)[0] + '…'}", f"/viral xem {clip.id}")])
    return rows


def _reason(exc: Exception) -> str:
    return " ".join(str(exc).split())[:120] or type(exc).__name__


def _read_all(places: list[str], shorts: bool, fetch) -> tuple[list[Channel], int]:
    """Three pages at a time; a channel that does not open is counted, not fatal."""
    def one(place: str):
        try:
            return open_channel(place, shorts, fetch)
        except Exception:
            swallowed()
            return None
    report(f"Đọc {len(places)} kênh…")
    with ThreadPoolExecutor(3) as pool:
        got = list(pool.map(one, places))
    return [g for g in got if g], sum(g is None for g in got)


def build_question(clip: Clip) -> str:
    known = f"Video «{clip.title}» được {_views(clip.views)} lượt xem, gấp {clip.times:.1f} lần mức thường của kênh." if clip.title else "Video này nhiều người xem hơn hẳn mức thường của kênh."
    return (f"{known} Phân tích để học theo, mỗi ý một gạch đầu dòng, 1-2 câu: "
            "(1) nửa phút đầu nói và chiếu gì để giữ người xem; (2) tiêu đề hứa điều gì và video trả lời ở mốc nào; "
            "(3) video được chia thành những phần nào; (4) điều cụ thể nào trong cách kể hoặc hình ảnh khiến người ta xem tiếp; "
            "(5) «Có thể học theo:» 2 việc cụ thể. Ý (4) và (5) là nhận định, dựa trên điều có trong video.")


def _why(wanted: int | Clip, ctx, llm_factory=None) -> str:
    from .agents.research.link import summarize_link
    from .quick import Reply
    clips = recent(ctx)
    if isinstance(wanted, int) and not 1 <= wanted <= len(clips):
        return Reply(f"Chưa có danh sách video vượt trội nào. {USAGE}" if not clips else f"Danh sách chỉ có {len(clips)} video.", ok=False)
    clip = clips[wanted - 1] if isinstance(wanted, int) else wanted
    url = f"{SITE}/watch?v={clip.id}"
    reply = summarize_link(f"{url} {build_question(clip)}", **({"llm_factory": llm_factory} if llm_factory else {}))
    video.remember(ctx, url)                                                # "video đó" is this one now
    return reply
