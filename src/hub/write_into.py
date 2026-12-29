"""Words written into a NEW document of Notepad or Word (0 requests), and "full màn netflix", "mở tab mới" for the browser.

    "mở notepad lên rồi điền "mua sữa""      · "/viet notepad | mua sữa"      · "mở tab mới rồi ghi "mua sữa""

Never into what is open: Notepad brings back the user's own files when it starts, so a new tab is made and must be empty
before anything is written, and the text is read back afterwards. Word is asked through its own interface (COM).

``natural`` takes only words the user gave exactly: in quotes, or after "ghi/điền/gõ/nhập". "viết một bài thơ" has to be
composed: the chat agent does that and hands the text to /viet.
"""
from __future__ import annotations

import base64
import re
import time
import unicodedata

from . import browser_tab, pc, windows
from .schedules import fold

MAX_CHARS = 4000                                             # Word's text travels in a command line
RECENT = 15 * 60
NAMES = {"notepad": "Notepad", "word": "Word"}
_APP = r"(?:(?:app|ung dung|phan mem|file|trang|tai lieu|mot|1) )*(?P<app>notepad|note pad|so tay|microsoft word|ms word|word|docx?)(?: moi)?"
_LEAD = r"(?:(?:hay|ban|giup toi|giup minh|lam on|nho) )*"
_FOR = r"(?: (?:giup|cho|ho|dum)(?: (?:toi|minh|tui|em))?)?"
_WRITE = r"(?P<verb>viet|ghi|dien|go|nhap|danh|chep|soan)" + _FOR + r"(?: (?:vao(?: (?:do|day|trong do))?|len do|ra))?(?: (?:chu|dong chu|dong|cau|noi dung|la))*"
_THEN = r"(?:\s*[,;]\s*|\s+)(?:(?:va|roi|xong|sau do|de|len|ra|giup toi|cho toi|di)\s*[,;]?\s+)*"
_FULL = r"(?:mo |bat |cho |phong )?(?:to )?(?:che do )?(?:full|toan|day|kin)(?: man(?: hinh)?)?(?: (?:trang|cua so|tab|cai|man))*(?: (?:do|nay|len|di|luon|cho toi|giup toi))*"
_OPEN_THEN_WRITE = re.compile(rf"{_LEAD}(?:mo|vao|bat|dung|khoi dong|tren|trong){_FOR} {_APP}{_THEN}{_WRITE}[\s:]+(?P<text>.+)", re.DOTALL)
_WRITE_INTO = re.compile(rf"{_LEAD}{_WRITE}[\s:]+(?P<text>.+?) (?:vao|trong|ra|o|tren) {_APP}(?: (?:di|nhe|nha|giup toi|cho toi))*", re.DOTALL)
_NEW_TAB = re.compile(rf"{_LEAD}(?:mo|bat|tao|them){_FOR}(?: (?:mot|1|cai))* (?:tab|the)(?: trinh duyet)? moi(?: (?:tren|trong|o|cua) (?P<where>chrome|google chrome|trinh duyet|web|notepad|edge))?"
                      rf"(?: (?:len|ra|di|giup toi|cho toi|nhe))*(?:{_THEN}{_WRITE}[\s:]+(?P<text>.+?))?(?:{_THEN}(?P<full>{_FULL}))?", re.DOTALL)
_THEN_FULL = re.compile(rf"(?P<text>.+?){_THEN}(?P<full>{_FULL})", re.DOTALL)
_QUOTED = re.compile(r"([\"'“”«‘])(.+?)([\"'“”»’])", re.DOTALL)
# not words to copy but something to think of: the chat agent writes it
_COMPOSE = re.compile(r"(?:(?:mot|1|\d+|cac|nhung|vai|may) )?(?:bai|doan|thu|email|mail|don|ke hoach|danh sach|bao cao|cau chuyen|chuyen|truyen|tho|van|kich ban|noi dung|tom tat|loi|mau|"
                      r"code|y tuong|cong thuc|lich|hop dong|ket qua|ngay|gio|thoi tiet|gia)\b")
_VAGUE = re.compile(r"(?:.* )?(?:gi do|cai gi do|cai gi|gi day)")


def app_of(name: str) -> str:
    """"notepad", "word" or "": the program that is meant. "đọc" folds to "doc" too, but is another word."""
    said = " ".join(unicodedata.normalize("NFC", name or "").casefold().split())
    if "đ" in said:
        return ""
    found = re.fullmatch(_APP, fold(said))
    return "" if not found else "notepad" if found["app"] in {"notepad", "note pad", "so tay"} else "word"


