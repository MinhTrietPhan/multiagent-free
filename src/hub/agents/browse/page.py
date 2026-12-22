"""Open one page in headless Chromium and collect what a developer looks at first.

Read-only by design: no typing, no form submission, downloads refused. Clicking (`bấm "Giỏ hàng"`) is allowed only
on local development hosts (localhost, 127.0.0.1, ::1, *.localhost, *.test), where the user is testing their own
app. Public pages are opened through the same public-address guard as the Research Agent, and every request they
make to a private address is blocked.
"""
from __future__ import annotations

import ipaddress
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse
from ...faults import swallowed

from ...memory.store import data_dir

DESKTOP = {"width": 1366, "height": 900}
MOBILE = {"width": 390, "height": 844}
MAX_EVENTS = 15
LOCAL_SUFFIXES = (".localhost", ".test")


class BrowseError(RuntimeError):
    pass


@dataclass
class PageReport:
    url: str
    final_url: str = ""
    status: int | None = None
    title: str = ""
    seconds: float = 0.0
    text: str = ""
    console: list[str] = field(default_factory=list)        # console errors/warnings and uncaught exceptions
    failed: list[str] = field(default_factory=list)         # requests that failed or answered >= 400
    clicks: list[str] = field(default_factory=list)
    screenshot: str = ""
    counts: dict = field(default_factory=dict)              # links, buttons, forms, images without alt, ...
    blocked: int = 0


def chars() -> int:
    try:
        return max(1000, min(40000, int(os.getenv("HUB_BROWSE_CHARS", "8000"))))
    except ValueError:
        return 8000


def is_local(url: str) -> bool:
    host = (urlparse(url).hostname or "").rstrip(".").casefold()
    if host == "localhost" or host.endswith(LOCAL_SUFFIXES):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def normalize(url: str) -> str:
    url = url.strip().strip("<>\"'`").rstrip(".,;)")
    if re.match(r"^(?:localhost|127\.0\.0\.1|\[::1\])(?::\d+)?(?:/|$)", url, re.IGNORECASE):
        url = "http://" + url
    elif not re.match(r"^https?://", url, re.IGNORECASE):
        url = "https://" + url
    parsed = urlparse(url)
    if parsed.username or parsed.password:
        raise BrowseError("Không mở URL có kèm tài khoản/mật khẩu.")
    if not parsed.hostname:
        raise BrowseError(f"URL không hợp lệ: {url}")
    return url


def check_url(url: str) -> None:
    if is_local(url):
        return
    from ..research.collectors.fetch import validate_public_url
    try:
        validate_public_url(url)
    except ValueError as exc:
        raise BrowseError(f"Không mở {url}: {exc}. Chỉ mở trang công khai hoặc localhost.") from exc


