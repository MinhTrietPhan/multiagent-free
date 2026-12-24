"""What the hub can read and change on this Windows computer besides windows, speakers and power: brightness, microphone,
the sound of one program, dark mode, Bluetooth, clipboard, recycle bin, window places, busy programs, network.

Only the acts; the sentences and the replies are in ``controls.py``. Every function that changes something calls ``act``
first: an audit event that the tests and the evaluation stop (``evals/fake_pc.py``), so nothing here can touch a real
computer from there. Text of the user never becomes part of a script.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import sys
import threading
import time
from pathlib import Path

from . import pc, windows
from .speakers import _PREFIX, _Com
from .speakers import listing as speakers

_WIN = sys.platform == "win32"


class MachineError(RuntimeError):
    """The computer cannot do this; the text is for the user."""


def act(what: str) -> None:
    sys.audit("hub.act", what)


def supported() -> bool:
    return _WIN


def _json(script: str, timeout: float = 25):
    code, out = pc.powershell(script, timeout=timeout)
    if code:
        raise MachineError(out.strip().splitlines()[0][:200] if out.strip() else "Windows không trả lời")
    try:
        return json.loads(out) if out.strip() else None
    except ValueError:
        raise MachineError("Windows trả lời không đọc được") from None


# --------------------------------------------------------------------------- brightness
_WMI_READ = "@(Get-CimInstance -Namespace root/wmi -ClassName WmiMonitorBrightness -ErrorAction SilentlyContinue | % { [int]$_.CurrentBrightness }) | ConvertTo-Json -Compress"
_WMI_SET = ("Get-CimInstance -Namespace root/wmi -ClassName WmiMonitorBrightnessMethods -ErrorAction Stop | "
            "Invoke-CimMethod -MethodName WmiSetBrightness -Arguments @{{Timeout=[uint32]1;Brightness=[byte]{0}}} | Out-Null; '1'")


@contextlib.contextmanager
def _monitors():
    """(ctypes, dxva2, handles of the monitors that take commands over their cable (DDC/CI))."""
    import ctypes
    from ctypes import wintypes
    user32, dxva2 = ctypes.WinDLL("user32"), ctypes.WinDLL("dxva2")

    class Physical(ctypes.Structure):
        _fields_ = [("handle", wintypes.HANDLE), ("name", ctypes.c_wchar * 128)]
    logical: list[int] = []
    seen = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HANDLE, wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)
    keep = seen(lambda monitor, *_rest: logical.append(monitor) or True)
    user32.EnumDisplayMonitors(None, None, keep, 0)
    handles = []
    for monitor in logical:
        count = wintypes.DWORD()
        if dxva2.GetNumberOfPhysicalMonitorsFromHMONITOR(wintypes.HANDLE(monitor), ctypes.byref(count)) and count.value:
            found = (Physical * count.value)()
            if dxva2.GetPhysicalMonitorsFromHMONITOR(wintypes.HANDLE(monitor), count, found):
                handles += [wintypes.HANDLE(p.handle) for p in found]
    try:
        yield ctypes, dxva2, handles
    finally:
        for handle in handles:
            dxva2.DestroyPhysicalMonitor(handle)


def _ddc(ctypes, dxva2, handle) -> tuple[int, int, int] | None:
    low, now, high = (ctypes.c_ulong() for _ in range(3))
    for wait in (0, 0.15, 0.4):                                 # right after a change a monitor may not answer yet
        time.sleep(wait)
        if dxva2.GetMonitorBrightness(handle, ctypes.byref(low), ctypes.byref(now), ctypes.byref(high)) and high.value > low.value:
            return low.value, now.value, high.value
    return None


def brightness() -> list[int]:
    """Percent of every screen that tells it: the laptop's own (WMI), monitors that answer over the cable."""
    found = _json(_WMI_READ)
    levels = [int(n) for n in (found if isinstance(found, list) else [found] if found is not None else [])]
    with _monitors() as (ctypes, dxva2, handles):
        for handle in handles:
            if row := _ddc(ctypes, dxva2, handle):
                levels.append(round((row[1] - row[0]) * 100 / (row[2] - row[0])))
    return levels


