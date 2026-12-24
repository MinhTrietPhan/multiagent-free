"""Optional (HUB_YOUTUBE_WINDOW=1): YouTube in a window of the hub, apart from the user's Chrome (0 requests).

Opening a link in the default browser adds a tab each time, behind other windows, and nobody can ask that tab anything.
So the hub starts Chrome (or Edge) once as a window of its own, with a profile of its own (``<data dir>/player-profile``),
and talks to it through the browser's DevTools port, which Chrome opens on 127.0.0.1 only. It can then say what is really
on the screen: which video, playing or not, how far, full screen or not, in front or hidden.

The user's own browser, its tabs and logins are never touched. To sign in to YouTube (Premium, own playlists) the user
does it by hand once in this window. Off by default: it looks like a strange app, and people mean their own Chrome
(``hub.chrome``).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from . import cancel, windows
from .memory.store import data_dir

START_SECONDS, PLAY_SECONDS = 15, 25                # the very first start is slow: an empty profile, and YouTube reloads once


class PlayerError(RuntimeError):
    pass


@dataclass
class State:
    """What the window shows right now."""

    url: str = ""
    title: str = ""
    paused: bool = True
    time: float = 0
    length: float = 0
    fullscreen: bool = False
    muted: bool = False
    volume: int = 100
    ad: bool = False
    video: bool = False
    error: str = ""
    in_front: bool = False

    @property
    def video_id(self) -> str:
        found = re.search(r"[?&]v=([\w-]{11})", self.url)
        return found.group(1) if found else ""


# --------------------------------------------------------------------------- the browser
def enabled() -> bool:
    return os.getenv("HUB_YOUTUBE_WINDOW", "0").strip().lower() in {"1", "true", "yes", "on"}


def browser_path() -> str:
    """Chrome, else Edge / Chromium; '' when none is installed."""
    if os.name == "nt":
        roots = [os.getenv(k, "") for k in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
        for part in (r"Google\Chrome\Application\chrome.exe", r"Microsoft\Edge\Application\msedge.exe"):
            for root in roots:
                if root and (path := Path(root) / part).is_file():
                    return str(path)
        return ""
    mac = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
    return str(mac) if mac.is_file() else next(filter(None, map(shutil.which, (
        "google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge"))), "")


def available() -> bool:
    return enabled() and bool(browser_path())


def profile() -> Path:
    return data_dir() / "player-profile"


def _port() -> int:
    try:
        return int((profile() / "DevToolsActivePort").read_text(encoding="utf-8").split()[0])
    except (OSError, ValueError, IndexError):
        return 0


def _page() -> dict | None:
    """The DevTools description of the window's page; None when the window is closed."""
    port = _port()
    if not port:
        return None
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=2) as response:
            pages = [p for p in json.load(response) if p.get("type") == "page" and p.get("webSocketDebuggerUrl")]
    except (OSError, ValueError):
        return None
    return next((p for p in pages if "youtube" in p.get("url", "")), pages[0] if pages else None)


def _launch(url: str, popen=subprocess.Popen) -> None:
    from .agents.code.commands import _SECRET_ENV
    (profile() / "DevToolsActivePort").unlink(missing_ok=True)
    profile().mkdir(parents=True, exist_ok=True)
    argv = [browser_path(), f"--user-data-dir={profile()}", "--remote-debugging-port=0", "--no-first-run",
            "--no-default-browser-check", "--autoplay-policy=no-user-gesture-required", "--start-maximized",
            "--disable-session-crashed-bubble", "--disable-backgrounding-occluded-windows", f"--app={url}"]
    if os.getenv("HUB_PLAYER_MUTE") == "1":                 # trying things out without a sound
        argv.insert(1, "--mute-audio")
    env = {k: v for k, v in os.environ.items() if not _SECRET_ENV.search(k)}
    extra = {"creationflags": 0x00000008 | 0x00000200} if os.name == "nt" else {"start_new_session": True}   # detached
    popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env, **extra)


