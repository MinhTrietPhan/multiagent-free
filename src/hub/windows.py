"""Which windows are open on this computer, and bringing one to the front (Windows only; elsewhere: nothing known).

A program in the background (the Telegram bot) may not take the foreground: Windows then only blinks the taskbar, and
"mở youtube" opens behind whatever is on the screen. ``show`` raises the window in the ways Windows does allow and then
looks whether it really is in front, so the hub never says "đã mở" about something nobody can see.
"""
from __future__ import annotations

import os
import time
from dataclasses import dataclass


@dataclass(frozen=True)
class Window:
    handle: int
    title: str
    pid: int
    program: str                # "chrome", "winword"…
    minimized: bool = False
    path: str = ""              # the program file


_FRAME = "applicationframehost"        # draws the frame of every program from the Microsoft Store; the program itself is inside
_HIDDEN = {"textinputhost", _FRAME, "shellexperiencehost", "searchhost", "startmenuexperiencehost", "systemsettings"}


def supported() -> bool:
    return os.name == "nt"


def _api():
    import ctypes
    from ctypes import wintypes
    user32, kernel32 = ctypes.WinDLL("user32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, *[ctypes.c_int] * 4, wintypes.UINT]
    for name in ("IsWindowVisible", "IsIconic", "SetForegroundWindow", "BringWindowToTop", "GetWindowTextLengthW", "IsWindow"):
        getattr(user32, name).argtypes = [wintypes.HWND]
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    return ctypes, wintypes, user32, kernel32


def _program_file(api, pid: int) -> str:
    ctypes, wintypes, _user32, kernel32 = api
    handle = kernel32.OpenProcess(0x1000, False, pid)              # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ""
    try:
        size, buffer = wintypes.DWORD(600), ctypes.create_unicode_buffer(600)
        found = kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size))
        return buffer.value if found else ""
    finally:
        kernel32.CloseHandle(handle)


def _name(path: str) -> str:
    return os.path.splitext(os.path.basename(path))[0].lower()


def _program(api, pid: int) -> str:
    return _name(_program_file(api, pid))


_inside: dict[int, int] = {}                                       # frame → pid of the program in it: a minimized one hides it


def _tenant(api, frame: int, host: int) -> int:
    """The process whose window sits in this frame of a Store program; 0 when nobody is in it."""
    ctypes, wintypes, user32, _kernel32 = api
    pids: list[int] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(child, _param):
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(child, ctypes.byref(pid))
        if pid.value and pid.value != host:
            pids.append(pid.value)
        return not pids

    user32.EnumChildWindows.argtypes = [wintypes.HWND, ctypes.c_void_p, wintypes.LPARAM]
    user32.EnumChildWindows(frame, ctypes.cast(each, ctypes.c_void_p), 0)
    if pids:
        _inside[frame] = pids[0]
    return pids[0] if pids else _inside.get(frame, 0)


def _cloaked(ctypes, handle) -> bool:
    """A store app that sleeps, or a window of another virtual desktop: "visible", but not on the screen."""
    value = ctypes.c_int(0)
    try:
        ctypes.windll.dwmapi.DwmGetWindowAttribute(ctypes.c_void_p(handle), 14, ctypes.byref(value), 4)
    except (AttributeError, OSError):
        return False
    return bool(value.value)


def open_windows() -> list[Window]:
    """Windows with a title, the front one first."""
    if not supported():
        return []
    api = ctypes, wintypes, user32, _kernel32 = _api()
    found: list[Window] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(handle, _param):
        length = user32.GetWindowTextLengthW(handle)
        if user32.IsWindowVisible(handle) and length and not _cloaked(ctypes, handle):
            text, pid = ctypes.create_unicode_buffer(length + 1), wintypes.DWORD()
            user32.GetWindowTextW(handle, text, length + 1)
            user32.GetWindowThreadProcessId(handle, ctypes.byref(pid))
            owner = pid.value
            path = _program_file(api, owner)
            if _name(path) == _FRAME and (tenant := _tenant(api, int(handle), owner)):
                owner, path = tenant, _program_file(api, tenant)
            if text.value.strip() and text.value != "Program Manager" and _name(path) not in _HIDDEN:
                found.append(Window(int(handle), text.value.strip(), owner, _name(path), bool(user32.IsIconic(handle)), path))
        return True

    user32.EnumWindows(each, 0)
    return found


