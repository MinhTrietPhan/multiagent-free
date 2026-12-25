"""Readers for sites whose plain HTML says little or is refused: YouTube, GitHub, X/Twitter, Reddit, scientific papers
on PubMed Central / PubMed / Europe PMC (+ Stack Overflow in fetch.py).

Each reader returns ``(text, final_url, published)`` for a URL it knows, or ``None`` for any other URL, so
``fetch_page`` falls through to the normal HTML path. Only public data is read, the way a logged-out reader
sees it: the data YouTube embeds in its own watch page, GitHub's REST API, X's oEmbed endpoint, Reddit's
``.json`` view, Europe PMC's REST API (open-access full text of PMC papers; PMC's own site answers scripts with 403). A site that refuses (403, login wall, an anti-bot token) gets a clear ``FetchError``; nothing
here works around a restriction. No reader calls an LLM.
"""
from __future__ import annotations

import html as html_lib
import json
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from urllib.parse import parse_qs, quote, quote_plus, urlparse

from ....progress import report
from .fetch import BOT_USER_AGENT, USER_AGENT, FetchError, fetch_html

TIMEOUT = 15
MAX_DESCRIPTION = 6000
MAX_TRANSCRIPT = 20000
MAX_README = 15000
MAX_COMMENTS = 15
MAX_COMMENT_CHARS = 1500
MAX_PAPER = 60000
# A reader result that is worse than usual only because a service was slow: never cached (see CachedFetcher).
TEMPORARY = "⟲ tạm thời"


def is_temporary(text: str) -> bool:
    return TEMPORARY in (text or "")
# Europe PMC: a search answers in ~1 s but now and then hangs, so it gets short tries; a full text is built on
# demand and often takes 20-40 s before the first byte, so it gets one long wait.
RECORD_TIMEOUT = (5, 8)
RECORD_TRIES = 3
FULLTEXT_TIMEOUT = (8, 60)
OPENALEX = "https://api.openalex.org/works"

# ----------------------------------------------------------------------------- HTTP helpers
def _get(url: str, *, accept: str = "application/json", agent: str = BOT_USER_AGENT, params: dict | None = None,
         timeout=TIMEOUT):
    """GET a fixed public API host. 401/403/429 become FetchError (respected, never retried around)."""
    try:
        import requests
    except ImportError as exc:
        raise RuntimeError("Thiếu requests. Cài bằng: pip install -e '.[research]'") from exc
    try:
        response = requests.get(url, params=params, timeout=timeout, headers={"User-Agent": agent, "Accept": accept})
    except requests.RequestException as exc:
        raise FetchError(f"Network request failed: {exc}", category="network_error") from exc
    status = response.status_code
    if status in {401, 403}:
        raise FetchError(f"HTTP {status}: access denied", category="access_denied", status_code=status)
    if status == 429:
        raise FetchError("HTTP 429: rate limited", category="rate_limited", status_code=status)
    if status in {404, 410}:
        raise FetchError(f"HTTP {status}: page not found or removed", category="not_found", status_code=status)
    if status >= 400:
        raise FetchError(f"HTTP {status}", category="http_error", status_code=status)
    return response


def _json(url: str, **kwargs):
    return _get(url, **kwargs).json()


def _clip(text: str, limit: int) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[:limit].rstrip() + " …"


def _iso(value) -> str | None:
    if not value:
        return None
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, tz=timezone.utc).isoformat()
    return str(value)


def _duration(seconds) -> str:
    try:
        total = int(seconds)
    except (TypeError, ValueError):
        return ""
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def _number(value) -> str:
    try:
        return f"{int(value):,}".replace(",", ".")
    except (TypeError, ValueError):
        return ""


# ----------------------------------------------------------------------------- YouTube
_YT_HOSTS = ("youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com")
_YT_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")


def youtube_id(url: str) -> str | None:
    parsed = urlparse(url or "")
    host = (parsed.hostname or "").lower()
    if host in {"youtu.be", "www.youtu.be"}:
        candidate = parsed.path.strip("/").split("/")[0]
    elif host in _YT_HOSTS:
        parts = [p for p in parsed.path.split("/") if p]
        if parts[:1] == ["watch"]:
            candidate = (parse_qs(parsed.query).get("v") or [""])[0]
        elif len(parts) >= 2 and parts[0] in {"shorts", "live", "embed", "v"}:
            candidate = parts[1]
        else:
            return None
    else:
        return None
    return candidate if _YT_ID.match(candidate or "") else None


