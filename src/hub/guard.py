"""The PIN and the lock of the Telegram bot: whoever holds the phone is not always its owner.

The bot answers one Telegram account and that account drives this computer. With a PIN (``/pin set`` in the terminal of
the hub, or ``hub pin set``) the things that change or show something important ask for it: running and changing code,
git, web and app agents, the screen, files (`AGENTS`, ``needs_pin``). One entry is good for HUB_PIN_HOURS (8).
Chat, research, YouTube, reminders… never ask. Without a PIN everything works as before.

* The PIN is only ever set on the computer and typed on a keypad of buttons, so it is never in the chat history.
  Only its scrypt hash is stored (guard.json in the hub's data dir).
* MAX_TRIES wrong entries in a row lock the bot; then only the computer opens it again.
* ``/lock``: the bot stops what it is doing and answers nothing until it is unlocked (PIN, or the computer). Scheduled
  runs and notices wait meanwhile.
"""
from __future__ import annotations

import functools
import hashlib
import hmac
import json
import os
import secrets
import sys
import threading
import time
from dataclasses import dataclass, field

from .quick import Reply

AGENTS = {"code", "run", "git", "pc", "web", "task", "manager"}
MAX_TRIES = 5
_LOCK = threading.RLock()
_ON_COMPUTER = "trên máy tính, trong cửa sổ Agent Hub gõ `/pin unlock`"
_HOW_TO_SET = "trên máy tính, mở Agent Hub và gõ `/pin set`"


# --------------------------------------------------------------------------- what is stored
def _file():
    from .memory.store import data_dir
    return data_dir() / "guard.json"


def _load() -> dict:
    path = _file()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {"locked": True, "hard": True}
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):            # damaged: closed, not open
        return {"locked": True, "hard": True}


def _save(**changes) -> None:
    with _LOCK:
        data = {**_load(), **changes}
        path = _file()
        part = path.with_suffix(".tmp")
        part.write_text(json.dumps(data), encoding="utf-8")
        os.replace(part, path)


def _hash(pin: str, salt: str) -> str:
    return hashlib.scrypt(pin.encode(), salt=bytes.fromhex(salt), n=2 ** 14, r=8, p=1).hex()


def hours() -> float:
    try:
        return min(max(float(os.getenv("HUB_PIN_HOURS", "8")), 0.1), 24 * 7)
    except ValueError:
        return 8.0


def has_pin() -> bool:
    return bool(_load().get("hash"))


def locked() -> bool:
    return bool(_load().get("locked"))


def only_computer() -> bool:
    """Locked, and the PIN cannot open it (too many wrong tries, or there is none)."""
    data = _load()
    return bool(data.get("locked") and (data.get("hard") or not data.get("hash")))


def open_until() -> float:
    """The PIN was entered and counts until then (0 = it did not, or not any more)."""
    until = float(_load().get("until") or 0)
    return until if time.time() < until <= time.time() + hours() * 3600 + 60 else 0


def bad_pin(pin: str) -> str:
    """Why this cannot be the PIN ('' = fine)."""
    if not pin.isascii() or not pin.isdigit() or not 4 <= len(pin) <= 12:
        return "Mã PIN gồm 4 đến 12 chữ số."
    steps = {int(b) - int(a) for a, b in zip(pin, pin[1:])}
    return "Mã PIN dễ đoán quá (0000, 1234…), chọn mã khác." if steps <= {0} or steps <= {1} or steps <= {-1} else ""


def set_pin(pin: str) -> None:
    salt = secrets.token_hex(16)
    _save(hash=_hash(pin, salt), salt=salt, tries=0, until=0)


def lock(hard: bool = False) -> None:
    _save(locked=True, hard=hard, until=0)


def unlock() -> None:
    """From the computer."""
    _save(locked=False, hard=False, tries=0)


