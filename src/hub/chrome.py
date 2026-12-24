"""YouTube in the user's own Chrome: their profile, their login, a normal tab (0 requests). Windows only.

Same functions as ``hub.player`` (the optional window of the hub), so ``hub.playing`` can use either. Chrome lets nobody
control the user's profile from outside, so this module uses what a person at the keyboard has:

- the window titles say which YouTube page is on the screen;
- Windows' media controls (the flyout with the song's name) say what plays and take pause, play, next and a position;
- a few keys, sent only while that very Chrome window is in front and shows YouTube: the address bar to go to the next
  video in the SAME tab, F for full screen, Ctrl+W to close the tab.

Only a tab that the hub opened is reused; a YouTube tab of the user is shown or paused when asked, never replaced.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path

from . import windows
from .memory.store import data_dir
from .player import PlayerError, State, _wait

LOAD_SECONDS, PLAY_SECONDS, FULL_SECONDS = 25, 10, 20
KEEP_SECONDS = 12 * 3600


def browser_path() -> str:
    for root in (os.getenv(k, "") for k in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")):
        if root and (path := Path(root) / r"Google\Chrome\Application\chrome.exe").is_file():
            return str(path)
    return ""


def user_data() -> Path:
    return Path(os.getenv("LOCALAPPDATA", "")) / "Google" / "Chrome" / "User Data"


def wanted_profile() -> str:
    return os.getenv("HUB_CHROME_PROFILE", "").strip()


def profile_folder(name: str | None = None) -> str:
    """The folder ("Profile 17") of the profile with this name in Chrome's profile menu; '' when there is none.
    Reads only the names. Extensions (an ad blocker) and logins belong to a profile, so it matters which one opens."""
    name = (wanted_profile() if name is None else name).casefold()
    try:
        profiles = json.loads((user_data() / "Local State").read_text(encoding="utf-8"))["profile"]["info_cache"]
        names = {folder: str(about.get("name", "")).casefold() for folder, about in profiles.items()}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return ""
    return next((folder for folder, shown in names.items() if name and name in {shown, folder.casefold()}), "")


def available() -> bool:
    return windows.supported() and bool(browser_path())


# --------------------------------------------------------------------------- the tab
def page_title(window: windows.Window) -> str | None:
    """"YouTube" for its home page, the video's title (or the search) for other pages; None when it is not YouTube."""
    if window.program != "chrome":
        return None
    title = re.sub(r"\s+[-–—] Google Chrome\b.*$", "", window.title)
    title = re.sub(r"^\(\d+\+?\)\s*", "", title).strip()                     # "(3) Video - YouTube": notifications
    if title == "YouTube":
        return title
    return title[:-len(" - YouTube")].strip() if title.endswith(" - YouTube") else None


def _saved_path() -> Path:
    return data_dir() / "chrome_tab.json"


def _saved() -> dict:
    """The tab the hub opened: its window, address, title, and the videos before it."""
    try:
        saved = json.loads(_saved_path().read_text(encoding="utf-8"))
        return saved if time.time() - saved["at"] < KEEP_SECONDS else {}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def _save(handle: int, url: str, title: str, past: list[str]) -> None:
    _saved_path().parent.mkdir(parents=True, exist_ok=True)
    _saved_path().write_text(json.dumps({"window": handle, "url": url, "title": title, "past": past[-20:], "at": time.time()}), encoding="utf-8")


def window() -> windows.Window | None:
    """The Chrome window that shows YouTube now: the hub's tab first, else the one nearest the front."""
    shown = [w for w in windows.open_windows() if page_title(w) is not None]
    mine = _saved().get("window")
    return next((w for w in shown if w.handle == mine), shown[0] if shown else None)


_page = window                                              # the name ``playing`` asks "is it open" with