def _embedded_json(page: str, name: str) -> dict | None:
    """The object assigned to ``name`` in a <script> (ytInitialPlayerResponse), parsed without a regex guess
    at where it ends."""
    for match in re.finditer(re.escape(name) + r"\s*=\s*\{", page):
        try:
            value, _end = json.JSONDecoder().raw_decode(page, match.end() - 1)
        except ValueError:
            continue
        if isinstance(value, dict):
            return value
    return None


def _caption_text(body: str) -> str:
    """Caption track (json3 or timedtext XML) -> plain text."""
    body = (body or "").strip()
    if not body:
        return ""
    if body.startswith("{"):
        try:
            events = json.loads(body).get("events") or []
        except ValueError:
            return ""
        pieces = ["".join(seg.get("utf8", "") for seg in event.get("segs") or []) for event in events]
    else:
        pieces = [html_lib.unescape(re.sub(r"<[^>]+>", "", m)) for m in re.findall(r"<(?:text|p)\b[^>]*>(.*?)</(?:text|p)>",
                                                                                 body, flags=re.DOTALL)]
    text = " ".join(" ".join(piece.split()) for piece in pieces if piece.strip())
    return text.strip()


def _pick_track(tracks: list[dict]) -> dict | None:
    """Prefer captions written by people over auto-generated ones; Vietnamese, then English, then any."""
    def rank(track):
        lang = (track.get("languageCode") or "").lower()
        return (track.get("kind") == "asr", 0 if lang.startswith("vi") else 1 if lang.startswith("en") else 2)
    return min(tracks, key=rank) if tracks else None


def _transcript(player: dict, get) -> tuple[str, str]:
    """(text, note). YouTube may refuse plain downloads of captions (it asks for an anti-bot token): then the
    note says so and the reader goes on with the description."""
    tracks = (((player.get("captions") or {}).get("playerCaptionsTracklistRenderer") or {}).get("captionTracks")
              or [])
    track = _pick_track(tracks)
    if not track or not track.get("baseUrl"):
        return "", "video không có phụ đề"
    url = track["baseUrl"]
    if urlparse(url).hostname not in _YT_HOSTS:
        return "", "video không có phụ đề"
    try:
        body = get(url + ("&" if "?" in url else "?") + "fmt=json3", accept="*/*", agent=USER_AGENT).text
    except (FetchError, RuntimeError):
        body = ""
    text = _caption_text(body)
    if not text:
        return "", "video có phụ đề nhưng YouTube không cho tải bằng HTTP thường"
    auto = " (tự động)" if track.get("kind") == "asr" else ""
    return text, f"phụ đề {track.get('languageCode', '')}{auto}"