def enter(pin: str) -> tuple[bool, str]:
    """The PIN typed in Telegram: (right, what to say)."""
    with _LOCK:
        data = _load()
        if not data.get("hash"):
            return False, f"Chưa đặt mã PIN: {_HOW_TO_SET}."
        if data.get("hard"):
            return False, f"🔒 Bot đã khoá vì sai mã PIN {MAX_TRIES} lần. Mở lại {_ON_COMPUTER}."
        if hmac.compare_digest(_hash(pin, data["salt"]), data["hash"]):
            until = time.time() + hours() * 3600
            _save(tries=0, locked=False, until=until)
            return True, f"🔓 Đúng mã PIN, dùng được tới {time.strftime('%H:%M %d/%m', time.localtime(until))}."
        tries = int(data.get("tries") or 0) + 1
        _save(tries=tries)
        if tries >= MAX_TRIES:
            lock(hard=True)
            return False, f"🔒 Sai {MAX_TRIES} lần: bot đã khoá. Mở lại {_ON_COMPUTER}."
        return False, f"Sai mã PIN, còn {MAX_TRIES - tries} lần."


# --------------------------------------------------------------------------- who has to enter it
class Ask(Reply):
    """"Enter the PIN": the interface shows a keypad and then runs ``again`` (a command, or an answer) itself."""

    again: str

    def __new__(cls, again: str, text: str = ""):
        self = super().__new__(cls, text or f"🔐 Cần mã PIN để chạy: {' '.join(again.split())[:80]}", ok=False)
        self.again = again
        return self

    def with_text(self, text: str) -> "Ask":
        return Ask(self.again, text)


def blocks(ctx) -> bool:
    """This chat has to enter the PIN first."""
    return getattr(ctx, "interface", "") == "telegram" and has_pin() and not open_until()


def blocks_agent(name: str) -> bool:
    from .act import current
    return name in AGENTS and blocks(current())


def needs_pin(command: str):
    """For the function behind a quick command (arg, ctx): also protects the sentences and the chat agent calling it."""
    def wrap(run):
        @functools.wraps(run)
        def guarded(arg, ctx, *args, **kwargs):
            return Ask(f"/{command} {arg or ''}".strip()) if blocks(ctx) else run(arg, ctx, *args, **kwargs)
        return guarded
    return wrap


def hint() -> str:
    """Said once, under the first answer that a PIN would have protected."""
    if has_pin() or _load().get("hinted"):
        return ""
    _save(hinted=True)
    return ("\n\n💡 Ai cầm điện thoại của bạn cũng ra lệnh được cho máy tính qua bot này. Nên đặt mã PIN: "
            f"{_HOW_TO_SET}. Cần khoá bot ngay: /lock")


# --------------------------------------------------------------------------- commands
def is_lock_word(text: str) -> bool:
    from .schedules import fold
    return fold(" ".join((text or "").split())).strip(" .!") in {"khoa bot", "khoa bot lai", "khoa bot ngay", "lock bot"}


def lock_command(_arg: str, _ctx) -> str:
    from . import cancel
    lock()
    stopped = cancel.stop() is not None
    return ("🔒 Đã khoá bot" + (" và dừng việc đang chạy" if stopped else "") + ". Từ giờ bot không trả lời và không làm gì. Mở lại: "
            + ("/pin, hoặc " if has_pin() else "") + _ON_COMPUTER + ".")


def status() -> str:
    if locked():
        return "🔒 Bot Telegram đang khoá" + (f" (sai mã PIN {MAX_TRIES} lần)" if _load().get("hard") else "") + "."
    if not has_pin():
        return f"Chưa đặt mã PIN. Đặt mã: {_HOW_TO_SET}."
    until = open_until()
    return ("🔐 Có mã PIN. " + (f"Đang mở tới {time.strftime('%H:%M %d/%m', time.localtime(until))}." if until
                                 else "Việc quan trọng (code, git, web, màn hình, thư, file) sẽ hỏi mã."))


