"""/loa: which speakers this computer has, and which one it plays through ("chuyển loa sang main").

    /loa            the connected ones, the one in use marked, a button for each other one
    /loa <tên>      play through it (what the speaker list of the Windows taskbar does)

0 requests. Windows: the names come from the registry, the default from the Core Audio interfaces; setting it uses
``IPolicyConfig``, which Windows does not document but its own settings and every switcher program use. Linux: ``pactl``.
A move is reported only after the computer was asked again which speaker it uses.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass

from . import intent, pc
from .schedules import fold

_WIN = sys.platform == "win32"
_KEY = r"SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\Render"
_NAME, _DEVICE = "{a45c254e-df1c-4efd-8020-67d146a850e0},2", "{b3f8fa53-0004-438e-9003-51a46e139bfc},6"
_ACTIVE, _UNPLUGGED = 1, (4, 8)                     # DeviceState; bigger numbers are switched off or hidden ones
_PREFIX = "{0.0.0.00000000}."
# what people call them → words in the names of such devices
_KINDS = {"tai nghe": ("headphone", "headphones", "headset", "earphone", "earbuds"), "man hinh": ("monitor",), "tivi": ("tv",), "ti vi": ("tv",)}


@dataclass(frozen=True)
class Speaker:
    id: str
    name: str
    device: str = ""
    connected: bool = True

    @property
    def label(self) -> str:
        return f"{self.name} ({self.device})" if self.device else self.name

    @property
    def command(self) -> str:
        return f"/loa id:{self.id.strip('{}')[:8]}" if _WIN or "-" in self.id else f"/loa id:{self.id[-40:]}"


# ------------------------------------------------------------------ the computer
def supported() -> bool:
    return _WIN or shutil.which("pactl") is not None


def _pactl(*args: str) -> str:
    return subprocess.run(["pactl", *args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5).stdout.strip()


def listing() -> list[Speaker]:
    """Every speaker the computer knows, connected ones first."""
    if not _WIN:
        try:
            return [Speaker(s["name"], s.get("description") or s["name"]) for s in json.loads(_pactl("-f", "json", "list", "sinks") or "[]")]
        except (OSError, ValueError, subprocess.SubprocessError):
            return []
    import winreg
    found = []
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _KEY) as root:
        for index in range(winreg.QueryInfoKey(root)[0]):
            guid = winreg.EnumKey(root, index)
            try:
                with winreg.OpenKey(root, guid) as key, winreg.OpenKey(key, "Properties") as about:
                    state = winreg.QueryValueEx(key, "DeviceState")[0]
                    name, device = str(winreg.QueryValueEx(about, _NAME)[0]), str(winreg.QueryValueEx(about, _DEVICE)[0])
            except OSError:
                continue
            if name and (state == _ACTIVE or state in _UNPLUGGED):
                found.append(Speaker(guid, name, device, state == _ACTIVE))
    return sorted(found, key=lambda s: (not s.connected, s.name.casefold(), s.device))


class _Com:
    """One COM object, called by the place of a function in its interface."""

    def __init__(self, clsid: str, iid: str):
        import ctypes
        self.c, self.ole = ctypes, ctypes.WinDLL("ole32")
        self.started = self.ole.CoInitializeEx(None, 0) >= 0               # this thread may have been set up already
        self.at = ctypes.c_void_p()
        self.check(self.ole.CoCreateInstance(self.guid(clsid), None, 23, self.guid(iid), ctypes.byref(self.at)))

    def guid(self, text: str):
        made = (self.c.c_byte * 16)()
        self.ole.CLSIDFromString(self.c.c_wchar_p(text), self.c.byref(made))
        return made

    def check(self, code: int) -> None:
        if code & 0x80000000:
            raise OSError(f"Windows trả lời lỗi 0x{code & 0xFFFFFFFF:08X}")

    def call(self, place: int, types: tuple, *args, at=None) -> None:
        at = at or self.at
        table = self.c.cast(at, self.c.POINTER(self.c.POINTER(self.c.c_void_p)))[0]
        self.check(self.c.WINFUNCTYPE(self.c.c_long, self.c.c_void_p, *types)(table[place])(at, *args))

    def close(self) -> None:
        if self.at:
            self.release(self.at)
        if self.started:
            self.ole.CoUninitialize()

    def release(self, at) -> None:
        table = self.c.cast(at, self.c.POINTER(self.c.POINTER(self.c.c_void_p)))[0]
        self.c.WINFUNCTYPE(self.c.c_ulong, self.c.c_void_p)(table[2])(at)


def current() -> str:
    """The id of the speaker in use; "" when there is none."""
    if not _WIN:
        return _pactl("get-default-sink")
    com = None
    try:
        com = _Com("{BCDE0395-E52F-467C-8E3D-C4579291692E}", "{A95664D2-9614-4F35-A746-DE8DB63617E6}")
        c, device, text = com.c, com.c.c_void_p(), com.c.c_void_p()
        com.call(4, (c.c_int, c.c_int, c.c_void_p), 0, 1, c.byref(device))          # GetDefaultAudioEndpoint(render, multimedia)
        try:
            com.call(5, (c.c_void_p,), c.byref(text), at=device)                    # IMMDevice.GetId
            found = c.wstring_at(text.value)
            com.ole.CoTaskMemFree(text)
        finally:
            com.release(device)
        return found.rpartition(".")[2]
    except OSError:
        return ""
    finally:
        if com:
            com.close()


def _choose(speaker_id: str) -> None:
    sys.audit("hub.speaker", speaker_id)                        # tests stop here (evals/fake_pc.py)
    if not _WIN:
        subprocess.run(["pactl", "set-default-sink", speaker_id], capture_output=True, timeout=5)
        return
    com = _Com("{870AF99C-171D-4F9E-AF0D-E63DF40C2BC9}", "{F8679F50-850A-41CF-9C72-430F290290C8}")
    try:
        for role in range(3):                                   # sounds, music and video, calls: as the taskbar does
            com.call(13, (com.c.c_wchar_p, com.c.c_int), _PREFIX + speaker_id, role)
    finally:
        com.close()


# ------------------------------------------------------------------ the command
def _reply(text: str, buttons=(), ok: bool = True):
    from .quick import Reply
    return Reply(text, buttons=buttons, ok=ok)


def _words(text: str) -> list[str]:
    return re.findall(r"[^\W_]+", fold(text).casefold())


def matching(name: str, speakers: list[Speaker]) -> list[Speaker]:
    """The speakers this name can mean: the exact name, else those whose name has every word of it."""
    if name.startswith("id:"):
        return [s for s in speakers if s.command == f"/loa {name}"][:1]
    wanted = _words(name)
    if not wanted:
        return []
    if exact := [s for s in speakers if _words(s.name) == wanted]:
        return exact
    kind = _KINDS.get(" ".join(wanted), ())
    return [s for s in speakers if set(wanted) <= set(own := _words(s.label)) or any(k in own for k in kind)]


def _buttons(speakers: list[Speaker]) -> list:
    return [[(s.name[:30], s.command)] for s in speakers[:8] if len(f"q|{s.command}".encode()) <= 64]


def _show() -> str:
    now, connected = current(), [s for s in listing() if s.connected]
    if not connected:
        return _reply("Máy không có loa nào đang kết nối.", ok=False)
    rows = [f"- 🔊 **{s.name}** ({s.device or 'đang dùng'}), đang dùng" if s.id == now else f"- {s.label}" for s in connected]
    return _reply("Loa của máy:\n" + "\n".join(rows) + "\n\nChuyển: `/loa <tên>`", _buttons([s for s in connected if s.id != now]))


def speaker_command(arg: str, _ctx) -> str:
    if not pc.enabled():
        return _reply("Điều khiển máy đang tắt (HUB_PC=0 trong .env).", ok=False)
    if not supported():
        return _reply("Chuyển loa chưa hỗ trợ hệ điều hành này (Linux cần pactl).", ok=False)
    name = " ".join((arg or "").split()).strip("\"'`«»")
    if not name:
        return _show()
    known = listing()
    connected = [s for s in known if s.connected]
    found = matching(name, connected)
    if not found:
        if away := matching(name, [s for s in known if not s.connected]):
            which = f"**{away[0].label}**" if len(away) == 1 else f"«{name}» ({', '.join(dict.fromkeys(s.device or s.name for s in away[:4]))})"
            return _reply(f"{which} chưa kết nối với máy nên chưa chuyển được. Bật hoặc cắm nó vào rồi thử lại.", _buttons(connected), ok=False)
        return _reply(f"Không có loa «{name}». Đang có: {', '.join(s.name for s in connected) or 'không loa nào'}.", _buttons(connected), ok=False)
    if len(found) > 1:
        return _reply(f"Có {len(found)} loa giống «{name}», bạn chọn một:\n" + "\n".join(f"- {s.label}" for s in found), _buttons(found), ok=False)
    speaker, before = found[0], current()
    if speaker.id == before:
        return _reply(f"🔊 Loa đang là **{speaker.label}** rồi.")
    try:
        _choose(speaker.id)
    except (OSError, subprocess.SubprocessError) as exc:
        return _reply(f"Không chuyển được sang {speaker.label}: {exc}.", ok=False)
    if current() != speaker.id:
        return _reply(f"Đã thử chuyển sang {speaker.label} nhưng máy vẫn dùng loa cũ.", ok=False)
    old = next((s for s in known if s.id == before), None)
    return _reply(f"🔊 Đã chuyển loa sang **{speaker.label}**." + (f" Trước đó: {old.name}." if old else ""),
                  [[(f"↩ {old.name}"[:30], old.command)]] if old else [])


# ------------------------------------------------------------------ plain sentences
_OUT = r"(?:loa|dau ra(?: am thanh)?|am thanh|nhac|tieng)"
_START = r"^(?:hay |giup toi |giup minh |lam on )?"
_END = r"(?: (?:di|nhe|nha|nhen|voi|luon|giup|gium|dum|ho|cho|toi|minh|em|anh|a|ngay|lai))*$"
_MOVE = [re.compile(_START + pattern + _END) for pattern in (
    rf"(?:chuyen|doi|cho|phat|dua) (?:{_OUT} )?(?:sang|qua|ra|toi|den|thanh) (?P<sure>loa )?(?P<name>.+?)",
    r"(?:dung|xai|chon) (?P<sure>loa )(?P<name>.+?)")]
_ASK = re.compile(_START + r"(?:xem |may |toi |minh )*(?:(?:dang )?co (?:nhung |cac )?loa nao|(?:dang )?(?:dung|phat(?: ra| qua)?|xai|ra) loa nao|danh sach loa|liet ke (?:cac )?loa|(?:cac )?loa cua may)" + _END)


def natural(text: str, ctx) -> str | None:
    """Only a sentence that is nothing but this: a time, a second wish or a question about buying goes to the others."""
    plain = " ".join((text or "").split()).strip(" .!")
    folded = fold(plain).casefold()
    if len(folded.split()) > 14 or intent.refused(plain) or not pc.enabled() or not supported():
        return None
    if _ASK.fullmatch(folded.rstrip("? ")):
        return speaker_command("", ctx)
    if "?" in plain or "," in plain:
        return None
    for pattern in _MOVE:
        if found := pattern.match(folded):
            name = found["name"]
            if matching(name, listing()):
                return speaker_command(name, ctx) if found["sure"] or re.search(r"\b(?:loa|dau ra|am thanh)\b", folded[:found.start("name")]) or "tai nghe" in name else None
            # "chuyển loa sang sony": certainly about the speakers, so say which there are
            if re.match(_START + r"(?:chuyen|doi) loa (?:sang|qua)", folded) and len(name.split()) <= 3 \
                    and not re.search(r"\b(?:luc|khi|sau|phut|gio|h|\d+h|roi|va)\b", name):
                return speaker_command(name, ctx)
    return None
