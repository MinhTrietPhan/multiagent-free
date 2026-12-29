"""The user's own browser, with the keys a person would use (0 requests, Windows only): a new tab, words in its address bar,
any page over the whole screen.

    "mở tab mới" · "bật full màn netflix" · "thoát full màn netflix" · /tab mới | <chữ> · /tab full <trang>

F11 is the browser's own key, so it works on every site; YouTube's player has its own (hub.playing). Keys are only sent while
that browser window is in front. What is typed stays in the address bar: Enter is the user's.
"""
from __future__ import annotations

import base64
import re
import time

from . import pc, windows
from .schedules import fold

_BLANK = re.compile(r"^(?:new tab|the moi|tab moi|about:blank|untitled)(?: [-–—] |$)")
NEW_TAB = {"about:blank", "tab moi", "new tab", "the moi", "mot tab moi", "chrome://newtab", "chrome://newtab/"}
_FULL = r"(?:full(?: ?screen)?|toan|day|kin)(?: man(?: hinh)?)?"
_LEAD = r"(?:(?:hay|ban|giup toi|lam on) )*"
_END = r"(?: (?:len|di|cho toi|giup toi|luon|nhe|nha))*"
_ON = (re.compile(rf"{_LEAD}(?:(?:mo|bat|cho|de|phong|xem|chuyen)(?: (?:to|che do))* )?{_FULL} (?:cho |cua |trang |tab |web )*(?P<page>.+?){_END}"),
       re.compile(rf"{_LEAD}(?:mo|bat|cho|vao|phong|xem|chuyen)(?: to| trang| tab)* (?P<page>.+?) (?:che do |ra |len |sang )*{_FULL}{_END}"))
_OFF = re.compile(rf"{_LEAD}(?:thoat|tat|bo|huy)(?: khoi| che do)* {_FULL} (?:cho |cua |trang |tab |web )*(?P<page>.+?){_END}")
_THIS = {"trang", "trang do", "trang nay", "trang web", "trang web nay", "trang web do", "web", "tab", "tab do", "tab nay", "trinh duyet", "chrome", "do", "nay"}


def _reply(text: str, ok: bool = True, buttons=()):
    from .quick import Reply
    return Reply(text, ok=ok, buttons=list(buttons))


def _browsers() -> list[windows.Window]:
    from .opener import BROWSERS
    return [w for w in windows.open_windows() if w.program in BROWSERS and w.title != "Google Chrome"]      # that one asks which profile to use


def _wait(check, seconds: float):
    end = time.monotonic() + seconds
    while not (found := check()) and time.monotonic() < end:
        time.sleep(0.2)
    return found


def _title(handle: int) -> str:
    return next((w.title for w in windows.open_windows() if w.handle == handle), "")


def _stopped() -> str:
    return _reply("🔒 Máy đang khoá màn hình nên tôi chưa làm được." if windows.locked() else "⚠️ Chưa đưa được trình duyệt lên trước nên tôi không nhấn phím.", ok=False)


def _ready() -> str:
    if not pc.enabled():
        return "Điều khiển máy đang tắt (HUB_PC=0 trong .env)."
    return "" if windows.supported() else "Điều khiển trình duyệt trên máy mới hỗ trợ Windows."


def new(text: str = "", full: bool = False) -> str:
    """A new tab in the browser that is open (else the browser is started), with ``text`` in its address bar."""
    if problem := _ready():
        return _reply(problem, ok=False)
    window = next(iter(_browsers()), None)
    if window is None:
        from . import chrome
        if not chrome.available():
            return _reply("Chưa có trình duyệt nào đang mở, và máy không có Chrome để tôi mở.", ok=False)
        chrome._launch("about:blank")                        # a page to open: without one Chrome may ask for a profile
        window = _wait(lambda: next(iter(_browsers()), None), 15)
        if window is None:
            return _reply("Đã gọi mở Chrome nhưng sau 15 giây chưa thấy cửa sổ của nó.", ok=False)
    if not windows.show(window.handle):
        return _stopped()
    if not _BLANK.match(fold(_title(window.handle))):
        if not windows.press(window.handle, "ctrl", "t"):
            return _stopped()
        if not _wait(lambda: _BLANK.match(fold(_title(window.handle))), 4):
            return _reply("⚠️ Đã nhấn mở tab mới nhưng chưa thấy tab trống nên tôi dừng, chưa gõ gì.", ok=False)
    line = " ".join(text.split())
    if line and not (windows.press(window.handle, "ctrl", "l") and windows.write(window.handle, line) and windows.press(window.handle, "delete")):
        return _stopped()                                    # delete: the browser's own completion of what was typed
    # F11 hides the address bar, and with it the words that were just typed: then the window is only made as big as it goes
    filled = full and (windows.show(window.handle, maximize=True) if line else _fill(window.handle, True))
    said = "🌐 Đã mở tab mới" + (f" và gõ «{line[:150]}» vào thanh địa chỉ, chưa bấm tìm" if line else "") + ((", cửa sổ đã phóng to." if line else ", đang toàn màn hình.") if filled else ".")
    search = f"/open {line}"
    return _reply(said + ("" if filled or not full else "\n⚠️ Chưa phóng ra toàn màn hình được."), ok=bool(filled) or not full,
                  buttons=[[("🔎 Tìm chữ này", search)]] if line and len(f"q|{search}".encode()) <= 64 else [])