def set_brightness(percent: int, by: bool = False) -> None:
    """Every screen to ``percent``; with ``by`` each one that much brighter or darker than it is (two screens are seldom equal)."""
    act(f"brightness {percent}")

    def goal(now: int) -> int:
        return max(5 if by else 0, min(100, now + int(percent) if by else int(percent)))
    own = _json(_WMI_READ) if by else None
    own = own[0] if isinstance(own, list) and own else own if isinstance(own, int) else None
    done = (own is not None or not by) and pc.powershell(_WMI_SET.format(goal(own or 0)))[1].strip().endswith("1")
    with _monitors() as (ctypes, dxva2, handles):
        for handle in handles:
            if row := _ddc(ctypes, dxva2, handle):
                done = bool(dxva2.SetMonitorBrightness(handle, row[0] + round((row[2] - row[0]) * goal(round((row[1] - row[0]) * 100 / (row[2] - row[0]))) / 100))) or done
    if not done:
        raise MachineError("màn hình này không cho máy tính chỉnh độ sáng, bạn chỉnh bằng nút trên màn hình")


# --------------------------------------------------------------------------- microphone, the sound of one program
_ENUMERATOR = ("{BCDE0395-E52F-467C-8E3D-C4579291692E}", "{A95664D2-9614-4F35-A746-DE8DB63617E6}")
_ENDPOINT_VOLUME, _SESSIONS = "{5CDF2C82-841E-4546-9722-0CF74078229A}", "{77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F}"
_SESSION, _SIMPLE_VOLUME = "{BFB7FF88-7239-4FC9-8FA2-07C950BE9C6D}", "{87CE5498-68D6-44E5-9215-6DA47EF883D8}"


class _Held:
    """COM objects of one visit, given back in reverse order."""

    def __init__(self):
        self.com, self.objects = _Com(*_ENUMERATOR), []
        self.c = self.com.c

    def get(self, place: int, types: tuple, *args, at=None):
        made = self.c.c_void_p()
        self.com.call(place, (*types, self.c.c_void_p), *args, self.c.byref(made), at=at)
        self.objects.append(made)
        return made

    def activate(self, device, iid: str):
        return self.get(3, (self.c.c_void_p, self.c.c_int, self.c.c_void_p), self.com.guid(iid), 23, None, at=device)

    def also(self, thing, iid: str):
        return self.get(0, (self.c.c_void_p,), self.com.guid(iid), at=thing)

    def close(self) -> None:
        for thing in reversed(self.objects):
            self.com.release(thing)
        self.com.close()


@contextlib.contextmanager
def _audio():
    try:
        held = _Held()
    except OSError as exc:
        raise MachineError(f"không mở được âm thanh của Windows: {exc}") from None
    try:
        yield held
    except OSError as exc:
        raise MachineError(str(exc)) from None
    finally:
        held.close()


def mic_muted(change: bool | None = None) -> bool:
    """Whether the microphones programs listen to are off; ``change`` switches them first."""
    if change is not None:
        act(f"mic {'off' if change else 'on'}")
    with _audio() as held:
        c, states = held.c, []
        for role in (0, 2):                                        # recording, and calls: often two different ones
            try:
                volume = held.activate(held.get(4, (c.c_int, c.c_int), 1, role), _ENDPOINT_VOLUME)
            except OSError:
                continue
            if change is not None:
                held.com.call(14, (c.c_int, c.c_void_p), int(change), None, at=volume)
            muted = c.c_int()
            held.com.call(15, (c.c_void_p,), c.byref(muted), at=volume)
            states.append(bool(muted.value))
        if not states:
            raise MachineError("máy không có micro nào đang kết nối")
        return all(states)


def app_sounds(program: str = "", percent: int | None = None, muted: bool | None = None) -> dict[str, tuple[int, bool]]:
    """{program: (percent, muted)} of every program that has sound now; with ``program``, change that one first."""
    if program and (percent is not None or muted is not None):
        act(f"sound {program} {'' if percent is None else percent}{'' if muted is None else ' off' if muted else ' on'}")
    api, found = windows._api(), {}
    with _audio() as held:
        c = held.c
        for speaker in speakers():
            if not speaker.connected:
                continue
            device = held.get(5, (c.c_wchar_p,), _PREFIX + speaker.id)
            sessions, count = held.get(5, (), at=held.activate(device, _SESSIONS)), c.c_int()
            held.com.call(3, (c.c_void_p,), c.byref(count), at=sessions)
            for index in range(count.value):
                try:
                    session = held.get(4, (c.c_int,), index, at=sessions)
                    owner = c.c_ulong()
                    held.com.call(14, (c.c_void_p,), c.byref(owner), at=held.also(session, _SESSION))
                    name = windows._program(api, owner.value) if owner.value else ""
                    if not name:
                        continue
                    volume = held.also(session, _SIMPLE_VOLUME)
                    if name == program and percent is not None:
                        held.com.call(3, (c.c_float, c.c_void_p), percent / 100, None, at=volume)
                    if name == program and muted is not None:
                        held.com.call(5, (c.c_int, c.c_void_p), int(muted), None, at=volume)
                    level, off = c.c_float(), c.c_int()
                    held.com.call(4, (c.c_void_p,), c.byref(level), at=volume)
                    held.com.call(6, (c.c_void_p,), c.byref(off), at=volume)
                except OSError:                                    # the program closed in between
                    continue
                before = found.get(name)
                now = (round(level.value * 100), bool(off.value))
                found[name] = now if before is None else (max(before[0], now[0]), before[1] and now[1])
    return found


