"""One browser the Web Agent drives: numbered elements in, small actions out. No model, no decisions here.

Playwright's sync API must stay on the thread that started it, while the hub may resume a conversation from any
thread, so every call goes through one worker thread. The profile in ``<data dir>/web-profile`` keeps the cookies of
sites the *user* signed in to by hand (in the visible window); the agent itself never types a password.

Guards that hold whatever the model asks for: public addresses only (localhost when the user's own request names it),
no request to a private address, no downloads, no uploads, dialogs are refused unless the user approved the click.
"""
from __future__ import annotations

import re
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from pathlib import Path
from urllib.parse import urlparse

from ... import cancel
from ...faults import swallowed
from ...memory.store import data_dir
from ..browse.page import DESKTOP, BrowseError, _keep_last, _screens_dir, check_url, is_local, normalize

MAX_ELEMENTS = 130
TEXT_CHARS = 3500
IDLE_SECONDS = 20 * 60                 # a page waiting for the user's answer is closed after this
KEYS = {"enter": "Enter", "escape": "Escape", "tab": "Tab", "arrowdown": "ArrowDown", "arrowup": "ArrowUp"}

_SNAPSHOT_JS = r"""(max) => {
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const shown = el => { const r = el.getBoundingClientRect(), s = getComputedStyle(el);
    return r.width > 2 && r.height > 2 && s.visibility !== 'hidden' && s.display !== 'none' && s.opacity !== '0'; };
  const byIds = ids => clean((ids || '').split(/\s+/).map(i => (document.getElementById(i) || {}).innerText || '').join(' '));
  const labelText = l => { const c = l.cloneNode(true); c.querySelectorAll('select,textarea,script,style').forEach(x => x.remove()); return c.textContent; };
  const labelOf = el => {
    const own = clean(el.getAttribute('aria-label')) || byIds(el.getAttribute('aria-labelledby'));
    if (own) return own;
    if (el.labels && el.labels.length) return clean([...el.labels].map(labelText).join(' '));
    const type = (el.type || '').toLowerCase();
    if (el.tagName === 'INPUT' && ['submit', 'button', 'reset'].includes(type)) return clean(el.value) || type;
    const text = el.tagName === 'SELECT' || el.tagName === 'INPUT' || el.tagName === 'TEXTAREA' ? '' : clean(el.innerText);
    const image = el.querySelector && el.querySelector('img[alt]');
    return text || clean(el.placeholder) || clean(el.title) || clean(image && image.alt) || clean(el.name) || clean(el.id);
  };
  const questionOf = el => { const g = el.closest('fieldset,[role=radiogroup],[role=group],[role=listitem]'); if (!g) return '';
    const legend = g.querySelector('legend,[role=heading]');
    return clean(g.getAttribute('aria-label')) || byIds(g.getAttribute('aria-labelledby')) || clean(legend && legend.innerText); };
  // What a button stands next to ("Đơn A · 12/3" for the third «Xoá»): the row it is in, or the first text around it
  const nearOf = (el, own) => {
    const rest = box => { let t = clean(box.innerText);
      for (const b of box.querySelectorAll('button,a,[role=button],select,option')) { const s = clean(b.innerText); if (s) t = clean(t.replace(s, ' ')); }
      return t === own ? '' : t; };
    const row = el.closest('tr,li,[role=row],[role=listitem],article,[role=article]');
    if (row) return row.textContent.length > 5000 ? '' : rest(row);
    if (el.closest('form,nav,header,footer')) return '';
    for (let box = el.parentElement, i = 0; box && box !== document.body && i < 4; box = box.parentElement, i++) {
      if (box.textContent.length > 2000) return '';
      const t = rest(box); if (t) return t.length > 400 ? '' : t; }
    return ''; };
  const secretOf = el => { const t = (el.type || '').toLowerCase(), a = (el.autocomplete || '').toLowerCase();
    const n = [el.name, el.id, el.placeholder, labelOf(el)].join(' ').toLowerCase();
    return t === 'password' || /^cc-|one-time-code|current-password|new-password/.test(a) ||
      /passw|mật khẩu|mat khau|\botp\b|mã xác (minh|thực)|verification code|\bcvv\b|\bcvc\b|card.?num|số thẻ|so the\b|số tài khoản|account.?number|cccd|cmnd|căn cước|passport|hộ chiếu|\bpin\b|api.?key|secret/.test(n); };
  const searchForm = f => { if (!f) return false; if (f.getAttribute('role') === 'search' || f.querySelector('input[type=search]')) return true;
    const fields = [...f.elements].filter(e => /^(INPUT|TEXTAREA|SELECT)$/.test(e.tagName) && !['hidden', 'submit', 'button', 'image', 'reset'].includes(e.type));
    return fields.length === 1 && fields[0].type === 'text' && /^(q|s|k|key|keyword|query|search|tim|tukhoa)/i.test(fields[0].name || fields[0].id || ''); };
  document.querySelectorAll('[data-hub-id]').forEach(e => e.removeAttribute('data-hub-id'));
  const want = 'a[href],button,input:not([type=hidden]),textarea,select,summary,[role=button],[role=link],[role=checkbox],[role=radio],' +
    '[role=tab],[role=menuitem],[role=option],[role=combobox],[role=textbox],[role=switch],[role=listbox],[contenteditable=true],[contenteditable=""]';
  const dialogs = [...document.querySelectorAll('dialog[open],[role=dialog],[aria-modal=true]')].filter(shown);
  let all = [...document.querySelectorAll(want)];
  if (dialogs.length) all = [...all.filter(e => dialogs.some(d => d.contains(e))), ...all.filter(e => !dialogs.some(d => d.contains(e)))];
  const items = []; let left = 0; const links = new Set();
  for (const el of all) {
    const type = (el.type || '').toLowerCase(), tag = el.tagName.toLowerCase();
    const choice = type === 'checkbox' || type === 'radio';
    if (!shown(el) && !(choice && el.labels && [...el.labels].some(shown))) continue;
    const role = el.getAttribute('role') || (tag === 'a' ? 'link' : tag === 'button' || ['submit', 'button', 'image', 'reset'].includes(type) ? 'button'
      : choice ? type : tag === 'select' ? 'select' : tag === 'summary' ? 'button' : 'textbox');
    const name = labelOf(el).slice(0, 110);
    // a "link" that opens no page: its click runs a script of the page, like a button
    const acts = tag !== 'a' || /^(#!?|javascript:.*)?$/i.test((el.getAttribute('href') || '').trim()) || el.hasAttribute('onclick') || el.hasAttribute('data-method');
    const near = items.length < max && (role === 'button' || role === 'menuitem' || role === 'link' && (acts || el.closest('tr,li'))) ? nearOf(el, name).slice(0, 160) : '';
    if (role === 'link') { const key = name + '|' + el.href + (acts ? '|' + near : ''); if (!name || links.has(key)) continue; links.add(key); }
    if (items.length >= max) { left++; continue; }
    const form = el.form || el.closest('form');
    const n = items.length + 1; el.setAttribute('data-hub-id', String(n));
    items.push({ n, role, type, name, secret: secretOf(el), file: type === 'file',
      value: ['password', 'submit', 'button', 'file'].includes(type) || choice ? '' : clean(tag === 'select' ? (el.selectedOptions[0] || {}).text : 'value' in el && tag !== 'button' ? el.value : '').slice(0, 120),
      checked: choice ? el.checked : el.getAttribute('aria-checked') === 'true' || el.getAttribute('aria-selected') === 'true',
      required: !!el.required || el.getAttribute('aria-required') === 'true', disabled: !!el.disabled || el.getAttribute('aria-disabled') === 'true',
      popup: el.hasAttribute('aria-haspopup') || el.hasAttribute('aria-expanded') || tag === 'summary',
      options: tag === 'select' ? [...el.options].slice(0, 25).map(o => clean(o.text)) : [],
      group: choice || ['radio', 'checkbox'].includes(role) ? questionOf(el).slice(0, 120) : '',
      submit: !!form && (tag === 'button' ? (el.type || 'submit') === 'submit' : ['submit', 'image'].includes(type)),
      in_form: !!form, search: searchForm(form), href: tag === 'a' ? el.href : '', acts, near });
  }
  const captcha = [...document.querySelectorAll('iframe')].some(f => shown(f) &&
    /recaptcha\/(api2|enterprise)\/(anchor|bframe)(?!.*size=invisible)|hcaptcha\.com|challenges\.cloudflare\.com|arkoselabs|geetest/.test(f.src || '')) ||
    !!document.querySelector('.cf-turnstile, .geetest_holder');
  const main = dialogs[0] || document.querySelector('main,[role=main],article') || document.body;
  let text = clean(main ? main.innerText : '');
  if (text.length < 400 && document.body) text = clean(document.body.innerText);
  return { url: location.href, title: document.title, items, left, captcha, text, dialog: dialogs.length > 0,
    scrolled: Math.round(scrollY), height: Math.round(document.documentElement.scrollHeight), view: innerHeight,
    password: !!document.querySelector('input[type=password]') };
}"""