def _fill(handle: int, on: bool) -> bool:
    if windows.covers_screen(handle) is on:
        return True
    return windows.press(handle, "f11") and bool(_wait(lambda: windows.covers_screen(handle) is on, 4))


# The tab may be behind another one of the same window: its name is only in the tab strip.
_PICK = r"""
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
$want = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('__NAME__'))
$A = [System.Windows.Automation.AutomationElement]
$c = New-Object System.Windows.Automation.PropertyCondition $A::ControlTypeProperty, ([System.Windows.Automation.ControlType]::TabItem)
foreach ($h in '__HANDLES__'.Split(',')) {
  foreach ($t in $A::FromHandle([IntPtr][int64]$h).FindAll('Descendants', $c)) {
    if ($t.Current.ClassName -like '*Tab*' -and $t.Current.Name -match ('(?i)(^|\W)' + [regex]::Escape($want) + '(\W|$)')) {
      $p = $null
      if ($t.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$p)) { $p.Select(); Write-Output "tab $h"; exit }
    }
  }
}
"""


def _pick(name: str, shown: list[windows.Window]) -> int:
    """The window whose tab with this name was brought up; 0 when no tab has it."""
    if not shown:
        return 0
    code, out = pc.powershell(_PICK.replace("__NAME__", base64.b64encode(name.encode()).decode()).replace("__HANDLES__", ",".join(str(w.handle) for w in shown)))
    found = re.search(r"^tab (\d+)$", out, re.MULTILINE) if code == 0 else None
    return int(found[1]) if found else 0


def full(page: str, on: bool = True) -> str:
    """This page over the whole screen: the tab that shows it, else the page is opened first."""
    from .opener import open_in_front, resolve, sites
    if problem := _ready():
        return _reply(problem, ok=False)
    name, shown = " ".join(fold(page).split()), _browsers()
    if name in _THIS or not name:
        window, label = next(iter(shown), None), "trang đang mở"
    else:
        label = page.strip()
        window = next((w for w in shown if re.search(rf"\b{re.escape(name)}\b", fold(w.title))), None)
        if window is None and (handle := _pick(label, shown)):
            window = next(w for w in shown if w.handle == handle)
    if window is None:
        if name in _THIS or not name or not on or name not in sites():
            return _reply(f"Không thấy trang «{page.strip() or 'nào'}» đang mở trong trình duyệt.", ok=False)
        opened = open_in_front(resolve(name)[0], label)
        if not getattr(opened, "ok", True):
            return opened
        window = _wait(lambda: next((w for w in _browsers() if re.search(rf"\b{re.escape(name)}\b", fold(w.title))), None), 12)
        if window is None:
            return _reply(f"🌐 Đã mở {label} nhưng trang chưa hiện xong nên tôi chưa phóng ra toàn màn hình.", ok=False)
    if not windows.show(window.handle):
        return _stopped()
    if not _fill(window.handle, on):
        return _reply(f"⚠️ Đã nhấn F11 nhưng {label} chưa {'ra' if on else 'thoát'} toàn màn hình.", ok=False)
    return _reply(f"🖥 {label[:1].upper() + label[1:]} đang toàn màn hình." if on else f"🖥 Đã thoát toàn màn hình của {label}.",
                  buttons=[[("↩ Thoát toàn màn hình", "/tab thoát")]] if on else ())


def command(arg: str, _ctx) -> str:
    """/tab mới | <chữ> · /tab full [trang] · /tab thoát"""
    head, _bar, text = (arg or "").strip().partition("|")
    folded = " ".join(fold(head).split())
    if folded in {"moi", "new"}:
        return new(text.strip())
    if found := re.fullmatch(r"(full|thoat)(?: (.+))?", folded):
        said = " ".join(head.split()[1:])
        return full(said, on=found[1] == "full")
    return "Dùng: `/tab mới`, `/tab mới | <chữ>`, `/tab full netflix`, `/tab full` (trang đang mở), `/tab thoát`."


def natural(text: str) -> str | None:
    """Full screen of a page of the browser. YouTube, "video" and programs belong to others."""
    from .opener import _YOUTUBE, sites
    folded = " ".join(fold(text).split()).strip(" .!")
    if "?" in text or len(folded) > 60 or _YOUTUBE.search(folded) or folded.startswith("/"):
        return None
    for pattern, on in ((_OFF, False), (_ON[0], True), (_ON[1], True)):
        if (found := pattern.fullmatch(folded)) and ((page := found["page"].strip()) in _THIS - {"do", "nay"} or page in sites()
                                                       or page in {"do", "nay"} and re.search(r"\b(?:trang|tab|web) (?:do|nay)\b", folded)):
            return full(page, on)
    return None
