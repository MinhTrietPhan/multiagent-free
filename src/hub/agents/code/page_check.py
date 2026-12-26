"""Open the page a patch changed, like a person would: does it load without errors, do its buttons do something?

A page can be "done" and still be dead: one missing quote in an inline script stops every button on it, and neither
the diff nor a Python check shows that. Here the project folder is served on 127.0.0.1 and the page opened in the
/browse agent's headless Chromium (0 requests to a model): uncaught exceptions with file:line, files of the project
that are missing, a click on every visible button, a few keys when there is a canvas (games), and a screenshot.

Problems are of two kinds: ``errors`` (surely broken: exceptions, missing files, a button nothing listens to) and
``notes`` (a click changed nothing that can be seen: maybe a sound, maybe a dead button).
Without Playwright/Chromium the inline scripts are still checked for syntax with ``node --check``, when Node is there.
"""
from __future__ import annotations

import re
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from ...faults import swallowed

from ...progress import report as progress
from ...project_files import iter_project_files
from .checks import package_json, which
from .security import is_private_path

MAX_PAGES, MAX_BUTTONS, MAX_PROBLEMS = 2, 12, 8
BUDGET_SECONDS = 25
_WHOLE_PAGE = re.compile(r"<!doctype\s+html|<html[\s>]|<body[\s>]", re.IGNORECASE)
_TEMPLATE = re.compile(r"\{%|<\?php|<%")                      # needs its server: as a file it is not the real page
_SCRIPT = re.compile(r"<script\b([^>]*)>(.*?)</script\s*>", re.IGNORECASE | re.DOTALL)
_BUILT = ("vite", "webpack", "next", "react-scripts", "parcel", "@angular/core", "nuxt", "svelte")
_CLICKABLE = "button, [role=button], [onclick], input[type=button], input[type=submit], summary"

# Anything the page changes that can be seen: DOM edits, canvas drawing, a form value, scrolling, a new address.
_WATCH_JS = """() => {
  if (window.__hubWatch) return;
  const w = window.__hubWatch = {n: 0};
  new MutationObserver(m => { w.n += m.length; }).observe(document.documentElement,
    {subtree: true, childList: true, attributes: true, characterData: true});
  addEventListener('scroll', () => { w.n++; }, true);
  for (const name of ['play', 'pause']) addEventListener(name, () => { w.n++; }, true);
  const Audio = window.AudioContext || window.webkitAudioContext;
  if (Audio) for (const f of ['createOscillator', 'createBufferSource', 'resume', 'suspend', 'close']) {
    const own = Audio.prototype[f] || (window.BaseAudioContext && BaseAudioContext.prototype[f]);
    if (own) Audio.prototype[f] = function (...a) { w.n++; return own.apply(this, a); };
  }
}"""
_STATE_JS = """() => {
  const forms = [...document.querySelectorAll('input, textarea, select')].map(e => e.value + e.checked).join('|');
  let ink = 0;
  for (const c of [...document.querySelectorAll('canvas')].slice(0, 3)) {
    try { const u = c.toDataURL(); for (let i = 0; i < u.length; i += 97) ink = (ink * 31 + u.charCodeAt(i)) | 0; } catch (e) {}
  }
  return [window.__hubWatch ? window.__hubWatch.n : 0, forms, ink, location.href].join('~');
}"""
# "Thêm" does nothing while its box is empty. A number suits a name, a price and a calculator (`eval`) alike.
_FILL_JS = """() => {
  const values = {email: 'thu@example.com', url: 'https://example.com', tel: '0900000000', date: '2026-01-15', time: '08:00',
                  text: '12', search: '12', number: '12', password: 'Thu12345', textarea: '12'};
  for (const e of [...document.querySelectorAll('input, textarea')].slice(0, 20)) {
    const value = values[e.tagName === 'TEXTAREA' ? 'textarea' : e.type];
    if (!value || e.value || e.readOnly || e.disabled || !e.getClientRects().length) continue;
    const own = e.tagName === 'TEXTAREA' ? HTMLTextAreaElement : HTMLInputElement;
    Object.getOwnPropertyDescriptor(own.prototype, 'value').set.call(e, value);
    for (const name of ['input', 'change']) e.dispatchEvent(new Event(name, {bubbles: true}));
  }
}"""
# A button with a job of its own, even when no script listens to it
_NATIVE_JS = """i => { const e = window.__hubButtons[i]; return !!e.closest(
  'form, a[href], label, summary, dialog, [popovertarget], [commandfor], [data-bs-toggle], [data-toggle]'); }"""