class Link:
    """One short conversation with the page."""

    def __init__(self, page: dict):
        from websockets.sync.client import connect
        self._socket = connect(page["webSocketDebuggerUrl"], open_timeout=5, max_size=8_000_000)
        self._last = 0

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self._socket.close()

    def call(self, method: str, timeout: float = 10, **params) -> dict:
        self._last += 1
        self._socket.send(json.dumps({"id": self._last, "method": method, "params": params}))
        end = time.monotonic() + timeout
        while True:
            message = json.loads(self._socket.recv(timeout=max(0.1, end - time.monotonic())))
            if message.get("id") == self._last:
                if "error" in message:
                    raise PlayerError(message["error"].get("message", "lỗi trình duyệt"))
                return message.get("result", {})

    def js(self, expression: str):
        """Run one of OUR expressions, as if the user had clicked (full screen and sound need that)."""
        done = self.call("Runtime.evaluate", expression=expression, returnByValue=True, userGesture=True)
        return done.get("result", {}).get("value")


_STATE_JS = """(() => {
  const v = document.querySelector('video.html5-main-video') || document.querySelector('video'), p = document.querySelector('#movie_player');
  const r = (p && p.getPlayerResponse && p.getPlayerResponse()) || window.ytInitialPlayerResponse || {}, s = r.playabilityStatus || {};
  return { url: location.href, title: document.title.replace(/^\\(\\d+\\)\\s*/, '').replace(/ - YouTube$/, ''), video: !!v && location.pathname === '/watch',
    paused: v ? v.paused : true, time: v ? v.currentTime : 0, length: v && isFinite(v.duration) ? v.duration : 0, fullscreen: !!document.fullscreenElement,
    muted: v ? v.muted : false, volume: v ? Math.round(v.volume * 100) : 100, ad: !!(p && p.classList.contains('ad-showing')),
    error: location.pathname === '/watch' && s.status && s.status !== 'OK' ? (s.reason || s.status).slice(0, 200) : '' }; })()"""
_VIDEO = "(document.querySelector('video.html5-main-video') || document.querySelector('video'))"


def window() -> windows.Window | None:
    """Our window among the open ones: the browser itself tells the id of its process."""
    page = _page()
    if page is None:
        return None
    from urllib.parse import urlparse
    pid = _browser_pid(urlparse(page["webSocketDebuggerUrl"]).port)
    return next((w for w in windows.open_windows() if w.pid == pid), None) if pid else None


def _browser_pid(port: int) -> int:
    from websockets.sync.client import connect
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=2) as response:
        address = json.load(response)["webSocketDebuggerUrl"]
    with connect(address, open_timeout=5) as socket:
        socket.send(json.dumps({"id": 1, "method": "SystemInfo.getProcessInfo"}))
        processes = json.loads(socket.recv(timeout=5)).get("result", {}).get("processInfo", [])
    return next((int(p["id"]) for p in processes if p.get("type") == "browser"), 0)


def state() -> State | None:
    """What plays now; None when the window is not open."""
    page = _page()
    if page is None:
        return None
    try:
        with Link(page) as link:
            found = State(**link.js(_STATE_JS))
    except Exception as exc:
        raise PlayerError(f"{type(exc).__name__}: {exc}") from exc
    ours = window()
    found.in_front = bool(ours and ours.handle == windows.front())
    return found


def show() -> bool:
    """Bring the window to the front; True when it is there."""
    page = _page()
    if page is None:
        return False
    with Link(page) as link:
        link.call("Page.bringToFront")
    ours = window()
    return bool(ours and windows.show(ours.handle))


def _wait(test, seconds: float):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        cancel.check()
        try:
            if value := test():
                return value
        except (OSError, PlayerError, TimeoutError):
            pass
        time.sleep(0.25)
    return None


def open_page(url: str, full: bool = False) -> State:
    """Show this page in the window (started when needed), in front. A video is played, full screen with ``full``."""
    page = _page()
    if page is None:
        _launch(url)
        if not _wait(_page, START_SECONDS):
            raise PlayerError("cửa sổ trình duyệt không mở được")
    else:
        now = state()
        wanted = re.search(r"[?&]v=([\w-]{11})", url)
        if not (wanted and now and now.video_id == wanted.group(1) and not now.error):      # already there: only show it
            with Link(page) as link:
                link.js("document.fullscreenElement && void document.exitFullscreen()")
                link.call("Page.navigate", url=url)
    show()
    if "/watch" not in url:
        _wait(lambda: (found := state()) and found.title and found, 6)
        return state() or State(url=url)
    wanted = re.search(r"[?&]v=([\w-]{11})", url)
    playing = _wait(lambda: (found := _started()) and (not wanted or found.video_id == wanted.group(1))      # not the old page
                    and (found.error or not found.paused and (found.time > 0.2 or found.ad)) and found, PLAY_SECONDS)
    if full and playing and not playing.error:
        fullscreen(True)
    return state() or State(url=url)


