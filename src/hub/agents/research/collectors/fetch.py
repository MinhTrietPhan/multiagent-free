from __future__ import annotations

import ipaddress
import json
import os
import re
import socket
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin, urlparse
from urllib.request import getproxies

from ....faults import swallowed

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)
MAX_BYTES = 2_000_000
MAX_PDF_BYTES = 15_000_000
MAX_PDF_PAGES = 60
MAX_LINKS = 150
RETRYABLE_STATUS_CODES = {408, 425, 429, 500, 502, 503, 504}
# Phrases only an anti-bot wall shows. A bare "captcha" is not one of them: many normal pages (YouTube, shops,
# news sites with comment forms) load reCAPTCHA scripts, so it counts only in the title or the visible text.
CHALLENGE_MARKERS = (
    "verify you are human",
    "checking your browser",
    "enable javascript and cookies to continue",
    "cloudflare ray id",
    "attention required! | cloudflare",
    "just a moment...",
    "are you a robot",
    "unusual traffic from your computer",
)
_TITLE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)


# Wikimedia serves an anti-bot page to clients that claim to be a browser; it welcomes honest bots.
BOT_USER_AGENT = "AgentHubResearch/1.0 (personal research assistant; python-requests)"
HONEST_UA_HOSTS = ("wikipedia.org", "wikimedia.org", "wikidata.org", "wiktionary.org")


