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


_HIDDEN = {"textinputhost", "applicationframehost", "shellexperiencehost", "searchhost", "startmenuexperiencehost", "systemsettings"}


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


def _program(api, pid: int) -> str:
    ctypes, wintypes, _user32, kernel32 = api
    handle = kernel32.OpenProcess(0x1000, False, pid)              # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ""
    try:
        size, buffer = wintypes.DWORD(600), ctypes.create_unicode_buffer(600)
        found = kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size))
        return os.path.splitext(os.path.basename(buffer.value))[0].lower() if found else ""
    finally:
        kernel32.CloseHandle(handle)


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
            program = _program(api, pid.value)
            if text.value.strip() and text.value != "Program Manager" and program not in _HIDDEN:
                found.append(Window(int(handle), text.value.strip(), pid.value, program, bool(user32.IsIconic(handle))))
        return True

    user32.EnumWindows(each, 0)
    return found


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
