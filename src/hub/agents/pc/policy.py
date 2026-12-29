"""What the PC Agent may do in a program by itself, what it asks first, what only the user does. Plain code: the model
proposes, these rules decide, and nothing shown in a window can change them."""
from __future__ import annotations

import re

from ...schedules import fold
from ..web.policy import _PAY, _SSO, ASK, OK, USER

# Programs the agent never drives → what to use instead. A terminal or a file window would let words read in some
# window turn into commands; a browser holds every account the user is signed in to.
_BROWSERS = {"chrome", "msedge", "firefox", "brave", "opera", "coccoc", "browser", "vivaldi"}
_SHELLS = {"cmd", "powershell", "pwsh", "windowsterminal", "wt", "conhost", "mintty", "git-bash", "wsl", "regedit", "mmc", "taskmgr", "code", "cursor"}
_VAULTS = re.compile(r"1password|bitwarden|keepass|lastpass|dashlane|authenticator|wallet|exodus|electrum|metatrader|terminal64")

_RISKY = re.compile(
    r"\b(?:xoa|go bo|go cai dat|lam trong|dat lai|ghi de|khoi phuc|delete|remove|erase|clear all|uninstall|format|reset|overwrite|replace all|discard|"
    r"gui|nop|send|submit|dang (?:bai|tin|video|binh luan|len|ngay)|post|publish|upload|tai len|cong khai|len lich|schedule|"
    r"xac nhan|confirm|duyet|approve|dong y|chap nhan|agree|accept|cho phep|allow|grant|authorize|"
    r"huy (?:lich|dang ky|lien ket|ket noi)|ngat ket noi|disconnect|unlink|dang xuat|log ?out|sign ?out|thoat|exit|quit|"
    r"khoi dong lai|restart|shut ?down|cai dat ngay|install|chia se|share|goi (?:dien|thoai|video)|call|ket ban|chan|block|chuyen tiep|forward)\b")
# starts something long or costly, or clears more than one can see: in any program, not only in the ones with a profile
_BIG = re.compile(
    r"\b(?:don (?:o dia|dep|rac|sach|bo nho)|lam sach|giai phong|clean ?up|clean(?= |$)|empty|purge|wipe|"
    r"de (?:app|may|ai|he thong) (?:tu )?(?:dong )?lam|chay (?:tat ca|het|hang loat)|run all|xuat (?:video|tat ca|hang loat)|export all|"
    r"(?:bat dau|start) (?:lam|xuat|render\w*|ghi|quay|phat|tai|chay|dao tao|recording|streaming|virtual camera|training|mining)|"
    r"render (?:image|animation|video|all|hinh|anh)|phat truc tiep|go live|livestream|nang cap|upgrade)\b")
_SECRET = re.compile(r"\b(?:mat khau|password|passcode|otp|ma (?:xac minh|xac thuc|pin)|pin|cvv|cvc|so the|card number|so tai khoan|account number|"
                     r"cccd|cmnd|can cuoc|ho chieu|passport|api ?key|secret|token|khoa (?:api|gemini|pexels|pixabay))\b")
_SEARCH = re.compile(r"\b(?:tim|search|find|filter|loc)\b")
_PRESSED = {"Button", "MenuItem", "Hyperlink", "SplitButton", "Group", "Custom"}


def refuse(program: str) -> str:
    """Why this program is not driven; '' when it may be."""
    name = fold(program)
    if name in _BROWSERS:
        return "Trình duyệt đang giữ mọi tài khoản của bạn nên tôi không điều khiển nó theo cách này. Việc trên web: dùng `/web <việc>`."
    if name in _SHELLS:
        return "Tôi không điều khiển cửa sổ dòng lệnh, trình sửa code hay công cụ hệ thống. Dùng `/run` để chạy lệnh, `/code` để sửa code."
    if name == "explorer":
        return "Tôi không điều khiển cửa sổ thư mục. Tìm và gửi file: `/find <tên file>`."
    if re.search(r"immersivecontrolpanel|systemsettings|sechealthui", name):
        return "Cài đặt và phần bảo mật của Windows thì bạn tự chỉnh, tôi không bấm trong đó. Âm lượng, độ sáng, wifi, bluetooth: cứ nhắn tôi."
    if _VAULTS.search(name):
        return "Tôi không điều khiển ứng dụng giữ mật khẩu, ví hoặc giao dịch."
    return ""


def words(element: dict) -> str:
    return " ".join(fold(element.get("name", "")).split())


def judge(do: str, element: dict | None, text: str, profile: dict, big: bool = False) -> tuple[str, str]:
    """(OK | ASK | USER, why). ``big``: the model itself says that this starts something long, costly or hard to undo. It can
    only add a question, never take one away."""
    if do in {"wait", "scroll"}:
        return OK, ""
    if do == "press":
        if text.casefold() != "enter" or element and _SEARCH.search(words(element)):
            return OK, ""
        return ASK, "nhấn Enter" + (f" ở ô «{element['name']}»" if element else "")
    if element is None:
        return OK, ""                                   # the driver refuses it
    name = words(element)
    if element.get("secret") or do == "type" and _SECRET.search(name):
        return USER, f"ô «{element['name']}» là mật khẩu, khoá, mã xác minh hoặc giấy tờ"
    if do == "type" and element["role"] == "Document" and element.get("value"):
        return ASK, f"thay toàn bộ chữ đang có trong «{element['name']}» bằng chữ mới"       # typing replaces: this may be a file of theirs
    if do in {"type", "select"}:
        return OK, ""
    for pattern, why in profile.get("ask", {}).items():
        if re.fullmatch(pattern, name):
            return ASK, why
    if any(re.fullmatch(pattern, name) for pattern in profile.get("free", ())):
        return OK, ""
    if element["role"] in _PRESSED or do in {"check", "uncheck"}:
        if _PAY.search(name):
            return USER, f"«{element['name']}» là bước mua hoặc thanh toán"
        if _SSO.search(name):
            return USER, f"«{element['name']}» dùng tài khoản của bạn để đăng nhập"
        if _RISKY.search(name):
            return ASK, f"{'tick' if do == 'check' else 'bỏ tick' if do == 'uncheck' else 'bấm'} «{element['name']}»"
        if _BIG.search(name):
            return ASK, f"bấm «{element['name']}» (có thể chạy lâu, tốn hạn mức hoặc khó lấy lại)"
    if big:
        return ASK, f"bấm «{element['name']}» (có thể chạy lâu, tốn hạn mức hoặc khó lấy lại)"
    return OK, ""