# --------------------------------------------------------------------------- look, Bluetooth, sleep
_THEME = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"


def dark() -> bool:
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _THEME) as key:
            return winreg.QueryValueEx(key, "AppsUseLightTheme")[0] == 0
    except OSError:
        return False


def set_dark(on: bool) -> None:
    act(f"theme {'dark' if on else 'light'}")
    import ctypes
    import winreg
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, _THEME) as key:
        for name in ("AppsUseLightTheme", "SystemUsesLightTheme"):
            winreg.SetValueEx(key, name, 0, winreg.REG_DWORD, 0 if on else 1)
    ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x001A, 0, ctypes.c_wchar_p("ImmersiveColorSet"), 2, 1000, None)     # WM_SETTINGCHANGE


def wallpaper(path: Path) -> None:
    act("wallpaper")
    import ctypes
    if not ctypes.windll.user32.SystemParametersInfoW(20, 0, str(path), 3):       # SPI_SETDESKWALLPAPER, kept after a restart
        raise MachineError("Windows không nhận ảnh này làm hình nền")


_RADIO = r"""
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$as = ([System.WindowsRuntimeSystemExtensions].GetMethods() | ? { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Wait-Op($op, $type) { $task = $as.MakeGenericMethod($type).Invoke($null, @($op)); $null = $task.Wait(8000); $task.Result }
$null = [Windows.Devices.Radios.Radio,Windows.System.Devices,ContentType=WindowsRuntime]
$null = Wait-Op ([Windows.Devices.Radios.Radio]::RequestAccessAsync()) ([Windows.Devices.Radios.RadioAccessStatus])
$all = Wait-Op ([Windows.Devices.Radios.Radio]::GetRadiosAsync()) ([System.Collections.Generic.IReadOnlyList[Windows.Devices.Radios.Radio]])
$mine = @($all | ? { "$($_.Kind)" -eq 'Bluetooth' })
SWITCH
$mine | % { "$($_.State)" }
"""


def bluetooth(change: bool | None = None) -> bool:
    switch = ""
    if change is not None:
        act(f"bluetooth {'on' if change else 'off'}")
        switch = f"$mine | % {{ $null = Wait-Op ($_.SetStateAsync('{'On' if change else 'Off'}')) ([Windows.Devices.Radios.RadioAccessStatus]) }}"
    code, out = pc.powershell(_RADIO.replace("SWITCH", switch), timeout=30)
    states = re.findall(r"(?m)^(On|Off|Disabled)\s*$", out)
    if code or not states:
        raise MachineError("máy không có Bluetooth, hoặc Windows không cho đổi")
    return "On" in states


_awake: dict = {"until": 0.0, "stop": None}


def awake_until() -> float:
    return _awake["until"] if _awake["until"] > time.time() else 0.0


def keep_awake(seconds: float) -> None:
    """The computer does not go to sleep by itself for this long (0: as usual again). Ends with the hub."""
    act(f"awake {int(seconds)}")
    if _awake["stop"]:
        _awake["stop"].set()
    _awake.update(until=time.time() + seconds if seconds else 0.0, stop=None)
    if not seconds:
        return
    stop = _awake["stop"] = threading.Event()

    def hold() -> None:
        import ctypes
        state = ctypes.windll.kernel32.SetThreadExecutionState
        state.argtypes, state.restype = [ctypes.c_uint32], ctypes.c_uint32
        state(0x80000001)                                          # ES_CONTINUOUS | ES_SYSTEM_REQUIRED, as long as this thread lives
        stop.wait(seconds)
        state(0x80000000)
    threading.Thread(target=hold, name="hub-awake", daemon=True).start()


def open_settings(page: str) -> None:
    act(f"settings {page}")
    os.startfile(f"ms-settings:{page}")