def read_youtube(url: str, *, page_fetcher=fetch_html, get=_get) -> tuple[str, str, str | None] | None:
    video = youtube_id(url)
    if not video:
        return None
    watch = f"https://www.youtube.com/watch?v={video}"
    try:
        page, _final = page_fetcher(watch)
    except FetchError:
        page = ""
    player = _embedded_json(page, "ytInitialPlayerResponse") or {}
    details = player.get("videoDetails") or {}
    micro = (player.get("microformat") or {}).get("playerMicroformatRenderer") or {}
    status = (player.get("playabilityStatus") or {}).get("status")
    if not details:
        # The watch page gave nothing usable: oEmbed still knows the title and the channel.
        try:
            meta = _json("https://www.youtube.com/oembed", params={"url": watch, "format": "json"})
        except FetchError as exc:
            if exc.category in {"not_found", "access_denied"} or exc.status_code == 400:      # 400: no such id
                raise FetchError("YouTube: video không tồn tại, riêng tư hoặc bị giới hạn", category="not_found",
                                 status_code=exc.status_code) from exc
            raise
        lines = [f"Video YouTube: {meta.get('title', '')}", f"Kênh: {meta.get('author_name', '')}",
                 "", "(YouTube không trả mô tả hay phụ đề cho video này: chỉ biết tiêu đề và kênh.)"]
        return "\n".join(lines), watch, None

    lines = [f"Video YouTube: {details.get('title', '')}", f"Kênh: {details.get('author', '')}"]
    facts = [("Độ dài", _duration(details.get("lengthSeconds"))),
             ("Ngày đăng", (micro.get("publishDate") or "")[:10]),
             ("Lượt xem", _number(details.get("viewCount"))),
             ("Thể loại", micro.get("category") or "")]
    lines += [f"{label}: {value}" for label, value in facts if value]
    if details.get("isLiveContent"):
        lines.append("Loại: phát trực tiếp")
    if status and status != "OK":
        lines.append(f"Trạng thái: {status} (có thể giới hạn độ tuổi hoặc vùng)")
    description = (details.get("shortDescription") or "").strip()
    if description:
        lines += ["", "Mô tả:", _clip(description, MAX_DESCRIPTION)]
    transcript, note = _transcript(player, get)
    if transcript:
        lines += ["", f"Lời trong video ({note}):", _clip(transcript, MAX_TRANSCRIPT)]
    else:
        lines += ["", f"(Không có lời thoại: {note}. Nội dung dựa trên tiêu đề và mô tả.)"]
    return "\n".join(lines), watch, micro.get("publishDate")


# ----------------------------------------------------------------------------- GitHub
_GH_RESERVED = {"settings", "orgs", "marketplace", "explore", "topics", "login", "features", "sponsors", "notifications",
                "search", "trending", "collections", "about", "pricing", "enterprise", "apps"}


def github_target(url: str) -> tuple[str, ...] | None:
    """("repo", owner, name) · ("issue", owner, name, number) · ("file", owner, name, ref, path) · None."""
    parsed = urlparse(url or "")
    host = (parsed.hostname or "").lower()
    if host not in {"github.com", "www.github.com"}:
        return None
    parts = [p for p in parsed.path.split("/") if p]
    if len(parts) < 2 or parts[0].lower() in _GH_RESERVED:
        return None
    owner, name = parts[0], parts[1].removesuffix(".git")
    if len(parts) == 2:
        return ("repo", owner, name)
    if parts[2] in {"issues", "pull"} and len(parts) >= 4 and parts[3].isdigit():
        return ("issue", owner, name, parts[3])
    if parts[2] == "blob" and len(parts) >= 5:
        return ("file", owner, name, parts[3], "/".join(parts[4:]))
    if parts[2] == "tree" and len(parts) <= 4:
        return ("repo", owner, name)
    return None


def _gh(path: str, **kwargs):
    return _json("https://api.github.com" + path, accept=kwargs.pop("accept", "application/vnd.github+json"), **kwargs)


