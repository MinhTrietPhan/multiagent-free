"""Open windows of this computer: bring one to the front, close one (0 requests).

    "đưa zalo lên màn hình" · "chuyển sang word" · "đóng chrome" · "tắt cái đang mở trên màn hình"

Closing is the X button, never a kill: a program with unsaved work asks on the screen, and the reply says so because the
window is looked for again afterwards.
"""
from __future__ import annotations

import re
import time

from . import intent, pc, windows
from .schedules import fold

WAIT = 4
_CURRENT = re.compile(r"(?:cai |cua so |trang |ung dung |app )*(?:hien tai|dang mo|dang hien|nay|do|tren cung|truoc mat)?(?: ?(?:o |tren )*(?:man hinh|truoc))?(?: hien tai)?")
_BROWSER = {"trinh duyet", "browser", "trinh duyet web"}
_ALIAS = {"chrome": "google chrome", "edge": "msedge", "word": "winword", "microsoft word": "winword", "powerpoint": "powerpnt", "vscode": "code", "vs code": "code",
          "visual studio code": "code", "may tinh bo tui": "calculatorapp", "file explorer": "explorer"}


def is_current(name: str) -> bool:
    name = fold(name).strip()
    return bool(name) and _CURRENT.fullmatch(name) is not None and not re.fullmatch(r"(?:(?:cai|o|tren) )*man hinh", name)   # "tắt màn hình"


def _is_program(name: str, program: str) -> bool:
    name, program = (re.sub(r"[^a-z0-9]", "", fold(x)) for x in (_ALIAS.get(name, name), program))
    return len(name) > 2 and len(program) > 2 and (program.startswith(name) or name.endswith(program) or name.startswith(program))


def find(name: str, shown: list[windows.Window]) -> list[windows.Window]:
    from .opener import BROWSERS
    from .status import _matches
    wanted = fold(name).strip()
    if re.sub(r" hien tai$", "", wanted) in _BROWSER:
        return [w for w in shown if w.program in BROWSERS][:1]                     # the one nearest the front
    programs = [w for w in shown if _is_program(wanted, w.program)]                 # "chrome" is the program, not a page about it
    return programs or [w for w in shown if len(wanted) > 2 and _matches(wanted, w.title)]


def _ready() -> str:
    if not pc.enabled():
        return "Điều khiển máy đang tắt (HUB_PC=0 trong .env)."
    return "" if windows.supported() else "Điều khiển cửa sổ mới hỗ trợ Windows."


def show_command(arg: str, _ctx, listing=None) -> str:
    from .quick import Reply
    if problem := _ready():
        return Reply(problem, ok=False)
    if not arg.strip():
        return "Dùng: `/show <tên ứng dụng>`, ví dụ `/show zalo`."
    found = find(arg, (listing or windows.open_windows)())
    if not found:
        return Reply(f"Không thấy cửa sổ nào của «{arg}» đang mở. Mở ứng dụng: `/app {arg}`.", ok=False)
    if windows.show(found[0].handle):
        return f"🪟 «{found[0].title[:80]}» đang ở trên màn hình."
    return Reply("🔒 Máy đang khoá màn hình." if windows.locked() else f"⚠️ Chưa đưa được «{found[0].title[:80]}» lên trước.", ok=False)


def close_command(arg: str, ctx, listing=None) -> str:
    from .quick import Reply
    listing = listing or windows.open_windows
    if problem := _ready():
        return Reply(problem, ok=False)
    arg = arg.strip()
    if not arg:
        return "Dùng: `/close <tên ứng dụng>` hoặc `/close hiện tại` (cửa sổ đang ở trên màn hình)."
    shown = listing()
    if found := re.fullmatch(r"id:(\d+)", arg):                                    # a button of the list below
        targets = [w for w in shown if w.handle == int(found.group(1))]
    elif is_current(arg):
        if ctx is not None and ctx.at_computer:
            return Reply("Cửa sổ đang ở trước là cửa sổ bạn đang gõ. Nói tên ứng dụng cần đóng giúp tôi, ví dụ «đóng chrome».", ok=False)
        targets = [w for w in shown if w.handle == windows.front()] or [w for w in shown if not w.minimized][:1]
    else:
        targets = find(arg, shown)
    if not targets:
        return Reply(f"Không thấy cửa sổ nào của «{arg}» đang mở.", ok=False)
    if len(targets) > 1:
        return Reply(f"Có {len(targets)} cửa sổ khớp «{arg}», bấm cái cần đóng:",
                     buttons=[[(w.title[:45], f"/close id:{w.handle}")] for w in targets[:8]])
    target = targets[0]
    windows.close(target.handle)
    end = time.monotonic() + WAIT
    while time.monotonic() < end:
        if all(w.handle != target.handle for w in listing()):
            return f"✖ Đã đóng «{target.title[:80]}»."
        time.sleep(0.25)
    windows.show(target.handle)
    return Reply(f"⚠️ Đã bấm đóng «{target.title[:80]}» nhưng cửa sổ vẫn còn; có thể nó đang hỏi lưu file. Nhắn «chụp màn hình» để xem.", ok=False)


