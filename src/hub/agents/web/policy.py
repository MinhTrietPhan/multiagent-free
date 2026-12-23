"""What the Web Agent may do by itself, what it must ask first, and what only the user can do. Plain code: the model
proposes actions, these rules decide, and nothing written on a page can change them."""
from __future__ import annotations

import re

from ...schedules import fold

OK, ASK, USER = "ok", "ask", "user"          # USER: the agent never does it; the user takes over in the window

# Words on a button or link (folded: no accents, lower case)
_PAY = re.compile(r"\b(?:thanh toan|dat hang|mua ngay|mua hang|dat coc|nap tien|chuyen (?:tien|khoan)|rut tien|tra tien|dat mua|"
                  r"pay(?: now)?|place (?:your )?order|buy(?: it)? now|purchase|checkout|check out|donate|ung ho|subscribe now|"
                  r"transfer|withdraw|deposit|dat lenh|khop lenh|trade|bet|dat cuoc)\b")
_SSO = re.compile(r"\b(?:continue|sign ?in|log ?in|sign ?up|tiep tuc|dang nhap|dang ky) (?:with|bang|voi|qua) (?!email|so dien thoai|phone)")
_SEND = re.compile(r"\b(?:gui|nop|dang ky|dang bai|dang tin|dang binh luan|xac nhan|hoan tat|hoan thanh|dong y|chap nhan|dat lich|dat ban|"
                   r"dat cho|dat ve|dat phong|giu cho|ung tuyen|binh luan|tra loi|thich|theo doi|chia se|xoa|huy|go bo|dang xuat|luu|cap nhat|"
                   r"tham gia|submit|send|post|publish|confirm|register|sign ?up|apply|book|reserve|complete|finish|agree|accept|"
                   r"comment|reply|like|follow|share|delete|remove|cancel|unsubscribe|log ?out|sign ?out|save|update|join)\b")
# Buttons that only move around the page or the form
_MOVE = re.compile(r"^(?:tiep(?: tuc| theo)?|ke tiep|buoc tiep(?: theo)?|quay lai|tro (?:lai|ve)|truoc|sau|dong(?: lai)?|tim(?: kiem)?|loc|ap dung|xem(?: .*)?|"
                   r"mo(?: .*)?|chon(?: .*)?|them(?: .*)?|tang|giam|hien(?: .*)?|an(?: bot)?|menu|next(?: .*)?|continue|back|previous|prev|close|search|"
                   r"filter|show(?: .*)?|view(?: .*)?|open(?: .*)?|select(?: .*)?|choose(?: .*)?|add(?: .*)?|more|less|expand|collapse|"
                   r"bo qua|skip|tu choi(?: .*)?|reject(?: .*)?|decline(?: .*)?|only necessary.*|chi (?:cookie )?can thiet.*|\d{1,2}|[<>+×x\-‹›«»…]+|)$")
_REFUSE_COOKIES = re.compile(r"\b(?:tu choi|reject|decline|necessary|can thiet)\b")
_CONSENT = re.compile(r"\b(?:dong y|chap nhan|dieu khoan|chinh sach|cam ket|cam doan|agree|accept|terms|consent|policy)\b")


def _words(element: dict) -> str:
    return " ".join(fold(element.get("name", "")).split())


def judge(do: str, element: dict | None, text: str, page: dict, typed: bool) -> tuple[str, str]:
    """(OK | ASK | USER, why). ``typed``: the agent has filled something other than a search box on this site."""
    if do in {"goto", "scroll", "back", "wait"}:
        return OK, ""
    if do == "press" and (text or "").casefold() != "enter":
        return OK, ""
    if element is None:
        return (ASK, "nhấn Enter") if do == "press" and typed else (OK, "")
    name = _words(element)
    if element.get("secret") and do in {"type", "select", "press"}:
        return USER, f"ô «{element['name'] or 'bí mật'}» là mật khẩu, mã xác minh, số thẻ hoặc giấy tờ"
    if element.get("file"):
        return USER, "trang cần chọn file từ máy"
    if do in {"type", "select"}:
        return OK, ""
    if do == "uncheck":
        return OK, ""
    if do == "check" or element["role"] in {"checkbox", "radio", "switch"}:
        return (ASK, f"tick «{element['name']}»") if _CONSENT.search(name) else (OK, "")
    if do == "press":                                   # Enter in a field sends its form
        return (OK, "") if element.get("search") or not (element.get("in_form") or typed) else (ASK, "nhấn Enter để gửi form")
    if _PAY.search(name) and not name.startswith(("xem ", "huong dan", "view ")):
        return USER, f"«{element['name']}» là bước đặt mua hoặc thanh toán"
    if _SSO.search(name):
        return USER, f"«{element['name']}» dùng tài khoản của bạn để đăng nhập"
    if element.get("search"):
        return OK, ""
    if element.get("submit") and page.get("password"):
        return USER, "trang đăng nhập cần mật khẩu của bạn"
    if _REFUSE_COOKIES.search(name):
        return OK, ""
    if element.get("submit") and not _MOVE.fullmatch(name):
        return ASK, f"bấm «{element['name'] or 'nút gửi'}»"
    link = element["role"] in {"link", "menuitem"}
    if not (link and element.get("acts")) and element["role"] in {"link", "tab", "option", "menuitem", "combobox", "textbox", "select", "listbox"}:
        # a link normally only opens a page; "Đăng ký" in a menu does too, "Huỷ đăng ký" and "Xác nhận" may act at once.
        # After something was filled in, a link called "Gửi" is no menu any more.
        risky = link and (typed and _SEND.search(name) or re.search(
            r"\b(?:xoa|huy|dang xuat|xac nhan|dong y|unsubscribe|delete|remove|log ?out|sign ?out|cancel|confirm|agree)\b", name))
        return (ASK, f"bấm «{element['name']}»") if risky else (OK, "")
    if _SEND.search(name) and not element.get("popup"):
        return ASK, f"bấm «{element['name']}»"
    if typed and not element.get("popup") and not _MOVE.fullmatch(name):
        return ASK, f"bấm «{element['name']}»"
    return OK, ""


def from_user(value: str, request: str) -> bool:
    """Is this value something the user wrote (the request or an answer)? If not, the approval says the AI chose it."""
    squash = lambda s: re.sub(r"[\W_]+", "", fold(s))  # noqa: E731
    return not squash(value) or squash(value) in squash(request)