def read_github(url: str, *, api=_gh, readme=None, file=None) -> tuple[str, str, str | None] | None:
    target = github_target(url)
    if not target:
        return None
    kind, owner, name = target[0], target[1], target[2]
    if kind == "repo":
        try:
            repo = api(f"/repos/{owner}/{name}")
        except FetchError as exc:
            if exc.category == "not_found":
                raise
            text = (file or _raw_file)(owner, name, "HEAD", "README.md")          # the hourly limit of the API: the README is not behind it
            return f"Repo GitHub: {owner}/{name}\n\nREADME:\n{_clip(text, MAX_README)}", f"https://github.com/{owner}/{name}", None
        lines = [f"Repo GitHub: {repo.get('full_name', f'{owner}/{name}')}"]
        facts = [("Mô tả", repo.get("description") or ""), ("Ngôn ngữ", repo.get("language") or ""),
                 ("Sao", _number(repo.get("stargazers_count"))), ("Fork", _number(repo.get("forks_count"))),
                 ("Issue mở", _number(repo.get("open_issues_count"))),
                 ("Giấy phép", ((repo.get("license") or {}).get("spdx_id") or "")),
                 ("Cập nhật", (repo.get("pushed_at") or "")[:10]), ("Trang", repo.get("homepage") or "")]
        lines += [f"{label}: {value}" for label, value in facts if value]
        if repo.get("archived"):
            lines.append("Trạng thái: đã lưu trữ (archived), không còn phát triển")
        try:
            text = (readme or _raw_readme)(owner, name)
        except FetchError:
            text = ""
        if text:
            lines += ["", "README:", _clip(text, MAX_README)]
        return "\n".join(lines), repo.get("html_url") or url, repo.get("pushed_at")
    if kind == "issue":
        number = target[3]
        issue = api(f"/repos/{owner}/{name}/issues/{number}")
        what = "Pull request" if "pull_request" in issue else "Issue"
        lines = [f"{what} GitHub {owner}/{name}#{number}: {issue.get('title', '')}",
                 f"Trạng thái: {issue.get('state', '')} · tác giả {(issue.get('user') or {}).get('login', '')}"
                 f" · {issue.get('comments', 0)} bình luận"]
        labels = ", ".join(label.get("name", "") for label in issue.get("labels") or [] if isinstance(label, dict))
        if labels:
            lines.append(f"Nhãn: {labels}")
        lines += ["", _clip(issue.get("body") or "(không có nội dung)", MAX_README)]
        if issue.get("comments"):
            comments = api(f"/repos/{owner}/{name}/issues/{number}/comments", params={"per_page": MAX_COMMENTS})
            for comment in comments if isinstance(comments, list) else []:
                who = (comment.get("user") or {}).get("login", "")
                lines += ["", f"— {who}:", _clip(comment.get("body") or "", MAX_COMMENT_CHARS)]
        return "\n".join(lines), issue.get("html_url") or url, issue.get("updated_at")
    ref, path = target[3], target[4]
    text = (file or _raw_file)(owner, name, ref, path)
    return f"File {path} trong {owner}/{name} ({ref}):\n\n{_clip(text, MAX_README)}", url, None


_REPO_WORDS = re.compile(r"\b(?:top|best|popular|most|leading|comparison|compare|vs|versus|review|reviews|list|of|for|the|and|with|in|github|open|source|repo|repos|repository|tools?|202\d|site)\b|[^\w\s+#.-]")


def github_search_url(words: str) -> str:
    """The page of GitHub's own search for these words, most stars first ("" = nothing left to look for)."""
    left = _REPO_WORDS.sub(" ", words.casefold()).split()
    kept = " ".join(dict.fromkeys(w[:-1] if len(w) > 4 and w.endswith("s") and not w.endswith("ss") else w for w in left))
    return f"https://github.com/search?q={quote_plus(kept)}&type=repositories&s=stars&o=desc" if kept else ""


def read_github_search(url: str, *, api=_gh) -> tuple[str, str, str | None] | None:
    """Repositories found by GitHub itself, with their stars: what "phổ biến nhất" can be measured by."""
    parsed = urlparse(url or "")
    words = parse_qs(parsed.query).get("q", [""])[0]
    if (parsed.hostname or "").lower() not in {"github.com", "www.github.com"} or parsed.path.rstrip("/") != "/search" or not words:
        return None
    rows = [r for r in api("/search/repositories", params={"q": words, "sort": "stars", "per_page": 15}).get("items") or [] if not r.get("archived")]
    if not rows:
        raise FetchError("GitHub không có repo nào khớp", category="not_found")
    lines = [f"Các repo GitHub khớp «{words}», nhiều sao nhất trước (số liệu lấy lúc này từ GitHub):"]
    lines += [f"{n}. {r.get('full_name')}: {_number(r.get('stargazers_count'))} sao, {r.get('language') or 'không rõ ngôn ngữ'}, cập nhật {(r.get('pushed_at') or '')[:10]}. {_clip(r.get('description') or '', 220)}" for n, r in enumerate(rows, 1)]
    return "\n".join(lines), url, None


def _raw_readme(owner: str, name: str) -> str:
    return _get(f"https://api.github.com/repos/{owner}/{name}/readme", accept="application/vnd.github.raw").text