# --------------------------------------------------------------------------- clipboard
@contextlib.contextmanager
def _clipboard():
    import ctypes
    from ctypes import wintypes
    user32, kernel32 = ctypes.WinDLL("user32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)
    user32.GetClipboardData.restype = kernel32.GlobalLock.restype = kernel32.GlobalAlloc.restype = ctypes.c_void_p
    user32.SetClipboardData.argtypes, user32.SetClipboardData.restype = [wintypes.UINT, ctypes.c_void_p], ctypes.c_void_p
    kernel32.GlobalLock.argtypes = kernel32.GlobalUnlock.argtypes = kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    for _try in range(10):                                         # another program may hold it for a moment
        if user32.OpenClipboard(None):
            break
        time.sleep(0.05)
    else:
        raise MachineError("một ứng dụng khác đang giữ clipboard, thử lại sau vài giây")
    try:
        yield ctypes, user32, kernel32
    finally:
        user32.CloseClipboard()


def read_clip() -> str:
    with _clipboard() as (ctypes, user32, kernel32):
        block = user32.GetClipboardData(13)                        # CF_UNICODETEXT
        at = kernel32.GlobalLock(block) if block else None
        if not at:
            return ""
        try:
            return ctypes.wstring_at(at)
        finally:
            kernel32.GlobalUnlock(block)


def write_clip(text: str) -> None:
    act("clipboard")
    data = text.replace("\r\n", "\n").replace("\n", "\r\n").encode("utf-16-le") + b"\0\0"
    with _clipboard() as (ctypes, user32, kernel32):
        block = kernel32.GlobalAlloc(2, len(data))                 # GMEM_MOVEABLE; Windows owns it once it is set
        at = kernel32.GlobalLock(block) if block else None
        if not at:
            raise MachineError("Windows không cấp bộ nhớ cho clipboard")
        ctypes.memmove(at, data, len(data))
        kernel32.GlobalUnlock(block)
        user32.EmptyClipboard()
        if not user32.SetClipboardData(13, block):
            kernel32.GlobalFree(block)
            raise MachineError("Windows không nhận nội dung")


# --------------------------------------------------------------------------- recycle bin
def bin_size() -> tuple[int, int]:
    """(things, bytes) in the recycle bin of every drive."""
    import ctypes

    class Info(ctypes.Structure):
        _fields_ = [("size", ctypes.c_ulong), ("bytes", ctypes.c_longlong), ("count", ctypes.c_longlong)]
    info = Info(ctypes.sizeof(Info))
    if ctypes.windll.shell32.SHQueryRecycleBinW(None, ctypes.byref(info)) != 0:
        raise MachineError("không đọc được thùng rác")
    return info.count, info.bytes


def empty_bin() -> None:
    act("empty bin")
    import ctypes
    ctypes.windll.shell32.SHEmptyRecycleBinW(None, None, 7)        # no question, no window, no sound: the user was asked in the chat


# --------------------------------------------------------------------------- places of windows
def show_desktop(back: bool = False) -> None:
    act("desktop")
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    user32.FindWindowW.restype = wintypes.HWND
    user32.SendMessageW(wintypes.HWND(user32.FindWindowW("Shell_TrayWnd", None)), 0x0111, 416 if back else 419, 0)          # the taskbar's own command


def _rects(handle: int):
    """(ctypes, user32, the window, its visible frame, work areas of all monitors, index of the monitor it is on)"""
    ctypes, wintypes, user32, _kernel32 = windows._api()

    class Monitor(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("all", wintypes.RECT), ("work", wintypes.RECT), ("flags", wintypes.DWORD)]
    areas, on = [], 0
    user32.MonitorFromWindow.restype, user32.MonitorFromWindow.argtypes = wintypes.HANDLE, [wintypes.HWND, wintypes.DWORD]
    user32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(Monitor)]
    mine = user32.MonitorFromWindow(handle, 2)
    kind = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HANDLE, wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)

    def seen(monitor, *_rest):
        nonlocal on
        info = Monitor()
        info.size = ctypes.sizeof(Monitor)
        if user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
            on = len(areas) if monitor == mine else on
            areas.append(info.work)
        return True
    keep = kind(seen)
    user32.EnumDisplayMonitors(None, None, keep, 0)
    whole, frame = wintypes.RECT(), wintypes.RECT()
    user32.GetWindowRect(wintypes.HWND(handle), ctypes.byref(whole))
    if ctypes.windll.dwmapi.DwmGetWindowAttribute(wintypes.HWND(handle), 9, ctypes.byref(frame), ctypes.sizeof(frame)):
        frame = whole
    return ctypes, user32, whole, frame, areas, on