_CLOSE = re.compile(r"^(?:(?:hay|ban|lam on) )*(?:dong|tat|thoat|close)(?: (?:giup|ho|gium)(?: (?:toi|minh))?)?(?: (?:cua so|ung dung|app|phan mem))? (?P<name>.+?)(?: (?:di|giup toi|ho toi|nhe|luon|lai|giup|voi))*$")
_SHOW = re.compile(r"^(?:(?:hay|ban|lam on) )*(?:dua|keo|mang|hien|cho)(?: cua so| ung dung)? (?P<a>.+?) (?:len|ra)(?: tren| ngoai| phia)? (?:man hinh|truoc|tren cung)(?: (?:di|giup toi|nhe))*$"
                   r"|^chuyen (?:sang|qua|ve)(?: cua so| ung dung)? (?P<b>.+?)(?: (?:di|giup toi|nhe))*$")


_CLOSE_ALL = re.compile(r"^(?:(?:hay|ban|lam on) )*(?:dong|tat|thoat|close)(?: (?:giup|ho|gium)(?: (?:toi|minh))?)? (?:het|tat ca|toan bo)(?: (?:cac|may|nhung|tat ca))*"
                        r"(?: (?P<what>(?:cai|cua so|ung dung|app|phan mem|chuong trinh|thu)(?: (?:cua so|ung dung|app))?(?: (?:dang|mo|chay|hien|tren may|tren man hinh|dang mo))*|dang mo))?"
                        r"(?: (?:di|giup toi|ho toi|nhe|luon|giup|lai))*(?:,? (?:ngoai tru|tru|chi (?:chua|giu)(?: lai)?|chua(?: lai)?|giu(?: lai)?)(?: (?:lai|cai|moi|ra))* (?P<keep>.+?))?(?: (?:di|giup toi|nhe|luon|ra|lai|thoi))*$")
_HUB = "Agent Hub"                                                                  # the hub's own window: this answer would go with it


def _close_all(keep: str, ctx, listing) -> str:
    """Every window gets its X, but the ones to keep; what is still there afterwards is told by name."""
    from .quick import Reply
    shown = [w for w in listing() if not w.title.startswith(_HUB)]
    names = [n for n in re.split(r"\s*,\s*(?:va )?| (?:va|voi|cung) ", keep) if n]
    kept = [find(n, shown) for n in names]
    if missing := [n for n, found in zip(names, kept) if not found]:
        return Reply(f"Không thấy cửa sổ nào của «{', '.join(missing)}» nên tôi chưa đóng gì. Đang mở: {', '.join(sorted({w.program for w in shown})) or 'không có gì'}.", ok=False)
    stays = {w.program for found in kept for w in found}
    targets = [w for w in shown if w.program not in stays and not (ctx is not None and ctx.at_computer and w.handle == windows.front())]
    if not targets:
        return "Không còn cửa sổ nào khác để đóng."
    for window in targets:
        windows.close(window.handle)
    end, left = time.monotonic() + WAIT, targets
    while left and time.monotonic() < end:
        still = {w.handle for w in listing()}
        left = [w for w in targets if w.handle in still]
        if left:
            time.sleep(0.25)
    count = lambda many: ", ".join(dict.fromkeys(w.program for w in many))  # noqa: E731
    gone = [w for w in targets if w not in left]
    lines = [f"✖ Đã đóng {len(gone)} cửa sổ: {count(gone)}." if gone else "", f"Giữ lại: {', '.join(sorted(stays))}." if stays else "",
             f"⚠️ Còn mở: {count(left)}; có thể đang hỏi lưu file. Nhắn «chụp màn hình» để xem." if left else ""]
    return Reply("\n".join(filter(None, lines)), ok=not left)


def natural(text: str, ctx, listing=None) -> str | None:
    """Only for a program that has a window now (or "cái đang mở"), so "tắt thông báo" or "đóng issue" go on."""
    from .opener import _NOT_OURS, _QUESTION
    folded = fold(" ".join((text or "").split())).strip(" .!")
    if not folded or "?" in text or len(folded.split()) > 12 or _NOT_OURS.search(folded) or _QUESTION.search(folded) or intent.no_wish(text) or _ready():
        return None
    if (found := _CLOSE_ALL.match(folded)) and (found["what"] or found["keep"]):
        return _close_all(found["keep"] or "", ctx, listing or windows.open_windows)
    if found := _CLOSE.match(folded):
        name, run = found["name"], close_command
        if is_current(name) and re.search(r"hien tai|dang|man hinh|cua so|tren cung", name):      # "tắt cái đó": of what? chat knows
            return run("hiện tại", ctx, listing)
    elif found := _SHOW.match(folded):
        name, run = found["a"] or found["b"], show_command
    else:
        return None
    if len(name.split()) > 4 or not (found := find(name, (listing or windows.open_windows)())):
        return None
    if not any(_is_program(name, w.program) for w in found) and re.sub(r" hien tai$", "", name) not in _BROWSER:
        return None                                                                # only a word of some title: not sure enough
    return run(name, ctx, listing)