def _raw_file(owner: str, name: str, ref: str, path: str) -> str:
    response = _get(f"https://raw.githubusercontent.com/{owner}/{name}/{quote(ref)}/{quote(path)}", accept="text/plain")
    if "text" not in response.headers.get("Content-Type", "text/plain"):
        raise FetchError("File GitHub này không phải văn bản", category="unsupported_content")
    return response.text


# ----------------------------------------------------------------------------- X / Twitter
_X_STATUS = re.compile(r"^/([A-Za-z0-9_]{1,15})/status(?:es)?/(\d+)", re.IGNORECASE)


def x_status(url: str) -> tuple[str, str] | None:
    parsed = urlparse(url or "")
    host = (parsed.hostname or "").lower().removeprefix("www.").removeprefix("mobile.")
    if host not in {"x.com", "twitter.com"}:
        return None
    match = _X_STATUS.match(parsed.path or "")
    return (match.group(1), match.group(2)) if match else None


def read_x(url: str, *, get_json=_json) -> tuple[str, str, str | None] | None:
    status = x_status(url)
    if not status:
        return None
    user, tweet = status
    canonical = f"https://x.com/{user}/status/{tweet}"
    data = get_json("https://publish.twitter.com/oembed", params={"url": canonical, "omit_script": "1", "dnt": "true"})
    block = data.get("html") or ""
    quote_html = (re.search(r"<p\b[^>]*>(.*?)</p>", block, flags=re.DOTALL) or [None, ""])[1]
    text = re.sub(r"<br\s*/?>", "\n", quote_html, flags=re.IGNORECASE)
    text = html_lib.unescape(re.sub(r"<[^>]+>", "", text)).strip()
    date = (re.findall(r">([^<>]+)</a>\s*</blockquote>", block) or [""])[-1].strip()
    lines = [f"Bài đăng X (Twitter) của {data.get('author_name', user)} (@{user})"]
    if date:
        lines.append(f"Ngày: {date}")
    lines += ["", text or "(không đọc được nội dung bài đăng)",
              "", "(Chỉ có nội dung bài đăng; trả lời và bình luận cần đăng nhập X.)"]
    return "\n".join(lines), canonical, None


# ----------------------------------------------------------------------------- Reddit
def reddit_post(url: str) -> str | None:
    parsed = urlparse(url or "")
    host = (parsed.hostname or "").lower()
    if not (host == "reddit.com" or host.endswith(".reddit.com")):
        return None
    if not re.match(r"^/r/[^/]+/comments/[a-z0-9]+", parsed.path or "", flags=re.IGNORECASE):
        return None
    return "https://www.reddit.com" + parsed.path.rstrip("/")


def _reddit_comments(children: list, depth: int, out: list[str]) -> None:
    for child in children:
        if len(out) >= MAX_COMMENTS:
            return
        data = child.get("data") or {}
        if child.get("kind") != "t1" or not data.get("body"):
            continue
        out.append(f"{'  ' * depth}— {data.get('author', '')} ({data.get('score', 0)} điểm): "
                   f"{_clip(data['body'], MAX_COMMENT_CHARS)}")
        replies = data.get("replies")
        if depth < 1 and isinstance(replies, dict):
            _reddit_comments(((replies.get("data") or {}).get("children") or [])[:2], depth + 1, out)


def read_reddit(url: str, *, get_json=_json) -> tuple[str, str, str | None] | None:
    post_url = reddit_post(url)
    if not post_url:
        return None
    try:
        listing = get_json(post_url + "/.json", params={"limit": MAX_COMMENTS, "raw_json": 1, "sort": "top"})
    except FetchError as exc:
        if exc.category == "access_denied":
            raise FetchError("Reddit chặn truy cập không đăng nhập từ mạng này", category="login_required",
                             status_code=exc.status_code) from exc
        raise
    if not isinstance(listing, list) or not listing:
        raise FetchError("Reddit trả dữ liệu lạ", category="thin_content")
    post = (((listing[0].get("data") or {}).get("children") or [{}])[0]).get("data") or {}
    lines = [f"Bài Reddit r/{post.get('subreddit', '')}: {post.get('title', '')}",
             f"Tác giả {post.get('author', '')} · {post.get('score', 0)} điểm · {post.get('num_comments', 0)} bình luận"]
    if post.get("selftext"):
        lines += ["", _clip(post["selftext"], MAX_README)]
    elif post.get("url") and post.get("url") != post_url:
        lines += ["", f"Link trong bài: {post['url']}"]
    comments: list[str] = []
    if len(listing) > 1:
        _reddit_comments(((listing[1].get("data") or {}).get("children") or []), 0, comments)
    if comments:
        lines += ["", "Bình luận nổi bật:", *comments]
    return "\n".join(lines), post_url, _iso(post.get("created_utc"))