def blocked_by(handle: int) -> int:
    """The dialog that keeps this window from being used; 0 when it can be used (or nothing is known)."""
    if not supported() or not handle:
        return 0
    _ctypes, wintypes, user32, _kernel32 = _api()
    user32.IsWindowEnabled.argtypes = [wintypes.HWND]
    user32.GetWindow.restype, user32.GetWindow.argtypes = wintypes.HWND, [wintypes.HWND, wintypes.UINT]
    if user32.IsWindowEnabled(handle):
        return 0
    dialog = int(user32.GetWindow(handle, 6) or 0)                 # GW_ENABLEDPOPUP
    return dialog if dialog != handle and user32.IsWindowVisible(dialog) else 0


def front() -> int:
    """Handle of the window in front; 0 when the screen is locked (or nothing can be known)."""
    if not supported():
        return 0
    return int(_api()[2].GetForegroundWindow() or 0)


def locked() -> bool:
    """The lock screen is on: windows open behind it and nobody sees them."""
    if not supported():
        return False
    ctypes, _wintypes, user32, _kernel32 = _api()
    user32.OpenInputDesktop.restype = ctypes.c_void_p
    desktop = user32.OpenInputDesktop(0, False, 0x0100)            # DESKTOP_SWITCHDESKTOP: refused on the secure desktop
    if not desktop:
        return True
    user32.CloseDesktop(ctypes.c_void_p(desktop))
    return False


def close(handle: int) -> None:
    """Ask the window to close, like its X button: a program with unsaved work still asks the user (WM_CLOSE)."""
    if supported() and handle:
        ctypes, wintypes, user32, _kernel32 = _api()
        user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.PostMessageW(handle, 0x0010, 0, 0)


def show(handle: int, maximize: bool = False) -> bool:
    """Put this window in front of everything; True when it really is there afterwards."""
    if not supported() or not handle:
        return False
    ctypes, _wintypes, user32, _kernel32 = _api()
    if not user32.IsWindow(handle):
        return False
    user32.mouse_event(1, 1, 0, 0, 0)                              # a nudge of one pixel and back: wakes a dark screen
    user32.mouse_event(1, -1 & 0xFFFFFFFF, 0, 0, 0)
    if user32.IsIconic(handle) or maximize:
        user32.ShowWindow(handle, 3 if maximize else 9)            # SW_MAXIMIZE / SW_RESTORE
    flags = 0x0001 | 0x0002 | 0x0040                               # keep size and place, show
    for _attempt in range(4):
        user32.SetWindowPos(handle, -1, 0, 0, 0, 0, flags)         # topmost, then not: allowed from the background
        user32.SetWindowPos(handle, -2, 0, 0, 0, 0, flags)
        if not user32.SetForegroundWindow(handle):
            user32.keybd_event(0x12, 0, 0, 0)                      # a tap of Alt gives this process the right to ask
            user32.SetForegroundWindow(handle)
            user32.keybd_event(0x12, 0, 2, 0)
        user32.BringWindowToTop(handle)
        time.sleep(0.12)
        if int(user32.GetForegroundWindow() or 0) == handle:
            return True
    return False


def wait_new(before: set[int], wanted, seconds: float = 6, listing=None) -> Window | None:
    """The window that answers ``wanted(window)``: a new one first, after some seconds an older one will do."""
    listing = listing or open_windows
    end = time.monotonic() + seconds
    while True:
        matches = [w for w in listing() if wanted(w)]
        fresh = next((w for w in matches if w.handle not in before), None)
        if fresh or time.monotonic() >= end:
            return fresh or next(iter(matches), None)
        if matches and time.monotonic() >= end - seconds / 2:
            return matches[0]
        time.sleep(0.25)


# --------------------------------------------------------------------------- keys for one window
_KEYS = {"ctrl": 0x11, "enter": 0x0D, "esc": 0x1B, "delete": 0x2E, "shift": 0x10, "space": 0x20, "tab": 0x09, "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28, ",": 0xBC, ".": 0xBE, **{c: ord(c.upper()) for c in "cfklntw"}, "f11": 0x7A}


def covers_screen(handle: int) -> bool:
    """The window covers its whole monitor, the taskbar too: full screen (a maximized window does not)."""
    if not supported() or not handle:
        return False
    ctypes, wintypes, user32, _kernel32 = _api()

    class Monitor(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("all", wintypes.RECT), ("work", wintypes.RECT), ("flags", wintypes.DWORD)]
    rect, monitor = wintypes.RECT(), Monitor()
    monitor.size = ctypes.sizeof(Monitor)
    user32.MonitorFromWindow.restype = wintypes.HANDLE
    user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
    user32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.c_void_p]
    if not user32.GetWindowRect(handle, ctypes.byref(rect)) or not user32.GetMonitorInfoW(user32.MonitorFromWindow(handle, 2), ctypes.byref(monitor)):
        return False
    full = monitor.all
    return (rect.left, rect.top, rect.right, rect.bottom) == (full.left, full.top, full.right, full.bottom)