def monitors() -> int:
    return len(_rects(windows.front())[4])


@contextlib.contextmanager
def _measures_of(handle: int):
    """Measure in this thread as the window itself does: monitors with a different scale otherwise give numbers that do not fit.
    Gives True for a program that knows real pixels (Chrome, Office), False for an older one that Windows scales."""
    import ctypes
    user32 = ctypes.windll.user32
    change = getattr(user32, "SetThreadDpiAwarenessContext", None)
    if change is None:                                          # Windows before 10
        yield True
        return
    change.restype, change.argtypes = ctypes.c_void_p, [ctypes.c_void_p]
    user32.GetWindowDpiAwarenessContext.restype, user32.GetWindowDpiAwarenessContext.argtypes = ctypes.c_void_p, [ctypes.c_void_p]
    user32.GetAwarenessFromDpiAwarenessContext.argtypes = [ctypes.c_void_p]
    own = user32.GetWindowDpiAwarenessContext(handle)
    before = change(own)
    try:
        yield user32.GetAwarenessFromDpiAwarenessContext(own) == 2
    finally:
        change(before)


def place(handle: int, how: str) -> None:
    """big | small | normal | left | right | other (the next monitor)"""
    act(f"place {how}")
    with _measures_of(handle) as real:
        _place(handle, how, real)


def _place(handle: int, how: str, real: bool) -> None:
    user32 = windows._api()[2]
    if how in {"big", "small", "normal"}:
        user32.ShowWindow(handle, {"big": 3, "small": 6, "normal": 9}[how])
        return
    big = bool(user32.IsZoomed(handle))
    user32.ShowWindow(handle, 9)
    time.sleep(0.15)
    _c, user32, whole, frame, areas, on = _rects(handle)
    old = areas[on]
    seen = frame if real else whole
    part = min(1, (seen.right - seen.left) / (old.right - old.left)), min(1, (seen.bottom - seen.top) / (old.bottom - old.top))
    if how == "other":                                          # over there first, small: on a monitor with another scale Windows changes its size by itself
        there = areas[(on + 1) % len(areas)]
        user32.SetWindowPos(handle, 0, there.left + 40, there.top + 40, 480, 320, 0x0004 | 0x0010 | 0x0040)
        time.sleep(0.2)
        _c, user32, whole, frame, areas, on = _rects(handle)
        area = there
    else:
        area = old
    wide, high = area.right - area.left, area.bottom - area.top
    left, top, right, bottom = frame.left - whole.left, frame.top - whole.top, whole.right - frame.right, whole.bottom - frame.bottom       # the invisible border
    if not real:                                                # the frame is told in real pixels, all else is not
        left, top, right, bottom = 7, 0, 7, 7
    if how == "other":
        width, height = round(wide * part[0]), round(high * part[1])          # as much of this monitor as it had of the other
        x, y = area.left + (wide - width) // 2, area.top + (high - height) // 2
    else:
        width, height, y = wide // 2, high, area.top
        x = area.left + (wide - width if how == "right" else 0)
    user32.SetWindowPos(handle, 0, x - left, y - top, width + left + right, height + top + bottom, 0x0004 | 0x0010 | 0x0040)
    if how == "other" and big:
        user32.ShowWindow(handle, 3)


_CODES = {"enter": 0x0D, "esc": 0x1B, "tab": 0x09, "space": 0x20, "backspace": 0x08, "delete": 0x2E, "home": 0x24, "end": 0x23, "pageup": 0x21,
          "pagedown": 0x22, "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28, "ctrl": 0x11, "shift": 0x10, "alt": 0x12, "win": 0x5B,
          **{f"f{n}": 0x6F + n for n in range(1, 13)}, **{c: ord(c.upper()) for c in "abcdefghijklmnopqrstuvwxyz0123456789"}}


def known_keys(keys: list[str]) -> bool:
    return bool(keys) and all(k in _CODES for k in keys)


def press(keys: list[str]) -> None:
    act(f"press {'+'.join(keys)}")
    user32 = windows._api()[2]
    for key in keys:
        user32.keybd_event(_CODES[key], 0, 0, 0)
    for key in reversed(keys):
        user32.keybd_event(_CODES[key], 0, 2, 0)


def type_text(text: str) -> bool:
    act("type")
    return windows.write(windows.front(), text)