# ----------------------------------------------------------------------------- scientific papers (PMC, PubMed)
EPMC = "https://www.ebi.ac.uk/europepmc/webservices/rest"
_PMC = re.compile(r"\b(PMC\d{4,10})\b", re.IGNORECASE)


def paper_id(url: str) -> tuple[str, str] | None:
    """("pmc", "PMC123") or ("pmid", "456") for PubMed Central, PubMed and Europe PMC article links."""
    parsed = urlparse(url or "")
    host = (parsed.hostname or "").lower().removeprefix("www.")
    path = parsed.path or ""
    if host in {"pmc.ncbi.nlm.nih.gov", "ncbi.nlm.nih.gov", "europepmc.org"}:
        if host == "ncbi.nlm.nih.gov" and not path.startswith("/pmc/"):
            return None
        match = _PMC.search(path)
        if match:
            return "pmc", match.group(1).upper()
        if host == "europepmc.org":
            med = re.match(r"^/(?:article|abstract)/MED/(\d+)", path, flags=re.IGNORECASE)
            return ("pmid", med.group(1)) if med else None
        return None
    if host == "pubmed.ncbi.nlm.nih.gov":
        number = re.match(r"^/(\d{1,9})/?$", path)
        return ("pmid", number.group(1)) if number else None
    return None


_SKIP_SECTIONS = re.compile(r"supplement|supporting information|data availability|author contributions|funding|"
                            r"competing interests|conflicts? of interest|acknowledg", re.IGNORECASE)
_MATH = ("math", "tex-math")


def _local(tag) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _jats_text(node) -> str:
    """Readable text of a JATS element: formulas and figures become short markers, tables keep their caption."""
    name = _local(node.tag)
    if name in {"inline-formula", "disp-formula"} or name in _MATH:
        return " [công thức] "
    if name in {"fig", "table-wrap"}:
        caption = node.find("caption")
        label = node.findtext("label") or ("Hình" if name == "fig" else "Bảng")
        return f"\n[{label}: {' '.join(_jats_text(caption).split()) if caption is not None else ''}]\n"
    if name in {"supplementary-material", "media", "graphic", "inline-graphic", "object-id"}:
        return ""
    parts = [node.text or ""]
    for child in node:
        parts.append(_jats_text(child))
        parts.append(child.tail or "")
    return "".join(parts)


def _paragraphs(node) -> str:
    return " ".join(_jats_text(node).split())


def _sections(parent, depth: int, out: list[str]) -> None:
    for sec in parent.findall("sec"):
        title = " ".join((sec.findtext("title") or "").split())
        if _SKIP_SECTIONS.search(title):
            continue
        if title:
            out.append(f"\n{'#' * (depth + 1)} {title}")
        for child in sec:
            name = _local(child.tag)
            if name == "p":
                text = _paragraphs(child)
                if text:
                    out.append(text)
            elif name in {"fig", "table-wrap"}:
                out.append(_jats_text(child).strip())
            elif name == "list":
                out += ["- " + _paragraphs(item) for item in child.findall("list-item")]
        _sections(sec, depth + 1, out)