def press(handle: int, *keys: str) -> bool:
    """Press these keys together ("ctrl", "l"). False, and nothing is pressed, unless this window is in front right now."""
    if not handle or front() != handle:
        return False
    user32, codes = _api()[2], [_KEYS[k] for k in keys]
    for code in codes:
        user32.keybd_event(code, 0, 0, 0)
    for code in reversed(codes):
        user32.keybd_event(code, 0, 2, 0)
    time.sleep(0.05)
    return True


def write(handle: int, text: str) -> bool:
    """Type text as characters, not keys, so a Vietnamese keyboard (Unikey) does not change it. Only into the window in front."""
    if not handle or front() != handle:
        return False
    ctypes, wintypes, user32, _kernel32 = _api()

    class Key(ctypes.Structure):
        _fields_ = [("code", wintypes.WORD), ("scan", wintypes.WORD), ("flags", wintypes.DWORD), ("time", wintypes.DWORD), ("extra", ctypes.c_size_t)]

    class Input(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("key", Key), ("_pad", ctypes.c_byte * 8)]           # as long as the mouse variant
    raw = text.encode("utf-16-le")                                          # an emoji is two of these
    units = [int.from_bytes(raw[n:n + 2], "little") for n in range(0, len(raw), 2)]
    events = [Input(1, Key(0, unit, 0x0004 | up, 0, 0)) for unit in units for up in (0, 2)]             # KEYEVENTF_UNICODE, then key up
    sent = user32.SendInput(len(events), (Input * len(events))(*events), ctypes.sizeof(Input))
    time.sleep(0.1)
    return sent == len(events)


# --------------------------------------------------------------------------- the mouse, for windows whose buttons cannot be read
_ours = 0                                                          # when Windows saw our own last click or key


def _last_input() -> int:
    import ctypes
    from ctypes import wintypes

    class Last(ctypes.Structure):
        _fields_ = [("size", wintypes.UINT), ("tick", wintypes.DWORD)]
    last = Last(8, 0)
    ctypes.windll.user32.GetLastInputInfo(ctypes.byref(last))
    return last.tick


def person_active(seconds: float = 2) -> bool:
    """Somebody uses the mouse or the keyboard right now (what the hub itself pressed does not count)."""
    if not supported():
        return False
    import ctypes
    last = _last_input()
    return last != _ours and (ctypes.windll.kernel32.GetTickCount() - last) & 0xFFFFFFFF < seconds * 1000


def mark_input() -> None:
    """What was pressed until now was the hub."""
    global _ours
    if supported():
        time.sleep(0.03)
        _ours = _last_input()


class _RealPixels:
    """Sizes and places in real pixels, also on a screen with 125% or 150%."""

    def __init__(self, ctypes, user32):
        self.set = user32.SetThreadDpiAwarenessContext
        self.set.restype, self.set.argtypes = ctypes.c_void_p, [ctypes.c_void_p]

    def __enter__(self):
        self.before = self.set(-4)                                 # PER_MONITOR_AWARE_V2

    def __exit__(self, *_error):
        self.set(self.before)


def _spot(handle: int, x: float, y: float):
    """The point (0–1 of the width and height) of this window on the screen; None when another window is there."""
    ctypes, wintypes, user32, _kernel32 = _api()
    rect = wintypes.RECT()
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.c_void_p]
    user32.WindowFromPoint.restype, user32.WindowFromPoint.argtypes = wintypes.HWND, [wintypes.POINT]
    user32.GetAncestor.restype, user32.GetAncestor.argtypes = wintypes.HWND, [wintypes.HWND, wintypes.UINT]
    if not user32.GetWindowRect(handle, ctypes.byref(rect)):
        return None
    point = wintypes.POINT(round(rect.left + x * (rect.right - rect.left)), round(rect.top + y * (rect.bottom - rect.top)))
    under = user32.WindowFromPoint(point)
    return point if under and int(user32.GetAncestor(under, 2) or 0) == handle else None


def click(handle: int, x: float, y: float, twice: bool = False) -> bool:
    """Click this point of the window in front, then put the mouse back. False, and nothing is clicked, when the window is not in
    front or something else covers that point."""
    if not handle or front() != handle:
        return False
    ctypes, wintypes, user32, _kernel32 = _api()
    with _RealPixels(ctypes, user32):
        point, old = _spot(handle, x, y), wintypes.POINT()
        if point is None:
            return False
        user32.GetCursorPos(ctypes.byref(old))
        user32.SetCursorPos(point.x, point.y)
        time.sleep(0.12)                                           # many programs light a button up before it can be pressed
        for _time in range(2 if twice else 1):
            user32.mouse_event(0x0002, 0, 0, 0, 0)
            time.sleep(0.05)
            user32.mouse_event(0x0004, 0, 0, 0, 0)
            time.sleep(0.06)
        time.sleep(0.1)
        user32.SetCursorPos(old.x, old.y)
    return True