_BUTTONS_JS = """selector => {
  const seen = e => { const r = e.getBoundingClientRect(), s = getComputedStyle(e);
    return r.width > 3 && r.height > 3 && s.visibility !== 'hidden' && s.display !== 'none' && !e.disabled; };
  window.__hubButtons = [...document.querySelectorAll(selector)].filter(seen);
  return window.__hubButtons.map(e =>
    (e.innerText || e.value || e.getAttribute('aria-label') || e.title || e.id || e.tagName).trim().replace(/\\s+/g, ' ').slice(0, 40));
}"""


@dataclass
class PageCheck:
    page: str
    opened: bool = False                                  # False: only the syntax was checked (no browser here)
    errors: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    lines: dict[str, list[int]] = field(default_factory=dict)
    clicked: int = 0
    screenshot: str = ""

    def add(self, text: str, rel: str = "", line: int = 0) -> None:
        text = " ".join(text.split())[:300]
        if rel and line > 0:
            self.lines.setdefault(rel, [])
            if line not in self.lines[rel]:
                self.lines[rel].append(line)
            text = f"{rel}:{line}: {text}"
        if text not in self.errors and len(self.errors) < MAX_PROBLEMS:
            self.errors.append(text)


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")[:600_000]
    except OSError:
        return ""


def is_page(root: Path, rel: str) -> bool:
    """A whole page that opens as a file (not a fragment, a server template or the shell of a bundled app)."""
    if not rel.lower().endswith((".html", ".htm")) or is_private_path(rel, root):
        return False
    text = _read(Path(root) / rel)
    if not _WHOLE_PAGE.search(text) or _TEMPLATE.search(text):
        return False
    data = package_json(root)
    uses = {**(data.get("dependencies") or {}), **(data.get("devDependencies") or {})}
    return not any(name in uses for name in _BUILT)


def _html_files(root: Path, limit: int = 40) -> list[str]:
    found = []
    for path in iter_project_files(Path(root), max_files=3000):
        if path.suffix.lower() in {".html", ".htm"}:
            found.append(path.relative_to(root).as_posix())
            if len(found) >= limit:
                break
    return sorted(found, key=lambda rel: (rel.count("/"), Path(rel).name != "index.html", rel))


def pages_for(root: Path, changed: list[str]) -> list[str]:
    """The pages to open after a patch: changed ones, and pages that load a changed script or style sheet."""
    root = Path(root)
    pages = [rel for rel in changed if is_page(root, rel)]
    assets = [Path(rel).name for rel in changed if rel.lower().endswith((".js", ".mjs", ".css"))]
    if assets and not pages:
        pages = [rel for rel in _html_files(root) if is_page(root, rel)
                 and any(name in _read(root / rel) for name in assets)]
    return pages[:MAX_PAGES]


def may_change_page(rel: str) -> bool:
    return rel.lower().endswith((".html", ".htm", ".js", ".mjs", ".css"))


def main_page(root: Path) -> str:
    """The page of a project that is a web page ('' when it has none)."""
    return next((rel for rel in _html_files(Path(root)) if is_page(Path(root), rel)), "")