def jats_to_text(xml_bytes: bytes) -> dict:
    """Title, authors, journal, year, abstract and body sections of a JATS article (references dropped)."""
    root = ET.fromstring(xml_bytes)
    meta = root.find("front/article-meta")
    journal = root.findtext("front/journal-meta/journal-title-group/journal-title") or ""
    title = " ".join(_jats_text(meta.find("title-group/article-title")).split()) if meta is not None else ""
    authors = []
    for contrib in (meta.iter("contrib") if meta is not None else []):
        if contrib.get("contrib-type", "author") != "author":
            continue
        given, surname = contrib.findtext("name/given-names") or "", contrib.findtext("name/surname") or ""
        if surname:
            authors.append(f"{given} {surname}".strip())
    year = ""
    for date in (meta.findall("pub-date") if meta is not None else []):
        year = date.findtext("year") or year
        if year:
            break
    abstract = ""
    if meta is not None and meta.find("abstract") is not None:
        abstract_node = meta.find("abstract")
        pieces = []
        for sec in abstract_node.findall("sec"):
            label = " ".join((sec.findtext("title") or "").split())
            body = " ".join(_paragraphs(p) for p in sec.findall("p"))
            pieces.append(f"{label}: {body}" if label else body)
        pieces += [_paragraphs(p) for p in abstract_node.findall("p")]
        abstract = "\n".join(piece for piece in pieces if piece)
    body: list[str] = []
    if root.find("body") is not None:
        _sections(root.find("body"), 1, body)
        loose = [_paragraphs(p) for p in root.find("body").findall("p")]
        body = [text for text in loose if text] + body
    return {"title": title, "authors": authors, "journal": journal, "year": year, "abstract": abstract,
            "body": "\n".join(body).strip()}


def _retry(call, tries: int):
    """Try a call again after a network error (a hang), up to ``tries`` times; other errors stop at once."""
    for attempt in range(tries):
        try:
            return call()
        except FetchError as exc:
            if exc.category != "network_error" or attempt + 1 >= tries:
                raise
    return None


def _epmc_record(kind: str, ident: str, get_json) -> dict:
    query = f"PMCID:{ident}" if kind == "pmc" else f"EXT_ID:{ident} AND SRC:MED"
    data = _retry(lambda: get_json(f"{EPMC}/search", params={"query": query, "format": "json", "resultType": "core"}),
                  RECORD_TRIES)
    results = ((data or {}).get("resultList") or {}).get("result") or []
    return results[0] if results else {}


def _epmc_fulltext(pmcid: str) -> bytes:
    return _get(f"{EPMC}/{pmcid}/fullTextXML", accept="application/xml", timeout=FULLTEXT_TIMEOUT).content


def _epmc_json(url: str, **kwargs):
    return _json(url, timeout=RECORD_TIMEOUT, **kwargs)


def _inverted_abstract(index: dict | None) -> str:
    """OpenAlex stores an abstract as {word: [positions]}: put the words back in order."""
    if not isinstance(index, dict):
        return ""
    placed = sorted((pos, word) for word, positions in index.items() for pos in positions or [])
    return " ".join(word for _pos, word in placed)


def _openalex_record(kind: str, ident: str) -> dict:
    """Title, authors, journal, year and abstract from OpenAlex, in Europe PMC's field names (the fallback when
    Europe PMC does not answer)."""
    work = _json(f"{OPENALEX}/{'pmcid' if kind == 'pmc' else 'pmid'}:{ident}", timeout=(5, 15))
    ids = work.get("ids") or {}
    tail = lambda value: str(value or "").rstrip("/").rsplit("/", 1)[-1]   # noqa: E731
    pmcid = tail(ids.get("pmcid"))
    return {"title": work.get("title") or work.get("display_name") or "",
            "authorString": ", ".join(((a.get("author") or {}).get("display_name") or "")
                                      for a in work.get("authorships") or []),
            "journalTitle": (((work.get("primary_location") or {}).get("source")) or {}).get("display_name", ""),
            "pubYear": str(work.get("publication_year") or ""),
            "abstractText": _inverted_abstract(work.get("abstract_inverted_index")),
            "pmid": tail(ids.get("pmid")), "pmcid": ("PMC" + pmcid) if pmcid and not pmcid.startswith("PMC") else pmcid,
            "doi": str(ids.get("doi") or "").removeprefix("https://doi.org/"),
            "isOpenAccess": "Y" if (work.get("open_access") or {}).get("is_oa") else "N",
            "firstPublicationDate": work.get("publication_date")}