def _started() -> State | None:
    found = state()
    if found and found.video and found.paused and not found.error:
        with Link(_page()) as link:
            link.js(f"void {_VIDEO}.play().catch(() => 0)")          # not waited for: a hidden page may never answer
    return found


def fullscreen(on: bool = True) -> bool:
    """The video over the whole screen (or back); True when it is as asked."""
    if not show():
        return False
    button = "document.querySelector('.ytp-fullscreen-button')"
    step = f"!document.fullscreenElement && {button} && {button}.click()" if on else \
        "document.fullscreenElement && void document.exitFullscreen().catch(() => 0)"
    for _attempt in range(3):
        with Link(_page()) as link:
            link.js(step)
        if _wait(lambda: (found := state()) and found.fullscreen is on, 2):
            return True
    return False


ACTIONS = {
    "pause": f"{_VIDEO}.pause()", "play": f"void {_VIDEO}.play().catch(() => 0)",
    "toggle": f"(v => {{ v.paused ? v.play().catch(() => 0) : v.pause() }})({_VIDEO})",
    "mute": f"(v => {{ v.muted = !v.muted }})({_VIDEO})",
    "up": "(p => { p.unMute(); p.setVolume(Math.min(100, p.getVolume() + 15)) })(document.querySelector('#movie_player'))",
    "down": "(p => p.setVolume(Math.max(0, p.getVolume() - 15)))(document.querySelector('#movie_player'))",
    "forward": f"{_VIDEO}.currentTime += 30", "back": f"{_VIDEO}.currentTime -= 15", "restart": f"{_VIDEO}.currentTime = 0",
}

_SUBS = "(b => { if (b && (b.getAttribute('aria-pressed') === 'true') !== __ON__) b.click() })(document.querySelector('.ytp-subtitles-button'))"
EXACT = {"at": f"{_VIDEO}.currentTime = __N__", "speed": f"{_VIDEO}.playbackRate = __N__ / 100",          # seconds; percent
         "subs_on": _SUBS.replace("__ON__", "true"), "subs_off": _SUBS.replace("__ON__", "false")}


# YouTube's own "up next", else the first suggestion beside the video
_NEXT_JS = """(() => {
  const now = new URLSearchParams(location.search).get('v'), ids = [];
  const walk = o => { if (!o || typeof o !== 'object' || ids.length > 8) return; if (o.watchEndpoint && o.watchEndpoint.videoId) ids.push(o.watchEndpoint.videoId);
    for (const k in o) walk(o[k]); };
  const w = ((window.ytInitialData || {}).contents || {}).twoColumnWatchNextResults || {};
  walk(w.autoplay); walk(w.secondaryResults);
  for (const a of document.querySelectorAll('#related a[href^="/watch"], #secondary a[href^="/watch"]')) ids.push(new URL(a.href).searchParams.get('v'));
  return ids.find(i => i && i !== now) || ''; })()"""


def control(action: str, seconds: int = 0) -> State | None:
    """Do it (``seconds``: how far to go forward or back) to the video of our window, then look again. None: the window is closed or shows no video."""
    if _page() is None:
        return None
    before = _wait(lambda: (found := state()) and found.video and found, 3)
    if before is None:
        return None
    if action in EXACT:
        with Link(_page()) as link:
            link.js(EXACT[action].replace("__N__", str(int(seconds))))
        time.sleep(0.3)
        return state()
    if action == "next":
        def suggested():
            with Link(_page()) as link:
                return link.js(_NEXT_JS)
        video = _wait(suggested, 5)
        return open_page(f"https://www.youtube.com/watch?v={video}", full=before.fullscreen) if video else before
    if action == "prev":
        with Link(_page()) as link:
            past = link.call("Page.getNavigationHistory")
        older = [e["url"] for e in past["entries"][:past["currentIndex"]] if "/watch" in e["url"] and before.video_id not in e["url"]]
        return open_page(older[-1], full=before.fullscreen) if older else before
    with Link(_page()) as link:
        link.js(re.sub(r"\d+$", str(int(seconds)), ACTIONS[action]) if seconds and action in {"forward", "back"} else ACTIONS[action])
    time.sleep(0.3)
    return state()


def close() -> bool:
    page = _page()
    if page is None:
        return False
    with Link(page) as link:
        link.call("Page.close")
    _wait(lambda: _page() is None, 3)                       # the browser still answers for a moment
    return True