def check_syntax(root: Path, rel: str, result: PageCheck) -> None:
    """`node --check` on the inline scripts; blank lines keep the line numbers of the page."""
    node = which("node")
    if not node:
        return
    text = _read(Path(root) / rel)
    for match in _SCRIPT.finditer(text):
        attributes, code = match.group(1), match.group(2)
        kind = re.search(r"type\s*=\s*[\"']?([\w/+-]+)", attributes)
        kind = kind.group(1).casefold() if kind else ""
        if re.search(r"\bsrc\s*=", attributes) or not code.strip() or kind not in {"", "module", "text/javascript"}:
            continue
        before = text.count("\n", 0, match.start(2))
        with tempfile.TemporaryDirectory(prefix="hub-page-") as folder:
            script = Path(folder) / ("inline.mjs" if kind == "module" else "inline.cjs")
            script.write_text("\n" * before + code, encoding="utf-8")
            try:
                done = subprocess.run([node, "--check", str(script)], capture_output=True, text=True, timeout=20,
                                      encoding="utf-8", errors="replace")
            except (OSError, subprocess.SubprocessError):
                return
        if done.returncode:
            line = re.search(r"inline\.[cm]js:(\d+)", done.stderr or "")
            why = re.search(r"^\w*Error: .+$", done.stderr or "", re.MULTILINE)
            result.add(why.group(0) if why else "SyntaxError", rel, int(line.group(1)) if line else 0)


def _listened(cdp, index: int) -> bool:
    """Does the button, or anything it sits in (up to the window), listen to clicks? Not known counts as yes."""
    chain = f"""(() => {{ const out = []; let e = window.__hubButtons[{index}];
        while (e) {{ out.push(e); e = e.parentElement; }} return [...out, document, window]; }})()"""
    try:
        array = cdp.send("Runtime.evaluate", {"expression": chain})["result"]["objectId"]
        for item in cdp.send("Runtime.getProperties", {"objectId": array, "ownProperties": True})["result"]:
            target = item.get("value", {}).get("objectId")
            if not item["name"].isdigit() or not target:
                continue
            found = cdp.send("DOMDebugger.getEventListeners", {"objectId": target}).get("listeners", [])
            if any(e.get("type") in {"click", "pointerdown", "pointerup", "mousedown", "mouseup", "touchstart", "touchend"}
                   for e in found):
                return True
        return False
    except Exception:
        swallowed()
        return True


def check_page(root: Path, rel: str, budget: float = BUDGET_SECONDS, screenshot: bool = True, blank: bool = False) -> PageCheck:
    """Open one page of the project and try it. Never raises; without a browser only the syntax is checked. ``blank``: a page with nothing on it is an error."""
    root, result = Path(root).resolve(), PageCheck(rel)
    check_syntax(root, rel, result)
    try:
        _try_page(root, rel, result, time.monotonic() + budget, screenshot, blank)
    except Exception as exc:                      # no Playwright, no Chromium, a crash of the browser: say what was done
        if not result.opened:
            result.notes.append(f"không mở được trình duyệt ẩn ({type(exc).__name__}): chỉ kiểm tra cú pháp script")
    return result