def _screens_dir() -> Path:
    path = data_dir() / "browser"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _keep_last(folder: Path, keep: int = 30) -> None:
    shots = sorted(folder.glob("*.png"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in shots[keep:]:
        old.unlink(missing_ok=True)


_COUNTS_JS = """() => ({
  links: document.querySelectorAll('a[href]').length,
  buttons: document.querySelectorAll('button, [role=button], input[type=submit], input[type=button]').length,
  forms: document.querySelectorAll('form').length,
  inputs: document.querySelectorAll('input:not([type=hidden]), textarea, select').length,
  images: document.images.length,
  images_no_alt: [...document.images].filter(i => !i.hasAttribute('alt')).length,
  broken_images: [...document.images].filter(i => i.complete && i.naturalWidth === 0).length,
  h1: document.querySelectorAll('h1').length,
  width_overflow: document.documentElement.scrollWidth > window.innerWidth + 2,
})"""


def open_page(url: str, clicks: list[str] = (), mobile: bool = False, timeout: int = 20,
              screenshot: bool = True) -> PageReport:
    url = normalize(url)
    local = is_local(url)
    if clicks and not local:
        raise BrowseError("Chỉ bấm thử trên web app chạy ở máy (localhost); trang công khai chỉ được xem.")
    check_url(url)
    try:                                       # after the checks: a refused URL is refused even without Playwright
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise BrowseError("Chưa cài Playwright: pip install -e \".[research-browser]\" rồi playwright install chromium") \
            from exc
    report = PageReport(url=url)
    started = time.monotonic()
    with sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(headless=True)
        except Exception as exc:
            raise BrowseError(f"Không mở được Chromium ({exc}). Chạy: playwright install chromium") from exc
        try:
            context = browser.new_context(viewport=MOBILE if mobile else DESKTOP, accept_downloads=False,
                                          is_mobile=mobile, has_touch=mobile, locale="vi-VN")
            page = context.new_page()

            def guard(route):
                target = route.request.url
                if local or not target.startswith(("http://", "https://")):
                    route.continue_()
                    return
                try:
                    check_url(target)
                except BrowseError:
                    report.blocked += 1
                    route.abort()
                    return
                route.continue_()

            def on_console(message):
                if message.type in {"error", "warning"} and len(report.console) < MAX_EVENTS:
                    where = message.location.get("url", "") if isinstance(message.location, dict) else ""
                    line = message.location.get("lineNumber") if isinstance(message.location, dict) else None
                    name = urlparse(where).path.rsplit("/", 1)[-1] or urlparse(where).path or "/"
                    suffix = f" ({name}:{line + 1 if isinstance(line, int) else '?'})" if where else ""
                    report.console.append(f"{message.type}: {message.text[:300]}{suffix}")

            def on_page_error(error):
                if len(report.console) < MAX_EVENTS:
                    report.console.append(f"exception: {str(error)[:300]}")

            def on_failed(request):
                if len(report.failed) < MAX_EVENTS:
                    reason = request.failure or "failed"
                    if "ERR_ABORTED" in str(reason) and report.blocked:
                        return
                    report.failed.append(f"{request.method} {request.url[:200]} → {reason}")

            def on_response(response):
                if response.status >= 400 and len(report.failed) < MAX_EVENTS:
                    report.failed.append(f"{response.request.method} {response.url[:200]} → HTTP {response.status}")

            page.route("**/*", guard)
            page.on("console", on_console)
            page.on("pageerror", on_page_error)
            page.on("requestfailed", on_failed)
            page.on("response", on_response)
            try:
                response = page.goto(url, wait_until="load", timeout=timeout * 1000)
            except Exception as exc:
                text = str(exc).splitlines()[0]
                if "ERR_CONNECTION_REFUSED" in text:
                    raise BrowseError(f"Không kết nối được {url}: server chưa chạy? (vd `/run npm run dev`)") from exc
                raise BrowseError(f"Không mở được {url}: {text[:300]}") from exc
            report.status = response.status if response else None
            try:
                page.wait_for_load_state("networkidle", timeout=5000)
            except Exception:
                swallowed()                                   # long-polling apps never go idle: what loaded is enough
            for target in clicks:
                try:
                    element = page.get_by_text(target, exact=False).first
                    element.click(timeout=5000)
                    page.wait_for_timeout(800)
                    report.clicks.append(f"✓ bấm «{target}» → {page.url}")
                except Exception as exc:
                    report.clicks.append(f"✗ bấm «{target}»: {str(exc).splitlines()[0][:150]}")
                    break
            report.final_url, report.title = page.url, page.title()
            report.seconds = time.monotonic() - started
            try:
                report.counts = page.evaluate(_COUNTS_JS)
            except Exception:
                swallowed()
                report.counts = {}
            try:
                report.text = " ".join(page.inner_text("body", timeout=3000).split())[:chars()]
            except Exception:
                swallowed()
                report.text = ""
            if screenshot:
                folder = _screens_dir()
                host = re.sub(r"[^a-z0-9]+", "-", (urlparse(report.final_url).netloc or "page").casefold()).strip("-")
                path = folder / f"{host}-{time.strftime('%Y%m%d-%H%M%S')}{'-mobile' if mobile else ''}.png"
                page.screenshot(path=str(path), full_page=True)
                report.screenshot = str(path)
                _keep_last(folder)
        finally:
            browser.close()
    return report


def render(report: PageReport, mobile: bool = False) -> str:
    status = f"HTTP {report.status}" if report.status else "không rõ mã trả về"
    lines = [f"## 🌐 {report.title or report.final_url}",
             f"{report.final_url} · {status} · {report.seconds:.1f}s · {'điện thoại 390px' if mobile else 'máy tính'}"]
    counts = report.counts or {}
    problems = []
    if counts.get("broken_images"):
        problems.append(f"{counts['broken_images']} ảnh không tải được")
    if counts.get("images_no_alt"):
        problems.append(f"{counts['images_no_alt']} ảnh thiếu alt")
    if counts.get("width_overflow"):
        problems.append("trang tràn ngang (có thanh cuộn ngang)")
    if counts and not counts.get("h1"):
        problems.append("không có thẻ h1")
    errors = len(report.console) + len(report.failed)
    lines.append("")
    lines.append("✅ Không thấy lỗi console hay request hỏng." if not errors else
                 f"❌ {len(report.console)} lỗi/cảnh báo console · {len(report.failed)} request hỏng")
    if report.console:
        lines += ["", "**Console:**", *[f"- `{e}`" for e in report.console]]
    if report.failed:
        lines += ["", "**Request hỏng:**", *[f"- `{e}`" for e in report.failed]]
    if report.clicks:
        lines += ["", "**Bấm thử:**", *[f"- {c}" for c in report.clicks]]
    if problems:
        lines += ["", "**Cần xem:** " + " · ".join(problems)]
    if counts:
        lines += ["", f"{counts.get('links', 0)} link · {counts.get('buttons', 0)} nút · {counts.get('forms', 0)} form · "
                      f"{counts.get('inputs', 0)} ô nhập · {counts.get('images', 0)} ảnh"]
    if report.blocked:
        lines.append(f"Đã chặn {report.blocked} request tới địa chỉ nội bộ.")
    preview = report.text[:600] + ("…" if len(report.text) > 600 else "")
    if preview:
        lines += ["", "**Nội dung (đầu trang):**", preview]
    if report.screenshot:
        lines += ["", f"Ảnh chụp: {report.screenshot}"]
    return "\n".join(lines)