# --------------------------------------------------------------------------- Windows' media controls
_MEDIA = r"""
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$as = ([System.WindowsRuntimeSystemExtensions].GetMethods() | ? { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Wait-Op($op, $type) { $task = $as.MakeGenericMethod($type).Invoke($null, @($op)); $null = $task.Wait(4000); $task.Result }
$null = [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager,Windows.Media.Control,ContentType=WindowsRuntime]
$null = [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties,Windows.Media.Control,ContentType=WindowsRuntime]
$t = [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager]
$all = @((Wait-Op ($t::RequestAsync()) $t).GetSessions() | ? { $_.SourceAppUserModelId -match 'chrome' })
$s = @($all | ? { "$($_.GetPlaybackInfo().PlaybackStatus)" -eq 'Playing' }) + $all | Select-Object -First 1
if (-not $s) { Write-Output '{}'; exit }
function Get-Now {
  $line = $s.GetTimelineProperties(); $on = "$($s.GetPlaybackInfo().PlaybackStatus)" -eq 'Playing'; $at = $line.Position.TotalSeconds
  if ($on -and $line.LastUpdatedTime.Year -gt 2000) { $at += ([DateTimeOffset]::Now - $line.LastUpdatedTime).TotalSeconds }
  @{ playing = $on; time = [Math]::Max(0, $at); length = $line.EndTime.TotalSeconds }
}
$done = $true; $now = Get-Now; $seconds = __SECONDS__
function Set-At($to) { Wait-Op ($s.TryChangePlaybackPositionAsync([long]([Math]::Max(0, $to) * 10000000))) ([bool]) }
switch ('__ACTION__') {
  'pause'   { $done = Wait-Op ($s.TryPauseAsync()) ([bool]) }
  'play'    { $done = Wait-Op ($s.TryPlayAsync()) ([bool]) }
  'toggle'  { $done = Wait-Op ($s.TryTogglePlayPauseAsync()) ([bool]) }
  'next'    { $done = Wait-Op ($s.TrySkipNextAsync()) ([bool]) }
  'forward' { $done = Set-At ($now.time + $seconds) }
  'back'    { $done = Set-At ($now.time - $seconds) }
  'restart' { $done = Set-At 0 }
  'at'      { $done = Set-At $seconds }
}
if ('__ACTION__' -ne '') { Start-Sleep -Milliseconds 700; $now = Get-Now }
$now.done = $done; $now.title = (Wait-Op ($s.TryGetMediaPropertiesAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties])).Title
$now | ConvertTo-Json -Compress
"""
_ACTIONS = {"", "pause", "play", "toggle", "next", "forward", "back", "restart", "at"}
_KEYS = {"speed", "subs_on", "subs_off"}                       # only YouTube's own keys do these


def _media(action: str = "", seconds: int = 0) -> dict:
    """What Chrome plays (after doing ``action``): title, playing, time, length, done. {} when it plays nothing."""
    from .pc import powershell
    if action not in _ACTIONS:
        raise ValueError(action)
    code, out = powershell(_MEDIA.replace("__ACTION__", action).replace("__SECONDS__", str(int(seconds))))
    try:
        found = json.loads(out.splitlines()[-1]) if code == 0 and out else {}
    except ValueError:
        return {}
    return found if isinstance(found, dict) else {}


# --------------------------------------------------------------------------- looking
def _same(a: str, b: str) -> bool:
    return bool(a) and " ".join(a.split()).casefold() == " ".join(b.split()).casefold()


def _state(shown: windows.Window, media: dict) -> State:
    title, saved = page_title(shown) or "", _saved()
    ours = saved.get("window") == shown.handle and _same(title, saved.get("title", "")) and "/watch" in saved.get("url", "")
    video = title != "YouTube" and (ours or _same(title, media.get("title", "")))      # a page of search results is no video
    return State(url=saved["url"] if ours else "", title=title, video=video, paused=not (video and media.get("playing")),
                 time=media.get("time", 0) if video else 0, length=media.get("length", 0) if video else 0,
                 fullscreen=windows.covers_screen(shown.handle), in_front=shown.handle == windows.front())


def state() -> State | None:
    """What is on the screen; None when no Chrome window shows YouTube."""
    shown = window()
    return _state(shown, _media()) if shown else None


def show() -> bool:
    shown = window()
    return bool(shown and windows.show(shown.handle))


# --------------------------------------------------------------------------- doing
def _launch(url: str, popen=subprocess.Popen) -> None:
    """A tab in the Chrome that is open, or Chrome started with it: the same as clicking a link."""
    from .agents.code.commands import _SECRET_ENV
    env = {k: v for k, v in os.environ.items() if not _SECRET_ENV.search(k)}
    folder = profile_folder()                               # none: Chrome takes the profile used last
    popen([browser_path(), *([f"--profile-directory={folder}"] if folder else []), url], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env,
          creationflags=0x00000008 | 0x00000200)            # detached: Chrome outlives the hub


def _go(shown: windows.Window, url: str) -> bool:
    """Type the address in this window's address bar. False when it is not in front: then nothing was typed."""
    if windows.covers_screen(shown.handle):
        windows.press(shown.handle, "esc")                  # the address bar is hidden in full screen
        _wait(lambda: not windows.covers_screen(shown.handle), 2)
    if not windows.press(shown.handle, "ctrl", "l"):
        return False
    time.sleep(0.15)
    return windows.write(shown.handle, url) and windows.press(shown.handle, "delete") and windows.press(shown.handle, "enter")   # delete: Chrome's own completion