def _try_page(root: Path, rel: str, result: PageCheck, end: float, screenshot: bool, blank: bool = False) -> None:
    from urllib.parse import quote, unquote, urlparse

    from playwright.sync_api import sync_playwright

    from ..browse.page import BrowseError, _keep_last, _screens_dir, check_url
    from .webcheck import static_server

    with static_server(root) as port, sync_playwright() as playwright:
        here = f"http://127.0.0.1:{port}/"
        address = here + quote(rel)
        browser = playwright.chromium.launch(headless=True, args=["--mute-audio"])
        try:
            page = browser.new_context(viewport={"width": 1280, "height": 800}, accept_downloads=False,
                                       locale="vi-VN").new_page()
            page.set_default_timeout(3000)

            def guard(route):
                url, method = route.request.url, route.request.method
                if url.startswith((here, "data:", "blob:", "about:")):
                    return route.continue_()
                if method != "GET":                         # a trial click must not send anything out
                    return route.abort()
                try:
                    check_url(url)
                except BrowseError:
                    return route.abort()
                return route.continue_()

            def on_response(response):
                if response.status >= 400 and response.url.startswith(here):
                    path = unquote(urlparse(response.url).path).lstrip("/")
                    if path != "favicon.ico":
                        result.add(f"không có file {path} (trang gọi tới, HTTP {response.status})")

            def on_exception(event):
                detail = event.get("exceptionDetails") or {}
                text = str((detail.get("exception") or {}).get("description") or detail.get("text") or "").split("\n")[0]
                frames = (detail.get("stackTrace") or {}).get("callFrames") or [detail]
                frame = next((f for f in frames if str(f.get("url", "")).startswith(here)), None)
                source = unquote(urlparse(frame["url"]).path).lstrip("/") if frame else ""
                if "NotAllowedError" in text or not text:   # autoplay refused by the hidden browser
                    return
                result.add(text, source, int(frame.get("lineNumber", -1)) + 1 if frame else 0)

            page.route("**/*", guard)
            page.on("response", on_response)
            page.on("dialog", lambda dialog: dialog.accept())
            cdp = page.context.new_cdp_session(page)
            cdp.on("Runtime.exceptionThrown", on_exception)
            cdp.send("Runtime.enable")
            page.goto(address, wait_until="load", timeout=15000)
            result.opened = True
            page.wait_for_timeout(500)
            page.evaluate(_WATCH_JS)
            if blank and page.evaluate(_BLANK_JS):
                result.add("trang trắng: mở lên không có chữ, nút hay hình nào")
            if screenshot:
                shot = _screens_dir() / f"page-{re.sub(r'[^a-z0-9]+', '-', root.name.casefold())}-{time.strftime('%Y%m%d-%H%M%S')}.png"
                page.screenshot(path=str(shot))
                result.screenshot = str(shot)
                _keep_last(shot.parent)
            _click_all(page, cdp, address, result, end)
            page.mouse.click(4, 400)                       # the empty side of the page: "bấm bất kỳ đâu …"
            if page.locator("canvas").count():
                for key in ("Enter", "Space", "ArrowRight", "ArrowUp", "ArrowLeft", "ArrowDown"):
                    page.keyboard.press(key)
                    page.wait_for_timeout(120)
            page.wait_for_timeout(300)
        finally:
            browser.close()


def _click_all(page, cdp, address: str, result: PageCheck, end: float) -> None:
    names = page.evaluate(_BUTTONS_JS, _CLICKABLE)
    total = min(len(names), MAX_BUTTONS)
    # asked before the first click: the browser driver adds click listeners of its own to the window while it clicks
    listened = [_listened(cdp, index) for index in range(total)]
    for index in range(total):
        if time.monotonic() > end:
            break
        try:
            handle = page.evaluate_handle("i => window.__hubButtons[i]", index).as_element()
            if handle is None or not handle.is_visible():   # a click before this one closed it
                continue
            page.evaluate(_FILL_JS)
            errors, before = len(result.errors), page.evaluate(_STATE_JS)
            page.wait_for_timeout(60)
            moving = page.evaluate(_STATE_JS) != before      # a clock, an animation: a change proves nothing here
            before = page.evaluate(_STATE_JS)
            try:
                handle.click(timeout=1500)
            except Exception:                              # something lies over it: a person could not press it either
                swallowed()
                if _covered(page, index):
                    result.add(f"nút «{names[index]}» bị phần tử khác che, không bấm được")
                continue
            result.clicked += 1
            page.wait_for_timeout(250)
            if page.url.split("#")[0] != address:
                page.goto(address, wait_until="load", timeout=10000)
                page.evaluate(_WATCH_JS)
                page.evaluate(_BUTTONS_JS, _CLICKABLE)
                continue
            if len(result.errors) > errors or page.evaluate(_NATIVE_JS, index):
                continue
            if not listened[index]:
                result.add(f"nút «{names[index]}» không gắn xử lý nào: bấm vào không có gì xảy ra")
                continue
            if moving or page.evaluate(_STATE_JS) != before:
                continue
            page.wait_for_timeout(1100)                    # started with a timer: fireworks once a second, a countdown
            if page.evaluate(_STATE_JS) == before:
                result.notes.append(f"bấm nút «{names[index]}» không thấy gì thay đổi trên trang")
        except Exception as exc:                          # the page replaced its own content: go on with the next one
            if "closed" in str(exc).casefold():
                return