# --------------------------------------------------------------------------- doing
def _squeeze(text: str) -> str:
    return " ".join(text.split())


def _notepad(text: str) -> int:
    """Handle of the window; PcError when it could not be done."""
    from .agents.pc import apps
    from .agents.pc.driver import Driver, PcError
    target = apps.reach("notepad")
    hand = Driver(target["handle"], target["pid"], target["known"])

    def area() -> dict:
        found = next((r for r in hand.look()["rows"] if r.get("role") in {"Document", "Edit"} and not r.get("readonly")), None)
        if found is None:
            raise PcError("không thấy vùng soạn thảo của Notepad")
        return found
    try:
        if area()["value"]:
            if not windows.show(hand.handle):
                raise PcError("máy đang khoá màn hình" if windows.locked() else "chưa đưa được Notepad lên trước")
            if not windows.press(hand.handle, "ctrl", "n"):
                raise PcError("cửa sổ khác vừa nhảy lên trước nên tôi chưa mở thẻ mới")
            time.sleep(0.8)
        page = area()
        if page["value"]:
            raise PcError("chưa mở được trang trống, nên tôi không ghi để khỏi đè lên file đang mở")
        hand.act("type", page, text.replace("\n", "\r\n"))
        if _squeeze(text)[:250] != _squeeze(area()["value"])[:250]:
            raise PcError("đã nhập nhưng đọc lại không thấy đúng chữ, bạn xem lại trên máy giúp tôi")
        return hand.handle
    finally:
        hand.close()


# A document made here is a new one, so nothing of the user can be replaced. The text comes as base64: never as code.
_WORD = r"""
$ErrorActionPreference = 'Stop'
$text = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('__TEXT__'))
try { $w = [Runtime.InteropServices.Marshal]::GetActiveObject('Word.Application') } catch { $w = New-Object -ComObject Word.Application }
$w.Visible = $true
$d = $w.Documents.Add()
$d.Content.Text = $text
$d.Activate()
$back = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes([string]$d.Content.Text))
Write-Output "$($d.ActiveWindow.Hwnd) $back"
"""


def _word(text: str) -> int:
    from .agents.pc.driver import PcError
    code, out = pc.powershell(_WORD.replace("__TEXT__", base64.b64encode(text.replace("\n", "\r").encode()).decode()), timeout=60)
    found = re.fullmatch(r"(\d+) ([\w+/=]*)", out.splitlines()[-1].strip()) if code == 0 and out else None
    if found is None:
        raise PcError("Word không nhận lệnh (chưa cài, hoặc đang mở một hộp thoại chờ bạn trả lời)")
    if _squeeze(base64.b64decode(found[2]).decode("utf-8", "replace")) != _squeeze(text):
        raise PcError("đã nhập nhưng đọc lại không thấy đúng chữ, bạn xem lại trên máy giúp tôi")
    return int(found[1])


def write(app: str, text: str, full: bool = False) -> str:
    """The reply after ``text`` was written into a new document of ``app``."""
    from .agents.pc.driver import PcError
    from .quick import Reply
    name, text = NAMES[app], text.strip()
    if not pc.enabled():
        return Reply("Điều khiển máy đang tắt (HUB_PC=0 trong .env).", ok=False)
    if not windows.supported():
        return Reply("Ghi chữ vào ứng dụng mới hỗ trợ Windows.", ok=False)
    if len(text) > MAX_CHARS:
        return Reply(f"Đoạn này dài {len(text)} ký tự, mỗi lần tôi ghi được tối đa {MAX_CHARS}.", ok=False)
    try:
        handle = {"notepad": _notepad, "word": _word}[app](text)
    except PcError as exc:
        return Reply(f"⚠️ Chưa ghi được vào {name}: {exc}.", ok=False)
    front = windows.show(handle, maximize=full)
    where = "" if front else "\n🔒 Máy đang khoá màn hình nên chưa nhìn thấy được." if windows.locked() else f"\n⚠️ {name} đang nằm sau cửa sổ khác."
    return Reply(f"📝 Đã ghi vào {'thẻ' if app == 'notepad' else 'tài liệu'} mới của {name}{', cửa sổ đã phóng to' if full and front else ''}: «{text[:200]}{'…' if len(text) > 200 else ''}»\n"
                 f"Chưa lưu thành file.{where}")