def wheel(handle: int, up: bool) -> bool:
    """Turn the wheel over the middle of the window in front."""
    if not handle or front() != handle:
        return False
    ctypes, wintypes, user32, _kernel32 = _api()
    with _RealPixels(ctypes, user32):
        point, old = _spot(handle, 0.5, 0.5), wintypes.POINT()
        if point is None:
            return False
        user32.GetCursorPos(ctypes.byref(old))
        user32.SetCursorPos(point.x, point.y)
        user32.mouse_event(0x0800, 0, 0, (600 if up else -600) & 0xFFFFFFFF, 0)
        time.sleep(0.15)
        user32.SetCursorPos(old.x, old.y)
    return True


# --------------------------------------------------------------------------- looking into a window (the /pc agent)
def unfold(handle: int) -> bool:
    """Bring a minimized window back behind the others, without taking the keyboard from whoever is typing."""
    if not supported() or not handle:
        return False
    _ctypes, _wintypes, user32, _kernel32 = _api()
    if user32.IsIconic(handle):
        user32.ShowWindow(handle, 4)                               # SW_SHOWNOACTIVATE
        user32.SetWindowPos(handle, 1, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)     # to the bottom, keep size and place, not active
        time.sleep(0.5)
    return True


def picture(handle: int) -> str:
    """Path of a picture of one window, also when others cover it; '' when it cannot be taken."""
    if not supported() or not handle:
        return ""
    try:
        from PIL import Image
    except ImportError:
        return ""
    ctypes, wintypes, user32, _kernel32 = _api()
    with _RealPixels(ctypes, user32):
        return _picture(handle, Image, ctypes, wintypes, user32)


def _picture(handle: int, Image, ctypes, wintypes, user32) -> str:
    gdi = ctypes.WinDLL("gdi32")
    for name in ("CreateCompatibleDC", "CreateCompatibleBitmap", "SelectObject"):
        getattr(gdi, name).restype = wintypes.HANDLE
    gdi.CreateCompatibleDC.argtypes = gdi.DeleteDC.argtypes = gdi.DeleteObject.argtypes = [wintypes.HANDLE]
    gdi.CreateCompatibleBitmap.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_int]
    gdi.SelectObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    gdi.GetDIBits.argtypes = [wintypes.HANDLE, wintypes.HANDLE, wintypes.UINT, wintypes.UINT, ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]
    user32.GetWindowDC.restype = wintypes.HANDLE
    user32.GetWindowDC.argtypes = [wintypes.HWND]
    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HANDLE]
    user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HANDLE, wintypes.UINT]
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.c_void_p]
    rect = wintypes.RECT()
    if not user32.GetWindowRect(handle, ctypes.byref(rect)):
        return ""
    width, height = rect.right - rect.left, rect.bottom - rect.top
    if width < 20 or height < 20:
        return ""
    screen = user32.GetWindowDC(handle)
    memory = gdi.CreateCompatibleDC(screen)
    bitmap = gdi.CreateCompatibleBitmap(screen, width, height)
    old = gdi.SelectObject(memory, bitmap)
    try:
        drawn = user32.PrintWindow(handle, memory, 2)              # PW_RENDERFULLCONTENT: also web pages inside programs
        gdi.SelectObject(memory, old)
        head = (ctypes.c_uint32 * 10)(40, width, -height & 0xFFFFFFFF, 1 | 32 << 16)        # BITMAPINFOHEADER, top row first
        pixels = ctypes.create_string_buffer(width * height * 4)
        if not drawn or not gdi.GetDIBits(memory, bitmap, 0, height, pixels, head, 0):
            return ""
    finally:
        gdi.DeleteObject(bitmap)
        gdi.DeleteDC(memory)
        user32.ReleaseDC(handle, screen)
    image = Image.frombuffer("RGB", (width, height), pixels, "raw", "BGRX", 0, 1)
    if not any(high - low for low, high in image.resize((64, 64)).getextrema()):
        return ""                                                  # one flat colour: the program did not draw itself
    from .agents.browse.page import _keep_last, _screens_dir
    folder = _screens_dir()
    path = folder / f"window-{time.strftime('%Y%m%d-%H%M%S')}-{time.time_ns() // 1_000_000 % 1000:03d}.png"
    image.save(path)
    _keep_last(folder)
    return str(path)