# What the click on element n would send: the fields of its form, or every filled field of the page
_FILLED_JS = r"""(n) => {
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const target = document.querySelector(`[data-hub-id="${n}"]`);
  const form = target && (target.form || target.closest('form'));
  const fields = [...(form || document).querySelectorAll('input:not([type=hidden]),textarea,select,[role=textbox],[contenteditable=true],[role=radio],[role=checkbox]')];
  const labelText = l => { const c = l.cloneNode(true); c.querySelectorAll('select,textarea,script,style').forEach(x => x.remove()); return c.textContent; };
  const label = el => clean(el.getAttribute('aria-label')) || clean(el.labels && [...el.labels].map(labelText).join(' ')) || clean(el.placeholder) || clean(el.name) || clean(el.id);
  const out = [];
  for (const el of fields) {
    const type = (el.type || '').toLowerCase(), role = el.getAttribute('role');
    if (['submit', 'button', 'image', 'reset', 'file'].includes(type)) continue;
    if (type === 'radio' || type === 'checkbox' || role === 'radio' || role === 'checkbox') {
      if (!(el.checked || el.getAttribute('aria-checked') === 'true')) continue;
      const g = el.closest('fieldset,[role=radiogroup],[role=group],[role=listitem]'), legend = g && g.querySelector('legend,[role=heading]');
      out.push([clean(legend && legend.innerText) || 'Chọn', label(el) || clean(el.value)]); continue;
    }
    const value = type === 'password' ? (el.value ? '••••' : '') : clean(el.tagName === 'SELECT' ? (el.selectedOptions[0] || {}).text : 'value' in el ? el.value : el.innerText);
    if (value) out.push([label(el) || '(ô không tên)', value]);
  }
  return out.slice(0, 40);
}"""