# --------------------------------------------------------------------------- programs
_BUSY = ("$a=@{}; Get-Process | % { $a[$_.Id]=$_.CPU }; Start-Sleep -Milliseconds 1500; $n=[Environment]::ProcessorCount; "
         "@(Get-Process | ? { $_.CPU -ne $null -and $a[$_.Id] -ne $null } | % { [pscustomobject]@{ name=$_.Name; cpu=($_.CPU-$a[$_.Id])/1.5/$n*100; about=$_.Description } }) "
         "| Group-Object name | % { [pscustomobject]@{ name=$_.Name; cpu=[math]::Round(($_.Group | Measure-Object cpu -Sum).Sum,1); about=($_.Group | ? about | Select-Object -First 1).about } } "
         "| Sort-Object cpu -Descending | Select-Object -First 6 | ConvertTo-Json -Compress")


def busy() -> list[tuple[str, float]]:
    """(program, percent of the whole processor) of the busiest ones, measured for a second and a half."""
    rows = _json(_BUSY)
    rows = rows if isinstance(rows, list) else [rows] if rows else []
    return [(f"{r['name']}" + (f" ({r['about']})" if r.get("about") and r["about"].casefold() != r["name"].casefold() else ""), float(r["cpu"]))
            for r in rows if r.get("name") not in {"Idle", None}]


def kill(program: str) -> str:
    """'' when every process of this program was ended."""
    act(f"kill {program}")
    import subprocess
    done = subprocess.run(["taskkill", "/F", "/T", "/IM", f"{program}.exe"], capture_output=True, stdin=subprocess.DEVNULL, timeout=30, **pc._hidden())
    return "" if done.returncode == 0 else (done.stderr or done.stdout).decode("utf-8", "replace").strip()[:200] or f"mã lỗi {done.returncode}"


def record(seconds: int, target: Path) -> None:
    act(f"record {seconds}")
    from . import process
    tool = shutil.which("ffmpeg")
    if tool is None:
        raise MachineError("quay màn hình cần chương trình ffmpeg, máy chưa có")
    done = process.run([tool, "-hide_banner", "-loglevel", "error", "-y", "-f", "gdigrab", "-framerate", "15", "-t", str(seconds), "-i", "desktop",
                        "-vf", "scale='min(1920,iw)':-2", "-c:v", "libx264", "-preset", "veryfast", "-crf", "28", "-pix_fmt", "yuv420p", str(target)],
                       target.parent, seconds + 90)
    if done.code != 0 or not target.is_file():
        raise MachineError(f"ffmpeg báo lỗi: {done.out.strip()[-200:] or 'không rõ'} (máy đang khoá màn hình?)")


# --------------------------------------------------------------------------- network
_NET = ("$p=@(Get-NetConnectionProfile | % { [pscustomobject]@{ name=$_.Name; via=$_.InterfaceAlias; online=\"$($_.IPv4Connectivity)\"; "
        "ip=(Get-NetIPAddress -InterfaceIndex $_.InterfaceIndex -AddressFamily IPv4 -ErrorAction SilentlyContinue | Select-Object -First 1).IPAddress } }); ConvertTo-Json -Compress -InputObject $p")


def network() -> list[dict]:
    """[{name, via, online, ip}] of the connections in use."""
    rows = _json(_NET)
    return rows if isinstance(rows, list) else [rows] if rows else []


def speed(seconds: float = 8) -> tuple[float, float]:
    """(milliseconds to answer, megabits a second down), against Cloudflare's own speed test. Sends nothing about the user."""
    import socket
    import urllib.request
    base = "https://speed.cloudflare.com/__down?bytes="
    agent = {"User-Agent": "Mozilla/5.0"}
    try:
        waits = []
        for _try in range(4):
            start = time.perf_counter()
            socket.create_connection(("speed.cloudflare.com", 443), timeout=8).close()
            waits.append(time.perf_counter() - start)
        got, start = 0, time.perf_counter()
        while time.perf_counter() - start < seconds and got < 200_000_000:
            with urllib.request.urlopen(urllib.request.Request(base + "25000000", headers=agent), timeout=8) as answer:
                while time.perf_counter() - start < seconds and (part := answer.read(65536)):
                    got += len(part)
    except OSError as exc:
        raise MachineError(f"không đo được, máy có thể đang mất mạng ({type(exc).__name__})") from None
    return min(waits) * 1000, got * 8 / 1e6 / (time.perf_counter() - start)