def _covered(page, index: int) -> bool:
    return bool(page.evaluate("""i => { const e = window.__hubButtons[i]; if (!e || !e.isConnected) return false;
        e.scrollIntoView({block: 'center'}); const r = e.getBoundingClientRect();
        const top = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
        return !!top && top !== e && !e.contains(top) && !top.contains(e); }""", index))


def label(result: PageCheck) -> str:
    what = f"mở {result.page} trong trình duyệt ẩn" if result.opened else f"cú pháp script trong {result.page}"
    return what + (f", bấm thử {result.clicked} nút" if result.clicked else "")


def as_result(result: PageCheck) -> dict:
    """The shape every other check of the Code Agent has."""
    output = "\n".join(result.errors) if result.errors else "\n".join(result.notes[:4])
    return {"cmd": label(result), "ok": not result.errors, "skipped": False, "output": output,
            "page": result.page, "shot": result.screenshot,
            **({"note": "; ".join(result.notes[:2])} if result.notes and not result.errors else {})}


def without_old_errors(results: list[dict], before: Path) -> list[dict]:
    """Errors the page already had before the patch become a note: nobody asked for them to be fixed."""
    out = []
    for r in results:
        if r["ok"] or not is_page(before, r["page"]):
            out.append(r)
            continue
        bare = lambda e: re.sub(r":\d+: ", ": ", e)          # noqa: E731 - the patch moves lines
        old = {bare(e) for e in check_page(before, r["page"], screenshot=False).errors}
        new = [e for e in r["output"].splitlines() if bare(e) not in old]
        out.append({**r, "ok": not new, "output": "\n".join(new or r["output"].splitlines()),
                    **({} if new else {"note": "lỗi đã có từ trước lần sửa này: " + r["output"].splitlines()[0][:160]})})
    return out


_BUILD_FOLDERS = ("dist", "build", "out")
_BLANK_JS = """() => !document.body.innerText.trim() && !document.querySelector('canvas, svg, img, video, input, button, iframe')"""


def _own_files_there(folder: Path) -> bool:
    """A page built for a sub-address (`base: "/shop/"`) asks for files that are not at this place: nothing can be said here."""
    sources = [re.search(r"""\bsrc\s*=\s*["']([^"']+)""", m.group(1)) for m in _SCRIPT.finditer(_read(folder / "index.html"))]
    return all((folder / s.group(1).lstrip("./")).is_file() for s in sources if s and not re.match(r"(?:https?:)?//", s.group(1)))


def built(root: Path, since: float) -> dict | None:
    """Open what `npm run build` has just written: a green build says nothing about a page that stays white. None = nothing to open."""
    for name in _BUILD_FOLDERS:
        folder = Path(root) / name
        page = folder / "index.html"
        if not page.is_file() or page.stat().st_mtime < since - 2 or not _own_files_there(folder):
            continue
        progress(f"Mở thử {name}/index.html vừa build…")
        result = check_page(folder, "index.html", blank=True)
        result.page = f"{name}/index.html"
        # what only fails because the server behind the page does not run here is not the page's fault
        server = [e for e in result.errors if e.startswith("không có file") and "." not in e.split(" (trang gọi")[0].rsplit("/", 1)[-1].removeprefix("không có file ")]
        result.errors = [e for e in result.errors if e not in server and (not server or "ReferenceError" in e) and "Failed to fetch" not in e]
        # always the same words: the page that opens after a repair takes the place of the one that did not
        return {**as_result(result), "cmd": f"mở {result.page} vừa build trong trình duyệt ẩn", "seconds": 0.0, "kind": "page"} if result.opened else None
    return None


def run(root: Path, pages: list[str], screenshot: bool = True) -> list[dict]:
    results = []
    for rel in pages[:MAX_PAGES]:
        progress(f"Mở thử {rel} trong trình duyệt ẩn, bấm các nút…")
        results.append(as_result(check_page(root, rel, screenshot=screenshot)))
    return results