def pin_command(arg: str, ctx) -> str:
    """/pin. In Telegram: enter it. On the computer: set | off | unlock."""
    if getattr(ctx, "interface", "") in {"telegram", "schedule"}:
        if not has_pin() or only_computer():
            return status() + (f" Mở lại {_ON_COMPUTER}." if locked() else "")
        return status() if open_until() and not locked() else Ask("", "🔐 Nhập mã PIN rồi bấm OK.")
    return _on_computer((arg or "").split(), getattr(ctx, "interface", "cli") == "cli")


def _on_computer(args: list[str], terminal: bool, ask=None) -> str:
    what = (args or [""])[0].casefold()
    if what == "unlock":
        unlock()
        return "🔓 Đã mở khoá bot Telegram."
    if what == "lock":
        return lock_command("", None)
    if what not in {"set", "off"}:
        return status() + "\nLệnh: /pin set (đặt hoặc đổi mã) · /pin off (bỏ mã) · /pin unlock (mở khoá bot) · /lock (khoá bot)"
    if not terminal:
        return "Đặt mã PIN trong cửa sổ dòng lệnh của Agent Hub: gõ /pin set ở đó."
    if what == "off":
        _save(hash="", salt="", until=0, tries=0)
        return "Đã bỏ mã PIN."
    if ask is None:
        from getpass import getpass as ask
    pin = ask("Mã PIN mới (4-12 chữ số, không hiện khi gõ): ").strip()
    if why := bad_pin(pin):
        return why
    if ask("Gõ lại mã PIN: ").strip() != pin:
        return "Hai lần gõ không giống nhau, chưa đổi gì."
    set_pin(pin)
    return f"✅ Đã đặt mã PIN. Trên Telegram, việc quan trọng sẽ hỏi mã này, mỗi lần nhập dùng được {hours():g} giờ."


def main(argv: list[str]) -> int:
    """`hub pin [set | off | unlock | lock]`"""
    try:
        print(_on_computer(argv, sys.stdin.isatty()))
    except (EOFError, KeyboardInterrupt):
        print("\nChưa đổi gì.")
    return 0


# --------------------------------------------------------------------------- the keypad
@dataclass
class Press:
    toast: str = ""                     # shown over the chat for a moment
    alert: bool = False
    text: str = ""                      # replaces the keypad ("" = it stays)
    run: object = None                  # what was waiting for the PIN


@dataclass
class Pad:
    """Keypads waiting for a PIN. The digits stay in this process: Telegram only sees which buttons exist."""

    waiting: dict[str, list] = field(default_factory=dict)          # token → [digits, what to run afterwards]

    def open(self, run=None) -> list[list[tuple[str, str]]]:
        """Rows of (label, callback data)."""
        while len(self.waiting) >= 20:
            self.waiting.pop(next(iter(self.waiting)))
        token = secrets.token_hex(4)
        self.waiting[token] = ["", run]
        keys = [["1", "2", "3"], ["4", "5", "6"], ["7", "8", "9"], ["⌫", "0", "OK"], ["Huỷ"]]
        return [[(key, f"p|{token}|{key}") for key in row] for row in keys]

    def press(self, data: str) -> Press:
        _p, token, key = (data.split("|") + ["", ""])[:3]
        entry = self.waiting.get(token)
        if entry is None:
            return Press(text="Bàn phím này đã cũ. Gửi /pin hoặc gửi lại yêu cầu.")
        if key == "Huỷ":
            del self.waiting[token]
            return Press(text="Đã huỷ, không làm gì.")
        if key == "⌫":
            entry[0] = entry[0][:-1]
        elif key.isdigit() and len(entry[0]) < 12:
            entry[0] += key
        elif key == "OK" and entry[0]:
            typed, entry[0] = entry[0], ""
            right, said = enter(typed)
            if right or locked():
                del self.waiting[token]
                return Press(text=said, run=entry[1] if right else None)
            return Press(said, alert=True)
        return Press("●" * len(entry[0]) or "Chưa có số nào")