def read_paper(url: str, *, get_json=None, fulltext=None, openalex=None) -> tuple[str, str, str | None] | None:
    """A PMC / PubMed / Europe PMC article through Europe PMC: open-access full text when there is one,
    else title, authors and abstract. PMC's own site refuses scripts (403); this API is meant for them."""
    target = paper_id(url)
    if not target:
        return None
    kind, ident = target
    get_json = get_json or _epmc_json
    fetch_text = fulltext or _epmc_fulltext

    def record_or_error():
        try:
            return _epmc_record(kind, ident, get_json), None
        except FetchError as exc:
            try:
                return (openalex or _openalex_record)(kind, ident), None
            except FetchError:
                return {}, exc

    def article_or_note(pmcid: str):
        try:
            return jats_to_text(fetch_text(pmcid)), ""
        except ET.ParseError:
            return {}, "Europe PMC trả toàn văn lỗi định dạng"
        except FetchError as exc:
            return {}, ("không có toàn văn mở" if exc.category == "not_found"
                        else f"Europe PMC không trả toàn văn trong 60 giây; thử lại sau ({TEMPORARY})")

    report("Đọc bài báo qua Europe PMC (toàn văn thường mất 20–40 giây)…")
    article, note = {}, ""
    if kind == "pmc":
        # Both requests are slow: ask for the record and the full text at the same time.
        from ....cancel import Pool
        with Pool(max_workers=2) as pool:
            record_job, article_job = pool.submit(record_or_error), pool.submit(article_or_note, ident)
            (record, record_error), (article, note) = record_job.result(), article_job.result()
        pmcid = ident
    else:
        record, record_error = record_or_error()
        pmcid = record.get("pmcid") or ""
        if pmcid and record.get("isOpenAccess") == "Y":
            article, note = article_or_note(pmcid)
        elif record:
            note = "bài không có toàn văn mở (open access)"
    if not record and not article:
        raise record_error or FetchError("Europe PMC không có bài này", category="not_found")
    title = article.get("title") or " ".join(re.sub(r"<[^>]+>", "", record.get("title") or "").split())
    authors = ", ".join(article.get("authors") or []) or record.get("authorString", "")
    journal = (article.get("journal") or record.get("journalTitle")
               or ((record.get("journalInfo") or {}).get("journal") or {}).get("title", ""))
    year = article.get("year") or record.get("pubYear", "")
    abstract = article.get("abstract") or html_lib.unescape(re.sub(r"<[^>]+>", " ", record.get("abstractText") or ""))
    ids = " · ".join(part for part in (f"PMCID {pmcid}" if pmcid else "", f"PMID {record['pmid']}" if record.get("pmid") else "",
                                        f"DOI {record['doi']}" if record.get("doi") else "") if part)
    lines = [f"Bài báo khoa học: {title}"]
    lines += [f"{label}: {value}" for label, value in (("Tác giả", authors), ("Tạp chí", journal), ("Năm", year),
                                                       ("Mã", ids)) if value]
    if abstract.strip():
        lines += ["", "Tóm tắt (abstract):", " ".join(abstract.split()) if "\n" not in abstract else abstract.strip()]
    if article.get("body"):
        lines += ["", "Toàn văn:", article["body"]]
    else:
        lines += ["", f"(Chỉ có tóm tắt: {note or 'không lấy được toàn văn'}.)"]
    final = f"https://pmc.ncbi.nlm.nih.gov/articles/{pmcid}/" if pmcid else f"https://pubmed.ncbi.nlm.nih.gov/{ident}/"
    return _clip("\n".join(lines), MAX_PAPER), final, record.get("firstPublicationDate")


# ----------------------------------------------------------------------------- dispatch
READERS = (read_youtube, read_github_search, read_github, read_x, read_reddit, read_paper)


def is_known_site(url: str) -> bool:
    """True for URLs a reader handles: their text may be short (a tweet) and still be the whole content."""
    return bool(youtube_id(url) or github_target(url) or x_status(url) or reddit_post(url) or paper_id(url))


def read_site(url: str) -> tuple[str, str, str | None] | None:
    """The first reader that knows this URL, or None (then the normal HTML fetch runs)."""
    for reader in READERS:
        result = reader(url)
        if result is not None:
            return result
    return None