def user_agent_for(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    return BOT_USER_AGENT if any(host == h or host.endswith("." + h) for h in HONEST_UA_HOSTS) else USER_AGENT


class FetchError(RuntimeError):
    """A fetch failure with a stable category and optional HTTP status."""

    def __init__(self, message: str, *, category: str, status_code: int | None = None):
        super().__init__(message)
        self.category = category
        self.status_code = status_code


PASTE_TIP = "Bạn có thể mở trang trong trình duyệt, copy phần nội dung cần hỏi rồi dán vào đây."
_FAILURE_TEXT = {
    "access_challenge": "Trang {domain} bắt xác minh chống bot (CAPTCHA), nên hub không đọc được; hub không vượt "
                        "CAPTCHA. " + PASTE_TIP,
    "access_denied": "Trang {domain} từ chối truy cập (HTTP {status}): có thể cần đăng nhập hoặc trang chặn bot. "
                     + PASTE_TIP,
    "login_required": "{detail}: nội dung cần đăng nhập. " + PASTE_TIP,
    "rate_limited": "Trang {domain} đang giới hạn số lần truy cập (HTTP 429). Thử lại sau vài phút.",
    "not_found": "Không tìm thấy trang trên {domain} (link sai, đã bị xoá hoặc riêng tư).",
    "network_error": "Không kết nối được tới {domain}: kiểm tra mạng hoặc link.",
    "temporary_http_error": "Trang {domain} đang lỗi tạm thời (HTTP {status}). Thử lại sau.",
    "http_error": "Trang {domain} trả lỗi HTTP {status}.",
    "unsupported_content": "Link này không phải trang web hay PDF (vd ảnh, video, file nén) nên không đọc được.",
    "size_limit": "Trang {domain} quá lớn để tải (giới hạn 2 MB, PDF 15 MB).",
    "redirect_error": "Link {domain} chuyển hướng quá nhiều lần hoặc chuyển tới nơi không đọc được.",
    "thin_content": "Trang {domain} gần như không có chữ đọc được (có thể chỉ hiển thị bằng JavaScript). " + PASTE_TIP,
}


def describe_failure(exc: Exception, url: str = "") -> str:
    """One Vietnamese sentence a user can act on, for any error of fetch_page."""
    host = (urlparse(url).hostname or "").lower().removeprefix("www.") or "này"
    category = getattr(exc, "category", "")
    template = _FAILURE_TEXT.get(category)
    if template is None:
        if isinstance(exc, RuntimeError) and "requests" in str(exc):
            return str(exc)
        return f"Không tải được trang {host}: {type(exc).__name__}: {str(exc)[:160]}"
    return template.format(domain=host, status=getattr(exc, "status_code", None) or "?", detail=str(exc)[:160])


def validate_public_url(url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("Only public HTTP(S) URLs are allowed")
    if parsed.username or parsed.password:
        raise ValueError("URLs containing credentials are not allowed")
    host = parsed.hostname.rstrip(".").lower()
    if host in {"localhost", "localhost.localdomain"}:
        raise ValueError("Localhost URLs are blocked")
    try:
        addresses = {
            item[4][0]
            for item in socket.getaddrinfo(
                host, parsed.port or (443 if parsed.scheme == "https" else 80)
            )
        }
    except OSError as exc:
        # With an explicit proxy, DNS may be resolved by the proxy itself.
        if getproxies():
            return url
        raise ValueError(f"không tìm thấy trang {host}: link sai, hoặc trang không còn, hoặc máy đang mất mạng") from exc
    if not addresses:
        raise ValueError("Host did not resolve")
    for address in addresses:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
        if not ip.is_global:
            raise ValueError("Private, local or reserved network addresses are blocked")
    return url


def _retry_delay(response, attempt: int) -> float:
    value = response.headers.get("Retry-After")
    if value:
        try:
            return max(0.0, min(float(value), 15.0))
        except ValueError:
            try:
                retry_at = parsedate_to_datetime(value)
                if retry_at.tzinfo is None:
                    retry_at = retry_at.replace(tzinfo=timezone.utc)
                return max(0.0, min((retry_at - datetime.now(timezone.utc)).total_seconds(), 15.0))
            except (TypeError, ValueError, OverflowError):
                pass
    return min(0.75 * (2**attempt), 3.0)


MAX_REDIRECTS = 6                        # a page that first asks "are you signed in" takes five


def fetch_html(
    url: str,
    timeout: int = 12,
    max_redirects: int = MAX_REDIRECTS,
    max_attempts: int = 2,
) -> tuple[str, str]:
    """Fetch an HTML/text page: (decoded text, final URL)."""
    body, final_url, _content_type, encoding = fetch_raw(
        url, timeout=timeout, max_redirects=max_redirects, max_attempts=max_attempts)
    return body.decode(encoding or "utf-8", errors="replace"), final_url


def _is_pdf(content_type: str, url: str) -> bool:
    return "application/pdf" in content_type or urlparse(url).path.lower().endswith(".pdf")


def fetch_raw(
    url: str,
    timeout: int = 12,
    max_redirects: int = MAX_REDIRECTS,
    max_attempts: int = 2,
    accept_pdf: bool = False,
) -> tuple[bytes, str, str, str]:
    """(body bytes, final URL, content type, encoding). PDFs are accepted only when asked."""
    try:
        import requests
    except ImportError as exc:
        raise RuntimeError("Thiếu requests. Cài bằng: pip install -e '.[research]'") from exc

    current = url
    headers = {
        "User-Agent": user_agent_for(url),
        "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.5",
        "Accept-Language": "en-US,en;q=0.8,vi;q=0.6",
    }
    with requests.Session() as session:
        for _ in range(max_redirects + 1):
            validate_public_url(current)
            response = None
            for attempt in range(max(1, max_attempts)):
                try:
                    response = session.get(
                        current,
                        headers=headers,
                        timeout=timeout,
                        stream=True,
                        allow_redirects=False,
                    )
                except requests.RequestException as exc:
                    if attempt + 1 >= max_attempts:
                        raise FetchError(
                            f"Network request failed: {exc}", category="network_error"
                        ) from exc
                    time.sleep(min(0.75 * (2**attempt), 3.0))
                    continue

                if response.status_code in RETRYABLE_STATUS_CODES:
                    status = response.status_code
                    delay = _retry_delay(response, attempt)
                    response.close()
                    if attempt + 1 < max_attempts:
                        time.sleep(delay)
                        continue
                    category = "rate_limited" if status == 429 else "temporary_http_error"
                    raise FetchError(
                        f"HTTP {status} after {max_attempts} attempts",
                        category=category,
                        status_code=status,
                    )
                if response.status_code in {401, 403}:
                    status = response.status_code
                    response.close()
                    raise FetchError(
                        f"HTTP {status}: access denied; will not bypass site restrictions",
                        category="access_denied",
                        status_code=status,
                    )
                if response.status_code == 404 or response.status_code == 410:
                    status = response.status_code
                    response.close()
                    raise FetchError(
                        f"HTTP {status}: page not found or removed",
                        category="not_found",
                        status_code=status,
                    )
                try:
                    response.raise_for_status()
                except requests.HTTPError as exc:
                    status = response.status_code
                    response.close()
                    raise FetchError(
                        f"HTTP {status}: {exc}", category="http_error", status_code=status
                    ) from exc
                break

            if response is None:
                raise FetchError("No HTTP response received", category="network_error")

            if response.is_redirect or response.is_permanent_redirect:
                location = response.headers.get("Location")
                response.close()
                if not location:
                    raise FetchError("Redirect without Location header", category="redirect_error")
                current = urljoin(current, location)
                continue

            content_type = response.headers.get("Content-Type", "").lower()
            pdf = accept_pdf and _is_pdf(content_type, current)
            if content_type and not pdf and not any(
                item in content_type
                for item in ("text/html", "application/xhtml", "text/plain")
            ):
                response.close()
                raise FetchError(
                    f"Unsupported content type: {content_type}", category="unsupported_content"
                )

            limit = MAX_PDF_BYTES if pdf else MAX_BYTES
            chunks, size = [], 0
            try:
                for chunk in response.iter_content(65536):
                    size += len(chunk)
                    if size > limit:
                        raise FetchError(f"Page exceeds {limit // 1_000_000} MB limit",
                                         category="size_limit")
                    chunks.append(chunk)
                encoding = response.encoding or "utf-8"
                return b"".join(chunks), current, content_type, encoding
            finally:
                response.close()

    raise FetchError("Too many redirects", category="redirect_error")


def _challenge_page(html: str, text: str) -> bool:
    """An anti-bot wall has almost no text and says so. Real pages often embed reCAPTCHA scripts for their
    comment/login forms, so the word "captcha" counts only where a reader sees it (title, visible text)."""
    if len(text.strip()) >= 600:
        return False
    lowered = html.lower()
    if any(marker in lowered for marker in CHALLENGE_MARKERS):
        return True
    title = (_TITLE.search(html) or [None, ""])[1].lower()
    return "captcha" in title or "captcha" in text.lower()


def extract_text(html: str) -> str:
    text = _extract_text(html)
    if _challenge_page(html, text):
        raise FetchError(
            "Access challenge detected (CAPTCHA/anti-bot page); skipping this source",
            category="access_challenge",
        )
    return text


def _extract_text(html: str) -> str:
    try:
        import trafilatura

        # Tables carry prices, specs and figures: keep them (as markdown rows).
        try:
            text = trafilatura.extract(
                html, include_comments=False, include_tables=True, favor_precision=True,
                output_format="markdown",
            )
        except (TypeError, ValueError):          # older trafilatura without markdown output
            text = trafilatura.extract(
                html, include_comments=False, include_tables=True, favor_precision=True
            )
        if text:
            return text.strip()
    except ImportError:
        pass
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "html.parser")
    for node in soup(["script", "style", "nav", "footer", "header", "aside"]):
        node.decompose()
    return "\n".join(s.strip() for s in soup.get_text("\n").splitlines() if s.strip())


_DATE_META = re.compile(
    r"<meta[^>]+(?:property|name|itemprop)=[\"']"
    r"(?:article:published_time|og:article:published_time|datePublished|datepublished|"
    r"publish-date|pubdate|date)[\"'][^>]*content=[\"']([^\"']+)[\"']",
    re.IGNORECASE,
)
_DATE_META_REVERSED = re.compile(
    r"<meta[^>]+content=[\"']([^\"']+)[\"'][^>]+(?:property|name|itemprop)=[\"']"
    r"(?:article:published_time|og:article:published_time|datePublished|datepublished|"
    r"publish-date|pubdate|date)[\"']",
    re.IGNORECASE,
)
_JSONLD = re.compile(
    r"<script[^>]+application/ld\+json[^>]*>(.*?)</script>", re.IGNORECASE | re.DOTALL
)


def _normalize_date(value: str | None) -> str | None:
    """Return an ISO-8601 string for a publisher date, or None when unusable."""
    if not value:
        return None
    text = value.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
        return parsed.isoformat()
    except ValueError:
        pass
    for pattern in ("%Y/%m/%d %H:%M:%S", "%Y/%m/%d", "%d/%m/%Y %H:%M", "%d/%m/%Y"):
        try:
            return datetime.strptime(text, pattern).isoformat()
        except ValueError:
            continue
    return None


def _jsonld_dates(node) -> list[str]:
    found: list[str] = []
    if isinstance(node, dict):
        for key, value in node.items():
            if key in {"datePublished", "dateCreated", "uploadDate"} and isinstance(value, str):
                found.append(value)
            else:
                found.extend(_jsonld_dates(value))
    elif isinstance(node, list):
        for item in node:
            found.extend(_jsonld_dates(item))
    return found


def extract_published(html: str) -> str | None:
    """Extract the publication date from JSON-LD, meta tags, then Trafilatura."""
    for block in _JSONLD.findall(html or ""):
        try:
            found = _jsonld_dates(json.loads(block.strip()))
        except (ValueError, TypeError):
            continue
        for value in found:
            normalized = _normalize_date(value)
            if normalized:
                return normalized

    for pattern in (_DATE_META, _DATE_META_REVERSED):
        for value in pattern.findall(html or ""):
            normalized = _normalize_date(value)
            if normalized:
                return normalized

    try:
        import trafilatura

        metadata = trafilatura.extract_metadata(html or "")
        normalized = _normalize_date(getattr(metadata, "date", None))
        if normalized:
            return normalized
    except Exception:
        swallowed()
    return None


def extract_pdf_text(data: bytes, max_pages: int = MAX_PDF_PAGES) -> str:
    """Text of a PDF (reports, whitepapers, filings): the primary source behind many articles."""
    try:
        from io import BytesIO

        from pypdf import PdfReader
    except ImportError as exc:
        raise FetchError("Đọc PDF cần pypdf: pip install -e '.[research]'",
                         category="unsupported_content") from exc
    try:
        reader = PdfReader(BytesIO(data))
        pages = []
        for page in reader.pages[:max_pages]:
            try:
                pages.append(page.extract_text() or "")
            except Exception:
                swallowed()
                continue
    except Exception as exc:
        raise FetchError(f"PDF không đọc được: {type(exc).__name__}", category="unsupported_content") from exc
    text = "\n".join(" ".join(part.split()) for part in pages if part.strip())
    if not text.strip():
        raise FetchError("PDF không có lớp chữ (có thể là ảnh scan)", category="thin_content")
    return text


_ANCHOR = re.compile(r"<a\s[^>]*href=[\"']([^\"'#]+)[\"'][^>]*>(.*?)</a>", re.IGNORECASE | re.DOTALL)
_TAGS = re.compile(r"<[^>]+>")
_SKIP_LINK = re.compile(
    r"^(mailto|tel|javascript):|facebook\.com/sharer|twitter\.com/intent|x\.com/intent|"
    r"linkedin\.com/share|/login|/signin|/sign-in|/register|/dang-nhap|/subscribe|/cart|"
    r"\.(?:jpg|jpeg|png|gif|webp|svg|mp4|mp3|zip|exe)(?:\?|$)",
    re.IGNORECASE,
)


def extract_links(html: str, base_url: str, limit: int = MAX_LINKS) -> list[dict[str, str]]:
    """Outgoing links with their anchor text, so research can follow a page to its own sources."""
    from html import unescape

    found: list[dict[str, str]] = []
    seen: set[str] = set()
    page = base_url.split("#", 1)[0]
    for href, inner in _ANCHOR.findall(html or ""):
        text = " ".join(unescape(_TAGS.sub(" ", inner)).split())[:160]
        if len(text) < 3:
            continue
        url = urljoin(base_url, unescape(href.strip()))
        if not url.startswith(("http://", "https://")) or _SKIP_LINK.search(url):
            continue
        url = url.split("#", 1)[0]
        if url == page or url in seen:
            continue
        seen.add(url)
        found.append({"url": url, "text": text})
        if len(found) >= limit:
            break
    return found


REDIRECT_HOSTS = ("news.google.com",)


def is_redirect_page(url: str) -> bool:
    """Aggregator links that only reach the article through a JavaScript redirect."""
    host = (urlparse(url).hostname or "").lower()
    return host in REDIRECT_HOSTS and "/articles/" in (urlparse(url).path or "")


def _browser_fallback_enabled() -> bool:
    return os.getenv("HUB_RESEARCH_BROWSER_FALLBACK", "true").lower() in {"1", "true", "yes", "on"}


_SO_QUESTION = re.compile(r"^https?://(?:www\.)?stackoverflow\.com/(?:q|questions)/(\d+)", re.IGNORECASE)
SO_API = "https://api.stackexchange.com/2.3"


def _so_json(path: str, params: dict) -> dict:
    import requests
    response = requests.get(f"{SO_API}{path}", params={"site": "stackoverflow", **params}, timeout=15,
                            headers={"User-Agent": BOT_USER_AGENT, "Accept": "application/json"})
    response.raise_for_status()
    data = response.json()
    return data if isinstance(data, dict) else {}


def fetch_stackoverflow(url: str, api=_so_json, max_answers: int = 3) -> tuple[str, str, str | None] | None:
    """A Stack Overflow question read through the free API (the site itself answers bots with 403):
    the question, then the accepted answer and the best-voted ones. None for other URLs."""
    match = _SO_QUESTION.match(url or "")
    if not match:
        return None
    qid = match.group(1)
    question = (api(f"/questions/{qid}", {"filter": "withbody"}).get("items") or [None])[0]
    if not question:
        raise FetchError("Stack Overflow API: không có câu hỏi này", category="not_found")
    answers = api(f"/questions/{qid}/answers", {"filter": "withbody", "sort": "votes", "order": "desc",
                                                "pagesize": 10}).get("items") or []
    answers.sort(key=lambda a: (not a.get("is_accepted"), -int(a.get("score") or 0)))
    parts = [f"Câu hỏi: {_text_of(question.get('title', ''))} ({question.get('score', 0)} điểm)",
             _text_of(question.get("body", ""))]
    for answer in answers[:max_answers]:
        mark = "Câu trả lời ĐƯỢC CHẤP NHẬN" if answer.get("is_accepted") else "Câu trả lời"
        parts += [f"{mark} ({answer.get('score', 0)} điểm):", _text_of(answer.get("body", ""))]
    created = question.get("last_activity_date") or question.get("creation_date")
    published = datetime.fromtimestamp(created, tz=timezone.utc).isoformat() if created else None
    return "\n\n".join(p for p in parts if p.strip()), question.get("link") or url, published


def _text_of(html_text: str) -> str:
    """Body HTML -> text that keeps code blocks readable."""
    import html as html_lib
    text = re.sub(r"<pre[^>]*>\s*<code[^>]*>(.*?)</code>\s*</pre>", lambda m: "\n```\n" + m.group(1) + "\n```\n",
                  html_text or "", flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"<(?:br|/p|/li|/h\d)\s*/?>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", "", text)
    return re.sub(r"\n{3,}", "\n\n", html_lib.unescape(text)).strip()


def read_known_site(url: str) -> tuple[str, str, str | None] | None:
    """Stack Overflow, YouTube, GitHub, X, Reddit through their public data instead of their HTML shell."""
    so = fetch_stackoverflow(url)
    if so is not None:
        return so
    from .sites import read_site       # sites.py imports this module
    return read_site(url)


_TABLE, _ROW, _CELL = (re.compile(rf"<{tag}\b[^>]*>(.*?)(?=</{end}>|<{tag}\b|$)", re.S | re.I) for tag, end in (("table", "table"), ("tr", "tr"), ("t[hd]", "t[hd]")))


def flat_tables(text: str) -> str:
    """Pages served as markdown may hold raw HTML tables, a tag per line: one "| cell | cell |" line per row instead."""
    if "<table" not in text:
        return text

    def rows(match: re.Match) -> str:
        lines = []
        for row in _ROW.findall(match.group(1)):
            cells = [" ".join(re.sub(r"<[^>]+>", " ", cell).split()).replace("|", "/") for cell in _CELL.findall(row)]
            if any(cells):
                lines.append("| " + " | ".join(cells) + " |")
        return "\n" + "\n".join(lines) + "\n"
    return _TABLE.sub(rows, text).replace("</table>", "")


def _text_or_browser(html: str, final_url: str) -> tuple[str, str] | None:
    """(text, url) for a page, or None when it is too thin and the browser should be tried. A page that looks
    like an anti-bot wall gets one look in a real browser (it may only be a JS page that mentions a captcha);
    if the browser sees the wall too, the original error stands. The browser never solves a challenge."""
    try:
        text = flat_tables(extract_text(html))
    except FetchError as exc:
        if exc.category != "access_challenge" or not _browser_fallback_enabled():
            raise
        try:
            return _fetch_with_browser(final_url)
        except Exception:
            raise exc from None
    if len(text) >= 200 or not _browser_fallback_enabled():
        return text, final_url
    return None


def fetch_page(url: str) -> tuple[str, str, str | None, list[dict[str, str]]]:
    """Fetch one page: text, final URL, publication date (when published) and outgoing links.

    HTML pages keep their tables; PDFs are read as text; thin JS-rendered pages are rendered
    in a headless browser when Playwright is installed. Stack Overflow, YouTube, GitHub, X and Reddit
    are read through their public data (``read_known_site``).
    """
    known = read_known_site(url)
    if known is not None:
        return known[0], known[1], known[2], []
    if is_redirect_page(url) and _browser_fallback_enabled():
        # Plain HTTP only ever gets the redirect shell for these links: go straight to the browser.
        try:
            text, final_url = _fetch_with_browser(url)
            return text, final_url, None, []
        except FetchError as exc:
            if exc.category in {"access_denied", "rate_limited"}:
                raise
        except Exception:
            swallowed()
    body, final_url, content_type, encoding = fetch_raw(url, accept_pdf=True)
    if _is_pdf(content_type, final_url) and body[:5] == b"%PDF-":
        return extract_pdf_text(body), final_url, None, []
    html = body.decode(encoding or "utf-8", errors="replace")
    published = extract_published(html)
    links = extract_links(html, final_url)
    done = _text_or_browser(html, final_url)
    if done is not None:
        return done[0], done[1], published, links
    text = extract_text(html)

    # Use a real browser only for a successful but JS-rendered/thin page.
    # If Playwright is unavailable or rendering fails, preserve the HTTP result
    # so the pipeline can still use the search snippet.
    try:
        browser_text, browser_url = _fetch_with_browser(final_url)
        return browser_text, browser_url, published, links
    except FetchError as exc:
        if exc.category in {"access_denied", "rate_limited", "access_challenge"}:
            raise
        return text, final_url, published, links
    except Exception:
        swallowed()
        return text, final_url, published, links


def fetch_article_meta(url: str) -> tuple[str, str, str | None]:
    """Fetch one article: text, final URL and publication date (when published)."""
    known = read_known_site(url)
    if known is not None:
        return known
    html, final_url = fetch_html(url)
    published = extract_published(html)
    done = _text_or_browser(html, final_url)
    if done is not None:
        return done[0], done[1], published
    text = extract_text(html)

    try:
        browser_text, browser_url = _fetch_with_browser(final_url)
        return browser_text, browser_url, published
    except FetchError as exc:
        if exc.category in {"access_denied", "rate_limited", "access_challenge"}:
            raise
        return text, final_url, published
    except Exception:
        swallowed()
        return text, final_url, published


def _fetch_with_browser(url: str, timeout: int = 15) -> tuple[str, str]:
    """Render a public JS page; this is not a CAPTCHA or access-control bypass."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise RuntimeError(
            "Playwright is not installed. Install with: pip install -e '.[research-browser]' "
            "and run: playwright install chromium"
        ) from exc

    validate_public_url(url)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page(user_agent=USER_AGENT, locale="en-US")

            def guard_route(route):
                try:
                    validate_public_url(route.request.url)
                except (ValueError, OSError):
                    route.abort()
                    return
                route.continue_()

            page.route("**/*", guard_route)
            response = page.goto(url, wait_until="domcontentloaded", timeout=timeout * 1000)
            if response and response.status in {401, 403, 429}:
                raise FetchError(
                    f"Browser received HTTP {response.status}; access restriction respected",
                    category="access_denied" if response.status in {401, 403} else "rate_limited",
                    status_code=response.status,
                )
            if is_redirect_page(page.url):
                # Google News article links redirect to the publisher with JavaScript: wait for it,
                # as a reader's browser would, instead of reading the empty interstitial.
                try:
                    page.wait_for_url(lambda current: not is_redirect_page(current), timeout=10000)
                    page.wait_for_load_state("domcontentloaded", timeout=timeout * 1000)
                except Exception:
                    raise FetchError("Redirect page did not lead to the article", category="thin_content")
            page.wait_for_timeout(1200)
            html = page.content()
            if len(html.encode("utf-8", errors="ignore")) > MAX_BYTES:
                raise FetchError("Rendered page exceeds 2 MB limit", category="size_limit")
            text = extract_text(html)
            if len(text) < 200:
                raise FetchError("Browser rendered page still has insufficient text", category="thin_content")
            return text, page.url
        finally:
            browser.close()
