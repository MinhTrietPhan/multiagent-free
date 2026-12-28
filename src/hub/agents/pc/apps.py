"""Which program a request is about: an open window, or an installed program to start."""
from __future__ import annotations

import re
import unicodedata

from ... import desktop, pc, window_control, windows
from ...schedules import fold
from .driver import PcError
from .policy import refuse

START_SECONDS = 30


def _named(name: str, window) -> bool:
    """The window belongs to the program called ``name``: not a page or a document that only mentions it."""
    wanted, title = fold(name).strip(), fold(window.title).strip()
    return title == wanted or re.search(rf"[-–—|]\s*{re.escape(wanted)}$", title) is not None or window_control._is_program(wanted, window.program)


def open_window(name: str):
    """The front window of this program, or None. One that may not be driven is left to the caller."""
    return next((w for w in windows.open_windows() if _named(name, w)), None)


def _own(app: dict, window) -> bool:
    """The window belongs to this installed program, whatever its title says ("OBS 32.1.2 - Profile…", "Máy tính")."""
    if package := re.fullmatch(r"([\w.-]+)_\w{13}![\w.]+", app["id"]):                       # from the Microsoft Store
        return f"\\{package[1].casefold()}_" in window.path.casefold()
    return bool(program := _program(app)) and app["id"].casefold().endswith(".exe") and program.casefold() == window.program


def _program(app: dict) -> str:
    return re.sub(r"\.exe$", "", re.split(r"[\\/]", app["id"])[-1], flags=re.IGNORECASE)


def installed(name: str) -> dict | None:
    for refresh in (False, True):                        # installed since the list was read
        found = desktop.match_apps(name, desktop.installed_apps(refresh=refresh))
        if found and found[0][0] >= 80:
            return found[0][1]
    return None


def known(name: str) -> bool:
    if not windows.supported() or len(fold(name)) < 3:
        return False
    if open_window(name):
        return True
    found = desktop.match_apps(name, desktop.installed_apps())
    return bool(found) and found[0][0] >= 80


def reach(name: str) -> dict:
    """{"app", "handle", "pid", "known"} of the program, started when it is not open."""
    if not pc.enabled():
        raise PcError("Điều khiển máy đang tắt (HUB_PC=0 trong .env).")
    if not windows.supported():
        raise PcError("Điều khiển ứng dụng mới hỗ trợ Windows.")
    window = open_window(name)
    if window is None:
        app = installed(name)
        if app is None:
            raise PcError(f"Không thấy ứng dụng «{name}» đang mở hay đã cài trên máy. Xem cửa sổ đang mở: /status")
        if why := refuse(_program(app)):
            raise PcError(why)
        window = next((w for w in windows.open_windows() if _own(app, w)), None)
    if window is None:
        before = {w.handle for w in windows.open_windows()}
        if error := desktop.launch(app):
            raise PcError(error)
        window = windows.wait_new(before, lambda w: w.handle not in before and (_own(app, w) or _named(app["name"], w) or _named(name, w)), START_SECONDS)
        if window is None:                               # started by another program (a launcher): its name must still say so
            window = next((w for w in windows.open_windows() if w.handle not in before and desktop._same_app(app["name"], w)), None)
        if window is None:
            raise PcError(f"Đã gọi mở {app['name']} nhưng sau {START_SECONDS} giây chưa thấy cửa sổ của nó.")
    if why := refuse(window.program):
        raise PcError(why)
    return {"app": name, "handle": window.handle, "pid": window.pid,
            "known": [w.handle for w in windows.open_windows() if w.pid == window.pid]}


_IN = re.compile(r"(?:(?:hay|giup toi|giup minh|ban|lam on) )*(?:mo|vao|dung|su dung|trong|tren|o|qua)(?: (?:giup|cho)(?: (?:toi|minh))?)? (?:app |ung dung |phan mem )?"
                 r"(?P<app>[^,:]{3,40}?)(?:\s*[,:]\s*(?:roi |va )?| (?:roi|va|de|sau do|xong) )(?P<task>.{4,})")
_MESSAGE = re.compile(r"^(?:(?:hay|giup toi|giup minh|ban|lam on|nho) )*(?:gui|nhan|soan|viet)\b(?=.*\b(?:cho|toi)\b)(?: \w+){0,8}? (?P<app>zalo|messenger|viber|skype|teams|whatsapp)\b")
_ASKING = re.compile(r"\?|\b(?:lam sao|lam the nao|the nao|cach (?:nao|de|lam)|tai sao|vi sao|la gi|huong dan)\b")


def split(text: str) -> tuple[str, str] | None:
    """"vào PMT Studio tạo video …" → ("PMT Studio", "tạo video …") when there is such a program."""
    plain = unicodedata.normalize("NFC", " ".join((text or "").split()))
    folded = fold(plain)
    if len(folded) != len(plain) or _ASKING.search(folded):
        return None
    if (found := _MESSAGE.search(folded)) and known(plain[slice(*found.span("app"))]):
        return plain[slice(*found.span("app"))], plain                         # "gửi tin nhắn zalo cho mẹ …": the program asks before it sends
    if found := _IN.fullmatch(folded):
        name = plain[slice(*found.span("app"))].strip()
        if known(name):
            return name, plain[slice(*found.span("task"))].strip()
    start = re.match(r"(?:(?:hay|giup toi|giup minh|ban|lam on) )*(?:mo|vao|dung|su dung|trong|tren)(?: (?:giup|cho)(?: (?:toi|minh))?)? (?:app |ung dung |phan mem )?", folded)
    return leading(plain[start.end():]) if start else None


def leading(text: str) -> tuple[str, str] | None:
    """"pmt studio tạo video …": the longest beginning that names a program, then the task."""
    words = text.split()
    for size in range(min(4, len(words) - 2), 0, -1):
        name = " ".join(words[:size]).strip(" :,.")
        if known(name):
            return name, " ".join(words[size:])
    return None