def command(arg: str, _ctx) -> str:
    """/viet notepad | <chữ>: "\\n" in the text is a new line"""
    name, bar, text = (arg or "").partition("|")
    app = app_of(name)
    if not bar or not app or not text.strip():
        return "Dùng: `/viet notepad | <chữ>` hoặc `/viet word | <chữ>`. Tôi luôn ghi vào trang mới, không đụng file đang mở."
    return write(app, text.replace("\\n", "\n"))


# --------------------------------------------------------------------------- sentences
def _exact(raw: str, verb: str) -> str | None:
    """The words to write when the user gave them exactly; None when somebody has to think of them."""
    raw = raw.strip()
    quoted = _QUOTED.fullmatch(raw.rstrip(" .!"))
    if quoted:
        return quoted[2].strip()
    said = fold(raw)
    if _QUOTED.search(raw) or verb in {"viet", "soan"} or _COMPOSE.match(said) or re.search(r"\b(?:roi|sau do|xong)\b", said):
        return None
    return raw


def _last_app() -> str:
    """The program /pc or this module worked in a moment ago: "mở tab mới" after Notepad means Notepad."""
    from .agents.pc.graph import _last
    last = _last()
    return app_of(last.get("app", "")) if time.time() - last.get("at", 0) < RECENT else ""


def _note(app: str, text: str) -> None:
    from .agents.pc.graph import _remember
    _remember({"app": app, "task": f"ghi «{text[:200]}»"}, "đã ghi vào trang mới")


def _done(app: str, text: str, full: bool = False) -> str:
    reply = write(app, text, full)
    if getattr(reply, "ok", True):
        _note(app, text)
    return reply


def parse(text: str) -> tuple[str, str, bool] | None:
    """(program, words, fill the screen) of "mở notepad rồi điền "…" rồi full màn"; words "?…": too vague to write."""
    plain = unicodedata.normalize("NFC", (text or "").strip())
    folded = fold(plain)
    if len(folded) != len(plain) or not plain or plain.startswith("/"):
        return None
    folded_line = re.sub(r"\s", " ", folded)
    for pattern in (_OPEN_THEN_WRITE, _WRITE_INTO):
        found = pattern.fullmatch(folded_line.rstrip(" .!"))
        if not found or not (app := app_of(plain[slice(*found.span("app"))])):
            continue
        at, end = found.span("text")
        full = _THEN_FULL.fullmatch(folded_line[at:end])
        if full:
            end = at + full.end("text")
        said = plain[at:end]
        if (words := _exact(said, found["verb"])) is not None and not (_VAGUE.fullmatch(fold(words)) and not _QUOTED.search(said)):
            return app, words, bool(full)
        if not _QUOTED.search(said) and _VAGUE.fullmatch(fold(said).strip(" .!")):
            return app, "?" + said.strip(" .!"), False
    return None


def _ask(app: str, said: str) -> str:
    from .quick import Reply
    command = f"/viet {app} | {said}"
    return Reply(f"Bạn muốn ghi chữ gì vào {NAMES[app]}? Nhắn tôi nội dung, ví dụ: mở {app} rồi ghi \"mua sữa\".",
                 buttons=[[(f"Ghi đúng chữ «{said[:30]}»", command)]] if len(f"q|{command}".encode()) <= 64 else [])


def natural(text: str, _ctx) -> str | None:
    from . import intent
    if not pc.enabled() or len(text or "") > MAX_CHARS or intent.no_wish(text or ""):
        return None
    if found := parse(text):
        app, words, full = found
        return _ask(app, words[1:]) if words.startswith("?") else _done(app, words, full)
    plain = unicodedata.normalize("NFC", (text or "").strip()).rstrip(" .!")
    folded = re.sub(r"\s", " ", fold(plain))
    if len(folded) != len(plain):
        return None
    if tab := _NEW_TAB.fullmatch(folded):
        words = _exact(plain[slice(*tab.span("text"))], tab["verb"]) if tab["text"] else ""
        if words is None:
            return None
        if tab["where"] == "notepad" or not tab["where"] and words and _last_app() == "notepad":
            return _done("notepad", words, bool(tab["full"])) if words else None
        return browser_tab.new(words, bool(tab["full"]))
    return browser_tab.natural(plain)


def for_chat(text: str) -> bool:
    """"mở word rồi viết một bài thơ": writing for one of these programs that somebody has to think of first."""
    folded = re.sub(r"\s", " ", fold(text or "")).strip(" .!")
    plain = unicodedata.normalize("NFC", (text or "")).strip(" .!")
    found = _OPEN_THEN_WRITE.fullmatch(folded) or _WRITE_INTO.fullmatch(folded)
    return bool(found) and len(folded) == len(plain) and bool(app_of(plain[slice(*found.span("app"))]))