class Driver:
    """One browser window with one current page. ``headless=False`` shows it on the computer for the user to take over."""

    def __init__(self, headless: bool = True, allow_local: bool = False, profile: Path | None = None):
        self.headless, self.allow_local = headless, allow_local
        self.profile = profile or data_dir() / "web-profile"
        self.notes: list[str] = []                    # dialogs, blocked things: told to the model with the next page
        self.closed = False
        self._approve_dialog = False
        self._hosts: dict[str, bool] = {}
        self._pool = ThreadPoolExecutor(1, thread_name_prefix="hub-web")
        self._timer: threading.Timer | None = None
        try:
            self._run(self._start, timeout=60)
        except BaseException:
            self.close()
            raise

    # -- thread plumbing ---------------------------------------------------
    def _run(self, fn, *args, timeout: float = 45):
        """Run on the browser's own thread; /stop ends the waiting at once (the step itself has its own time limit)."""
        if self.closed:
            raise BrowseError("Phiên trình duyệt đã đóng.")
        self._touch()
        future: Future = self._pool.submit(fn, *args)
        end = time.monotonic() + timeout
        while True:
            try:
                return future.result(timeout=0.15)
            except FutureTimeout:
                if future.done():                     # a TimeoutError of the step itself
                    raise
                cancel.check()
                if time.monotonic() > end:
                    raise BrowseError("Trang web không phản hồi.") from None

    def _touch(self) -> None:
        if self._timer:
            self._timer.cancel()
        self._timer = threading.Timer(IDLE_SECONDS, self.close)
        self._timer.daemon = True
        self._timer.start()

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        if self._timer:
            self._timer.cancel()

        def stop():
            for step in (lambda: self._context.close(), lambda: self._playwright.stop()):
                try:
                    step()
                except Exception:
                    swallowed()
        self._pool.submit(stop)
        self._pool.shutdown(wait=False)

    # -- on the browser thread ---------------------------------------------
    def _start(self) -> None:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise BrowseError('Chưa cài Playwright: pip install -e ".[research-browser]" rồi playwright install chromium') from exc
        self._playwright = sync_playwright().start()
        self.profile.mkdir(parents=True, exist_ok=True)
        try:
            self._context = self._playwright.chromium.launch_persistent_context(
                str(self.profile), headless=self.headless, accept_downloads=False, locale="vi-VN", viewport=DESKTOP)
        except Exception as exc:
            text = str(exc).splitlines()[0][:200]
            raise BrowseError(f"Không mở được Chromium ({text}). Chạy: playwright install chromium") from exc
        self._context.set_default_timeout(8000)
        self._context.route("**/*", self._guard)
        self._page = self._context.pages[0] if self._context.pages else self._context.new_page()
        self._watch(self._page)
        self._context.on("page", self._new_tab)

    def _watch(self, page) -> None:
        page.on("dialog", self._dialog)
        page.on("download", lambda d: self.notes.append(f"Trang muốn tải file «{d.suggested_filename[:80]}»: đã chặn."))

    def _new_tab(self, page) -> None:
        self._watch(page)
        self._page = page

    def _dialog(self, dialog) -> None:
        self.notes.append(f"Hộp thoại của trang: «{dialog.message[:200]}»")
        if dialog.type == "alert" or self._approve_dialog and dialog.type == "confirm":
            dialog.accept()
        else:
            dialog.dismiss()

    def allowed(self, url: str) -> bool:
        if not url.startswith(("http://", "https://")):
            return url.startswith(("data:", "blob:", "about:"))
        if is_local(url):
            return self.allow_local
        host = urlparse(url).netloc
        if host not in self._hosts:
            try:
                check_url(url)
                self._hosts[host] = True
            except BrowseError:
                self._hosts[host] = False
        return self._hosts[host]

    def _guard(self, route) -> None:
        if self.allowed(route.request.url):
            route.continue_()
        else:
            route.abort()

    def _settle(self) -> None:
        self._page.wait_for_timeout(350)
        for state, limit in (("domcontentloaded", 10_000), ("networkidle", 2_500)):
            try:
                self._page.wait_for_load_state(state, timeout=limit)
            except Exception:                          # chatty pages never go idle: what loaded is enough
                swallowed()

    def _snapshot(self) -> dict:
        if self._page.is_closed():
            pages = [p for p in self._context.pages if not p.is_closed()]
            self._page = pages[-1] if pages else self._context.new_page()
        page = self._page.evaluate(_SNAPSHOT_JS, MAX_ELEMENTS)
        page["text"] = page["text"][:TEXT_CHARS]
        page["notes"], self.notes = self.notes, []
        return page

    def _goto(self, url: str) -> None:
        try:
            self._page.goto(url, wait_until="domcontentloaded", timeout=25_000)
        except Exception as exc:
            text = str(exc).splitlines()[0]
            if "ERR_ABORTED" not in text:              # a download or a redirect in the middle: the page shows what it is
                raise BrowseError(f"Không mở được {url}: {text[:200]}") from exc
        self._settle()

    def _find(self, number: int):
        found = self._page.locator(f'[data-hub-id="{int(number)}"]')
        if not found.count():
            raise BrowseError(f"không còn phần tử số {number} trên trang")
        return found.first

    def _act(self, do: str, number: int, text: str, approved: bool) -> None:
        page = self._page
        self._approve_dialog = approved
        try:
            if do == "click":
                element = self._find(number)
                try:
                    element.click(timeout=6000)
                except Exception:                      # covered by a sticky bar or an animation
                    swallowed()
                    element.scroll_into_view_if_needed(timeout=3000)
                    element.dispatch_event("click")
            elif do == "type":
                element = self._find(number)
                try:
                    element.fill(text, timeout=5000)
                except Exception:                      # date pickers and rich editors: like a person would
                    swallowed()
                    element.click(timeout=4000)
                    page.keyboard.press("Control+A")
                    page.keyboard.insert_text(text)
            elif do == "select":
                element = self._find(number)
                options = element.evaluate("e => [...(e.options || [])].map(o => o.text.replace(/\\s+/g, ' ').trim())")
                wanted = next((o for o in options if o.casefold() == text.casefold()),
                              next((o for o in options if text.casefold() in o.casefold()), None))
                if wanted is None:
                    raise BrowseError(f"không có lựa chọn «{text}»")
                element.select_option(index=options.index(wanted))
            elif do in {"check", "uncheck"}:
                element = self._find(number)
                try:
                    element.set_checked(do == "check", timeout=3000)
                except Exception:                      # role=radio divs, hidden inputs with a styled label
                    swallowed()
                    if element.evaluate("e => !!(e.labels && e.labels.length)"):
                        element.evaluate("e => e.labels[0].click()")
                    else:
                        element.click(timeout=4000)
            elif do == "press":
                if number:
                    self._find(number).press(KEYS[text.casefold()])
                else:
                    page.keyboard.press(KEYS[text.casefold()])
            elif do == "scroll":
                page.mouse.wheel(0, -900 if text.casefold() in {"up", "lên", "len"} else 900)
            elif do == "back":
                page.go_back(wait_until="domcontentloaded", timeout=15_000)
            elif do == "wait":
                page.wait_for_timeout(2000)
            self._settle()
        finally:
            self._approve_dialog = False

    def _shot(self) -> str:
        folder = _screens_dir()
        host = re.sub(r"[^a-z0-9]+", "-", (urlparse(self._page.url).netloc or "page").casefold()).strip("-")
        path = folder / f"web-{host}-{time.strftime('%Y%m%d-%H%M%S')}.png"
        self._page.screenshot(path=str(path))
        _keep_last(folder)
        return str(path)

    # -- used by the agent -------------------------------------------------
    def goto(self, url: str) -> None:
        url = normalize(url)
        if is_local(url) and not self.allow_local:
            raise BrowseError("Không mở địa chỉ trên máy này khi yêu cầu không nhắc tới nó.")
        if not is_local(url):
            check_url(url)
        self._run(self._goto, url)

    def look(self) -> dict:
        return self._run(self._snapshot)

    def act(self, do: str, number: int = 0, text: str = "", approved: bool = False) -> None:
        if do == "press" and text.casefold() not in KEYS:
            raise BrowseError(f"không hỗ trợ phím «{text}»")
        self._run(self._act, do, number, text, approved)

    def filled(self, number: int) -> list[list[str]]:
        return self._run(self._page_eval, _FILLED_JS, number)

    def _page_eval(self, script: str, arg):
        return self._page.evaluate(script, arg)

    def screenshot(self) -> str:
        return self._run(self._shot)


# --------------------------------------------------------------------------- the one open session
_lock = threading.Lock()
_current: Driver | None = None


def current() -> Driver | None:
    with _lock:
        return _current if _current and not _current.closed else None


def open_driver(headless: bool = True, allow_local: bool = False) -> Driver:
    """A fresh browser; the previous one is closed (the profile folder allows only one at a time)."""
    global _current
    close_driver()
    driver = Driver(headless, allow_local)
    with _lock:
        _current = driver
    return driver


def close_driver() -> None:
    global _current
    with _lock:
        old, _current = _current, None
    if old is not None:
        old.close()
        old._pool.shutdown(wait=True)                 # the profile is free only after Chromium has gone


def forget_logins() -> bool:
    """Delete the browser profile (cookies, sign-ins made in the visible window)."""
    import shutil
    close_driver()
    folder = data_dir() / "web-profile"
    if not folder.is_dir():
        return False
    shutil.rmtree(folder, ignore_errors=True)
    return True