def open_page(url: str, full: bool = False) -> State:
    """Show this page in Chrome, in front: in the tab the hub opened before when it is still there, else in a new tab."""
    saved, watch = _saved(), "/watch" in url
    before = {w.handle: w.title for w in windows.open_windows()}
    mine = next((w for w in windows.open_windows() if w.handle == saved.get("window") and page_title(w) is not None), None)
    if mine and saved["url"] == url and _same(page_title(mine), saved["title"]):        # already there: only show it
        windows.show(mine.handle)
        if watch and state().paused:
            _media("play")
    else:
        if not (mine and windows.show(mine.handle) and _go(mine, url)):
            _launch(url)
        loaded = _wait(lambda: next((w for w in windows.open_windows() if (title := page_title(w)) and (title != "YouTube" or not watch)
                                     and w.title != before.get(w.handle)), None), LOAD_SECONDS) or window()
        if loaded is None:
            raise PlayerError("đã mở Chrome nhưng trang YouTube chưa hiện, có thể mạng đang chậm")
        past = [*saved.get("past", []), *([saved["url"]] if "/watch" in saved.get("url", "") and saved["url"] != url else [])]
        _save(loaded.handle, url, page_title(loaded) or "", past)
        windows.show(loaded.handle)
        if watch and not _wait(lambda: _media().get("playing"), PLAY_SECONDS) and not _media("play").get("playing"):
            windows.press(loaded.handle, "k")               # Chrome did not start it by itself: YouTube's play key
            time.sleep(0.7)
    if full and watch:
        fullscreen(True)
    return state() or State(url=url)


def fullscreen(on: bool = True) -> bool:
    """The video over the whole screen (or back); True when it is as asked."""
    shown = window()
    if shown is None or not windows.show(shown.handle):
        return False
    end, first = time.monotonic() + FULL_SECONDS, True
    while windows.covers_screen(shown.handle) is not on:    # the video plays before the page knows its keys: ask again
        if time.monotonic() > end:
            return False
        if not first or not on:
            for _ in range(3 if on else 1):                 # out of full screen; or from the address bar back to the page
                windows.press(shown.handle, "esc")
                time.sleep(0.15)
        if on and not windows.press(shown.handle, "f"):
            return False
        _wait(lambda: windows.covers_screen(shown.handle) is on, 2)
        first = False
    return True


def control(action: str, seconds: int = 0) -> State | None:
    """Do it to the video on the screen, then look again. None: no video there, or only the keyboard can do it (volume)."""
    before = state() if action in _ACTIONS | _KEYS | {"prev"} else None
    if before is None or not before.video:
        return None
    if action == "prev":
        saved = _saved()
        if not saved.get("past"):
            return before
        done = open_page(saved["past"][-1], full=before.fullscreen)
        now = _saved()
        _save(now["window"], now["url"], now["title"], saved["past"][:-1])
        return done
    if action in _KEYS:
        shown = window()
        if not show():
            raise PlayerError("chưa đưa được Chrome lên trước để bấm phím")
        if action == "speed":                               # down to 0.25 first: nobody can read the speed from outside
            keys = [("shift", ",")] * 7 + [("shift", ".")] * (seconds // 25 - 1)
        else:
            keys = [("c",)]
        for key in keys:
            if not windows.press(shown.handle, *key):
                raise PlayerError("Chrome không còn ở trên cùng nên tôi dừng bấm phím")
        return state()
    _media(action, seconds or (30 if action == "forward" else 15))
    if action == "next":
        def changed():
            return (shown := window()) and page_title(shown) not in {before.title, "YouTube"}
        if not _wait(changed, 2) and show():                # Windows' "next" does nothing on many videos: YouTube's own key
            windows.press(window().handle, "shift", "n")
            _wait(changed, 8)
    return state()


def close() -> bool:
    """Close the YouTube tab; the other tabs of that window stay."""
    shown = window()
    if shown is None:
        return False
    if not windows.show(shown.handle) or not windows.press(shown.handle, "ctrl", "w"):
        raise PlayerError("chưa đưa được Chrome lên trước để đóng tab")
    gone = _wait(lambda: all(w.handle != shown.handle or w.title != shown.title for w in windows.open_windows()), 4)
    if not gone:
        raise PlayerError("đã bấm đóng nhưng tab YouTube vẫn còn")
    _saved_path().unlink(missing_ok=True)
    return True
