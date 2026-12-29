"""A computer that only exists in memory: the evaluation (real_eval.py) talks to the whole hub, and "tắt máy", "mở youtube",
"tăng 100%" must be understood, never done to the computer it runs on.

Two layers, because one mistake would lock or shut down somebody's machine:

* ``FakePC.install()`` replaces the few functions through which the hub touches the computer. They write down what was asked
  (``did``) and behave like a small desktop: Chrome plays a video, windows open and close, the volume changes;
* ``forbid()`` adds an audit hook that stops every real route (keys, windows, programs, power), also one that ``install`` missed.
  Audit hooks cannot be removed: only for a process of its own. The test-suite uses the same hook (tests/conftest.py).
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

PROGRAMS = {"explorer", "shutdown", "rundll32", "gtk-launch", "xdg-open", "playerctl", "loginctl", "pmset", "osascript", "chrome", "msedge"}
SCRIPTS = re.compile(r"AppsFolder|MediaTransport|SetSuspendState|LockWorkStation|Word\.Application|ControlType\]::TabItem", re.IGNORECASE)
SHELLS = {"cmd", "powershell", "pwsh", "sh", "bash", "wsl", "start"}
CALLS = {"keybd_event", "SendInput", "LockWorkStation", "SetSuspendState", "SetForegroundWindow", "mouse_event"}


class RealComputer(RuntimeError):
    """Something tried to act on the computer for real."""


def _words(command) -> list[str]:
    """The words of a command. Windows hands the audit hook one line ("shutdown /s /t 0"), other systems a list."""
    if isinstance(command, (str, bytes)) or hasattr(command, "__fspath__"):
        text = os.fsdecode(command)
        return [quoted or plain for quoted, plain in re.findall(r'"([^"]*)"|(\S+)', text)]
    return [os.fsdecode(a) if isinstance(a, bytes) or hasattr(a, "__fspath__") else str(a) for a in command or []]


def _program(word: str) -> str:
    return re.sub(r"\.(?:exe|cmd|bat|com)$", "", re.split(r"[\\/]", word.strip("\"'"))[-1].lower())


def acts_on_the_computer(command, executable=None) -> bool:
    """This command opens, locks, sleeps or shuts down something."""
    words = _words(command)
    names = [_program(w) for w in [*([os.fsdecode(executable)] if executable else []), *words[:1]]]
    if any(n in SHELLS for n in names):                        # cmd /c shutdown, powershell -c "Start-Process chrome"
        names += [_program(w) for word in words[1:] for w in word.split()]
    return any(n in PROGRAMS for n in names) or "systemctl" in names and "suspend" in words or bool(SCRIPTS.search(" ".join(words)))


def leave_the_computer_alone(event: str, args: tuple) -> None:
    """Audit hook: sees every route to the computer, also a function kept as a default argument, which patching misses."""
    if event in {"webbrowser.open", "os.startfile"}:
        raise RealComputer(f"tried to open {args[0]} for real")
    if event == "hub.act":
        raise RealComputer(f"tried to do {args[0]} for real")
    if event == "hub.speaker":
        raise RealComputer("tried to change the speaker for real")
    if event == "ctypes.dlsym" and args[1] in CALLS:
        raise RealComputer(f"tried to call {args[1]} for real")
    if event == "subprocess.Popen" and acts_on_the_computer(args[1], args[0]):
        raise RealComputer(f"tried to run {args[1]} for real")
    if event == "os.system" and acts_on_the_computer(["cmd", args[0]]):
        raise RealComputer(f"tried to run {args[0]} for real")


def forbid() -> None:
    sys.addaudithook(leave_the_computer_alone)


VIDEO = "https://www.youtube.com/watch?v="
APPS = ["Google Chrome", "Word", "Excel", "Notepad", "Calculator", "Zalo", "Spotify", "Blender", "Visual Studio Code"]


SPEAKERS = ["Realtek", "Monitor"]


class FakePC:
    """``did``: what was asked of the computer, in order: "play <title>", "next", "volume 30", "close chrome", "sleep"…"""

    def __init__(self, playing: str = "", windows: tuple = (("notepad", "ghi chu.txt - Notepad"),), volume: int = 40):
        self.did: list[str] = []
        self.volume, self.next_handle, self.speaker = volume, 100, SPEAKERS[0]
        self.shown: list = []                                   # front first
        self.video, self.url, self.paused, self.full, self.muted, self.clock = "", "", False, False, False, 65.0
        for program, title in reversed(windows):
            self._open(program, title)
        if playing:
            self._play(playing, VIDEO + "aaaaaaaaaaa")

    # ---- windows
    def _open(self, program: str, title: str):
        from ..windows import Window
        self.next_handle += 1
        window = Window(self.next_handle, title, self.next_handle, program)
        self.shown.insert(0, window)
        return window

    def _chrome(self):
        return next((w for w in self.shown if w.program == "chrome" and "YouTube" in w.title), None)

    def _drop(self, window) -> None:
        self.shown = [w for w in self.shown if w is not window]

    def _close(self, handle: int) -> None:
        window = next((w for w in self.shown if w.handle == handle), None)
        if window is None:
            return
        self.did.append("close youtube" if window is self._chrome() else f"close {window.program}")
        if window is self._chrome():
            self.video = self.url = ""
        self._drop(window)

    def _show(self, handle: int, maximize: bool = False) -> bool:
        window = next((w for w in self.shown if w.handle == handle), None)
        if window is None:
            return False
        if self.shown[0] is not window:
            self.did.append(f"show {window.program}")
        self._drop(window)
        self.shown.insert(0, window)
        return True

    # ---- YouTube: the same functions as hub.chrome and hub.player
    def _play(self, title: str, url: str) -> None:
        if window := self._chrome():
            self._drop(window)
        self.video, self.url, self.paused, self.clock = title, url, False, 1.0
        self._open("chrome", f"{title or 'YouTube'} - YouTube - Google Chrome" if title else "YouTube - Google Chrome")

    def available(self) -> bool:
        return True

    def _page(self):
        return {"url": self.url} if self._chrome() else None

    def state(self):
        from ..player import State
        window = self._chrome()
        if window is None:
            return None
        return State(url=self.url or "https://www.youtube.com", title=self.video or "YouTube", paused=self.paused, time=self.clock,
                     length=600.0 if self.video else 0, fullscreen=self.full, muted=self.muted, volume=self.volume,
                     video=bool(self.video), in_front=self.shown[0] is window)

    def show(self) -> bool:
        window = self._chrome()
        return bool(window and self._show(window.handle))

    def open_page(self, url: str, full: bool = False):
        found = re.search(r"[?&]v=([\w-]{11})", url)
        title = self.titles.get(found.group(1), "video") if found else ""
        self.did.append(f"play {title}" if found else f"open {url}")
        self._play(title, url)
        if full and found:
            self.fullscreen(True)
        return self.state()

    def fullscreen(self, on: bool = True) -> bool:
        if self._chrome() is None:
            return False
        self.show()
        if self.full is not on:
            self.did.append("full" if on else "exit full")
        self.full = on
        return True

    def control(self, action: str, seconds: int = 0):
        if not self.video or self._chrome() is None:
            return None
        self.did.append(f"speed {seconds}" if action == "speed" else action)
        if action in {"next", "prev"}:
            self._play(f"video {'sau' if action == 'next' else 'trước'} «{self.video[:40]}»", VIDEO + ("bbbbbbbbbbb" if action == "next" else "ccccccccccc"))
        self.paused = {"pause": True, "play": False, "toggle": not self.paused}.get(action, self.paused)
        self.muted = not self.muted if action == "mute" else self.muted
        self.volume = max(0, min(100, self.volume + {"up": 15, "down": -15}.get(action, 0)))
        self.clock = max(0.0, {"restart": 0.0, "at": float(seconds), "forward": self.clock + (seconds or 30), "back": self.clock - (seconds or 15)}.get(action, self.clock))
        return self.state()

    def close(self) -> bool:
        window = self._chrome()
        if window:
            self._close(window.handle)
        return bool(window)

    # ---- the rest
    def _browse(self, url: str, new: int = 0, autoraise: bool = True) -> bool:
        self.did.append(f"open {url}")
        site = re.sub(r"^https?://(?:www\.)?|/.*$", "", url)
        self._open("chrome", f"{site} - Google Chrome")
        return True

    def _key(self, action: str, times: int = 1) -> str:
        self.did.append(f"key {action}")
        return ""

    def _set_volume(self, percent: int, press=None) -> str:
        self.volume = max(0, min(100, int(percent)))
        self.did.append(f"volume {self.volume}")
        return f"🔊 Âm lượng máy: {self.volume}%."

    def _set_speaker(self, speaker_id: str) -> None:
        self.speaker = speaker_id.removesuffix("-0")
        self.did.append(f"speaker {self.speaker}")

    def _machine(self) -> dict:
        """hub.machine: every act is written down, every question has an answer."""
        self.bright, self.mic_off, self.sounds, self.is_dark, self.blue, self.awake, self.clip, self.binned = 60, False, {"chrome": (100, False)}, False, True, 0, "xin chào", 12

        def note(what: str, change=None):
            def go(*args, **_kwargs):
                self.did.append(" ".join([what, *(str(a) for a in args)]))
                if change:
                    change(*args)
            return go

        def flag(name: str, what: str):
            def go(change=None):
                if change is not None:
                    self.did.append(f"{what} {'on' if change else 'off'}")
                    setattr(self, name, change)
                return getattr(self, name)
            return go

        def shine(n: int, by: bool = False) -> None:
            self.bright = max(0, min(100, self.bright + n if by else n))
            self.did.append(f"brightness {self.bright}")

        def sounds(program="", percent=None, muted=None):
            if program and (percent is not None or muted is not None):
                level, off = self.sounds[program]
                self.sounds[program] = (level if percent is None else percent, off if muted is None else muted)
                self.did.append(f"sound {program} {self.sounds[program][0]}{' off' if self.sounds[program][1] else ''}")
            return dict(self.sounds)

        def record(seconds: int, target: Path) -> None:
            self.did.append(f"record {seconds}")
            target.write_bytes(b"video")

        def kill(program: str) -> str:
            self.did.append(f"kill {program}")
            self.shown = [w for w in self.shown if w.program != program.casefold()]
            return ""
        return {"supported": lambda: True, "brightness": lambda: [self.bright], "set_brightness": shine,
                "mic_muted": flag("mic_off", "mic mute"), "app_sounds": sounds, "dark": lambda: self.is_dark, "set_dark": note("dark", lambda on: setattr(self, "is_dark", on)),
                "bluetooth": flag("blue", "bluetooth"), "keep_awake": note("awake"), "awake_until": lambda: 0.0, "open_settings": note("settings"), "read_clip": lambda: self.clip,
                "write_clip": note("clip", lambda text: setattr(self, "clip", text)), "bin_size": lambda: (self.binned, self.binned * 2**20),
                "empty_bin": note("empty bin", lambda: setattr(self, "binned", 0)), "show_desktop": note("desktop"), "monitors": lambda: 2, "wallpaper": note("wallpaper"),
                "place": note("place"), "press": note("press"), "type_text": lambda text: self.did.append(f"type {text}") or True, "busy": lambda: [("chrome", 41.0), ("Code", 6.0)],
                "kill": kill, "record": record, "network": lambda: [{"name": "Nha", "via": "Wi-Fi", "online": "Internet", "ip": "192.168.1.9"}], "speed": lambda: (12.0, 93.0)}

    def _launch(self, app: dict, popen=None) -> str:
        self.did.append(f"app {app['name']}")
        self._open(re.sub(r"\W", "", app["name"].lower()), app["name"])
        return ""

    def _start(self, path, *_args) -> None:
        self.did.append(f"file {Path(path).name}")

    def _bin(self, home: Path, path: Path) -> None:
        self.did.append(f"trash {path.name}")
        (home / "bin").mkdir(exist_ok=True)
        path.rename(home / "bin" / f"{len(self.did)} {path.name}")

    def _power(self, name: str, said: str):
        def go(*_args, **_kwargs) -> str:
            self.did.append(name)
            return said
        return go

    def _screenshot(self, *_args, **_kwargs) -> Path:
        from ..memory.store import data_dir
        self.did.append("screenshot")
        path = data_dir() / "screens" / "man-hinh.png"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d49444154789c6360606060000000050001"
                                       "a5f645400000000049454e44ae426082"))
        return path

    def install(self, home: Path, put=setattr) -> FakePC:
        """Put this computer under the hub, for the rest of the process (a test passes ``monkeypatch.setattr`` as ``put``).
        ``home``: the folder with Desktop, Downloads…"""
        import webbrowser

        from .. import browser_tab, desktop, find_files, folders, machine, opener, pc, playing, procs, speakers, status, windows, write_into
        from ..agents.code import graph as code_graph
        from ..agents.code import newproject
        from ..agents.pc import driver as pc_driver
        from ..agents.task import graph as task_graph
        from ..agents.web import driver as web_driver
        self.titles: dict[str, str] = {}
        every, inside = procs.listing, os.path.normcase(home)

        def search(query: str, fetch=None):
            found = [opener.Video(f"{abs(hash((query, n))) % 10**11:011d}", f"{query} (video {n})", "Kênh thử", "10:00") for n in range(1, 6)]
            self.titles.update({v.id: v.title for v in found})
            return found

        def no_program(*_args, **_kwargs):
            raise pc_driver.PcError("máy thử: không điều khiển được ứng dụng thật")

        def no_browser(*_args, **_kwargs):
            raise RuntimeError("máy thử: không mở được trình duyệt thật")

        def script(language: str, code: str):
            from ..process import Done
            self.did.append(f"script {language}")
            return Done(0, "Đã làm xong trên máy thử.", "", 1.0)

        def written(app: str, text: str, full: bool = False) -> str:
            self.did.append(f"write {app}: {text}")
            return f"📝 Đã ghi vào trang mới của {app}: «{text[:200]}»"

        def tab(text: str = "", full: bool = False) -> str:
            self.did.append(f"new tab {text}".strip())
            return "🌐 Đã mở tab mới."

        def page(name: str, on: bool = True) -> str:
            self.did.append(f"{'full' if on else 'leave full'} {name}".strip())
            return f"🖥 {name} đang toàn màn hình." if on else f"🖥 Đã thoát toàn màn hình của {name}."

        real_launch = desktop.launch
        for module, changes in {
            windows: {"supported": lambda: True, "open_windows": lambda: list(self.shown), "locked": lambda: False, "close": self._close,
                      "front": lambda: self.shown[0].handle if self.shown else 0, "show": self._show, "covers_screen": lambda _h: self.full,
                      "wait_new": lambda before, wanted, seconds=6, listing=None: next((w for w in self.shown if wanted(w)), None),
                      "press": lambda *_a: True, "write": lambda *_a: True, "unfold": lambda *_a: False, "picture": lambda *_a: ""},
            playing: {"tv": lambda: self},
            write_into: {"write": written}, browser_tab: {"new": tab, "full": page},
            opener: {"_display_problem": lambda: "", "search_youtube": search, "press_media": self._key, "set_volume": self._set_volume},
            speakers: {"supported": lambda: True, "listing": lambda: [speakers.Speaker(f"{n}-0", n) for n in SPEAKERS],
                       "current": lambda: f"{self.speaker}-0", "_choose": self._set_speaker},
            machine: self._machine(), task_graph: {"run_script": script},
            webbrowser: {"open": self._browse},
            pc: {"sleep": self._power("sleep", "😴 Máy sẽ ngủ sau 5 giây."), "lock": self._power("lock", "🔒 Đã khoá máy."),
                 "shutdown": self._power("shutdown", "⏻ Máy sẽ tắt sau 60 giây. Bấm Huỷ nếu đổi ý."), "mute": self._power("mute", "🔇 Đã bật/tắt tiếng."),
                 "restart": self._power("restart", "🔄 Máy sẽ khởi động lại sau 60 giây."), "hibernate": self._power("hibernate", "😴 Máy đang ngủ đông."),
                 "cancel_shutdown": self._power("cancel shutdown", "✅ Đã huỷ tắt máy."), "pause_media": self._power("pause", "⏸ Đã tạm dừng video/nhạc.")},
            desktop: {"installed_apps": lambda refresh=False: [{"name": n, "id": n} for n in APPS], "launch": self._launch,
                      "take_screenshot": self._screenshot},
            status: {"numbers": lambda: {"cpu": 12, "ram": 48, "ram_total": 16.0, "battery": 81, "charging": True}, "disks": lambda: ["C: còn 120/480 GB"],
                     "heaviest": lambda: [("chrome", 3.2), ("Code", 1.4)],
                     "processes": lambda run=None: sorted({w.program for w in self.shown} | {"explorer", "svchost"}),
                     "fixed_drives": lambda: [("C:", 120.0, 480.0)]},
            find_files: {"roots": lambda: {n: [home / n] for n in ("Desktop", "Downloads", "Documents") if (home / n).is_dir()}},
            folders: {"to_bin": lambda path: self._bin(home, Path(path))},
            procs: {"listing": lambda programs=None: [p for p in every(programs) if os.path.normcase(p.folder).startswith(inside)]},      # only what the task itself started
            newproject: {"desktop_dir": lambda: home / "Desktop"}, code_graph: {"desktop_dir": lambda: home / "Desktop"},
            pc_driver: {"Worker": no_program}, web_driver.Driver: {"_start": no_browser},
        }.items():
            for name, new in changes.items():
                if not hasattr(module, name):              # renamed: the hub would touch the real computer from there
                    raise RealComputer(f"{module.__name__}.{name} is gone: fix fake_pc.py")
                put(module, name, new)
        for function in (desktop.app_command, desktop.natural_app):               # kept as a default argument, compared with `is`
            put(function, "__defaults__", tuple(self._launch_once() if d is real_launch else d for d in function.__defaults__))
        put(desktop, "launch", self._launch_once())
        if hasattr(os, "startfile"):
            put(os, "startfile", self._start)
        return self

    def _launch_once(self):
        """One object for every place that compares with ``launch`` (a bound method is a new object each time)."""
        self.launcher = getattr(self, "launcher", self._launch)
        return self.launcher
