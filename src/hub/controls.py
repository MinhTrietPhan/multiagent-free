"""The computer itself, by a command or a plain sentence (0 requests). ``machine.py`` holds the acts, this file the words.

    /set độ sáng 50 | mic tắt | giao diện tối | bluetooth bật | không ngủ 2h | tiếng chrome 30 | cài đặt wifi | thùng rác
    /info mạng | tốc độ mạng | cpu
    /win desktop | to <app> | nhỏ <app> | trái <app> | phải <app> | kia <app> | đôi <app>, <app>
    /clip [chữ]      what is on the clipboard, or put this there
    /key enter | ctrl+s | gõ <chữ>       into the window in front
    /record [giây]   a video of the screen          /kill <app>      end a program that hangs

One reader (``read``) serves both: a sentence is accepted only when the whole of it is one of these wishes, so
"giảm độ sáng của ảnh trong trang web" goes on to the agents. What cannot be undone gets a button first.
"""
from __future__ import annotations

import re
import time
from datetime import datetime

from . import guard, intent, machine, pc, windows
from .machine import MachineError
from .schedules import fold

MAX_RECORD, DEFAULT_RECORD, DEFAULT_AWAKE = 120, 10, 2 * 3600
_LEAD = re.compile(r"^(?:(?:hay|ban|giup (?:toi|minh)|lam on|nho|cho (?:toi|minh)|ok|gio|bay gio) )+")
_TAIL = re.compile(r"(?: (?:di|nhe|nha|nhen|voi|luon|giup|gium|dum|ho|cho|toi|minh|em|anh|a|ngay|thoi|duoc khong|dc khong|coi|xem|nao|lai di))+$")


def _reply(text: str, buttons=(), ok: bool = True, files=()):
    from .quick import Reply
    return Reply(text, files=files, buttons=buttons, ok=ok)


def _ready() -> str:
    if not pc.enabled():
        return "Điều khiển máy đang tắt (HUB_PC=0 trong .env)."
    return "" if machine.supported() else "Việc này mới hỗ trợ Windows."


def _safe(run, *args):
    if problem := _ready():
        return _reply(problem, ok=False)
    try:
        return run(*args)
    except MachineError as exc:
        return _reply(f"Chưa làm được: {exc}.", ok=False)


def _confirm(ctx, text: str, label: str, command: str):
    return _reply(text + ("" if ctx is not None and ctx.shows_buttons else f"\nĐồng ý thì gõ: `{command}`"), [[(f"✅ {label}", command)]])


# --------------------------------------------------------------------------- the words
_PERCENT = r"(?P<n>\d{1,3}) ?(?:%|phan tram)?"
_SCREEN = r"(?: (?:cua )?(?:man hinh|may(?: tinh)?|laptop))*"
_APP = r"(?P<app>[\w .+-]{2,30}?)"
_NOT_APP = re.compile(r"^(?:video|nhac|youtube|yt|phim|bai(?: hat)?|clip|tv|tivi|may|may tinh|loa|mic|micro|anh|viet|on|thong bao|chuong|no|di|len|xuong|lai|nho|to|bot|them|con|toi da|\d.*)\b")
_PAGES = {"wifi": "network-wifi", "mang": "network-status", "bluetooth": "bluetooth", "am thanh": "sound", "man hinh": "display", "do phan giai": "display", "pin": "batterysaver",
          "thong bao": "notifications", "cap nhat": "windowsupdate", "windows update": "windowsupdate", "ung dung": "appsfeatures", "may in": "printers", "chuot": "mousetouchpad",
          "ban phim": "typing", "ngon ngu": "regionlanguage", "ngay gio": "dateandtime", "hinh nen": "personalization-background", "luu tru": "storagesense", "ung dung mac dinh": "defaultapps",
          "tai khoan": "accounts", "vpn": "network-vpn", "nguon": "powersleep", "khoi dong cung may": "startupapps", "ung dung khoi dong": "startupapps"}
_PAGE = "|".join(sorted(map(re.escape, _PAGES), key=len, reverse=True))
# (what, pattern); the first that fits the whole sentence
_WISHES: list[tuple[str, re.Pattern]] = [(name, re.compile(pattern)) for name, pattern in [
    ("bright", rf"(?:(?P<way>tang|giam|chinh|dat|de|ha|cho|set)(?: len| xuong)? )?(?:do sang|brightness){_SCREEN}(?: (?P<to>xuong|len|con|toi|ve|la|o muc|thanh|bang)*)?(?: ?(?:con|toi|muc) )? ?(?:{_PERCENT}|(?P<max>toi da|max|cao nhat|het co)|(?P<min>toi thieu|thap nhat|min))?(?P<bit> (?:mot )?(?:chut|ti|it|xiu)(?: nua)?)?(?: (?:len|xuong|nua))*"),
    ("bright_up", r"(?:lam |cho |de )?man hinh(?: may(?: tinh)?)?(?: (?:hoi|dang|bi))* (?:toi qua|sang (?:len|hon))"),
    ("bright_down", r"(?:lam |cho |de )?man hinh(?: may(?: tinh)?)?(?: (?:hoi|dang|bi))* (?:sang qua|choi qua|choi mat(?: qua)?|toi (?:di|bot|xuong))"),
    ("mic_off", r"(?:tat|khoa|mute|ngat)(?: tieng)? (?:cai )?(?:mic|micro|microphone)(?: may(?: tinh)?| lai| di)*|(?:mic|micro) tat"),
    ("mic_on", r"(?:bat|mo|unmute)(?: tieng)? (?:cai )?(?:mic|micro|microphone)(?: may(?: tinh)?| len| lai)*|(?:mic|micro) (?:bat|mo)"),
    ("mic", r"(?:mic|micro|microphone)(?: may(?: tinh)?)? (?:dang )?(?:bat|tat|mo|the nao)(?: hay (?:tat|bat|mo))?(?: khong| chua| vay)?\??"),
    ("app_off", rf"(?:tat|mute) (?:tieng|am(?: thanh| luong)?) (?:cua )?{_APP}"),
    ("app_on", rf"(?:bat|mo) (?:lai )?(?:tieng|am(?: thanh)?)(?: lai)? (?:cua )?{_APP}(?: len| lai)*"),
    ("app_sound", rf"(?P<way>tang|giam|chinh|de|dat|cho|ha) (?:tieng|am(?: thanh| luong)?) (?:cua )?{_APP}(?: (?:xuong|len|con|toi|ve|la))*(?: {_PERCENT})?"),
    ("app_sound", rf"tieng {_APP} {_PERCENT}"),
    ("dark", r"(?:(?:chuyen|bat|doi|dung|cho)(?: (?:may(?: tinh)?|windows))?(?: sang| qua| thanh)? )?(?:che do|giao dien|nen|theme)(?: (?:may(?: tinh)?|windows))?(?: sang)? (?:toi|dark|ban dem)(?: (?:cho|cua|tren)? ?(?:may(?: tinh)?|windows))?|(?:bat )?dark mode"),
    ("light", r"(?:(?:chuyen|bat|doi|dung|cho)(?: (?:may(?: tinh)?|windows))?(?: sang| qua| thanh)? )?(?:che do|giao dien|nen|theme)(?: (?:may(?: tinh)?|windows))? (?:sang|light)(?: (?:cho|cua|tren)? ?(?:may(?: tinh)?|windows))?|tat (?:dark mode|che do toi)|(?:bat )?light mode"),
    ("blue_on", r"(?:bat|mo) (?:cai )?bluetooth(?: may(?: tinh)?| len| lai)*|bluetooth (?:bat|mo)"),
    ("blue_off", r"(?:tat|ngat) (?:cai )?bluetooth(?: may(?: tinh)?| di)*|bluetooth tat"),
    ("awake", r"(?:dung|khong|ko|khoi)(?: (?:de|cho))? (?:may(?: tinh)? )?(?:tu )?(?:ngu|sleep)(?: (?:trong|khoang))?(?: (?P<n>\d{1,2}) ?(?P<unit>h|gio|tieng|phut|p))?|giu (?:cho )?may(?: tinh)?(?: luon)? (?:thuc|bat|khong ngu|chay)(?: trong)?(?: (?P<n2>\d{1,2}) ?(?P<unit2>h|gio|tieng|phut|p))?"),
    ("awake_end", r"(?:cho may(?: tinh)? ngu (?:lai )?(?:binh thuong|nhu cu|nhu thuong)|(?:thoi|khoi|khong can) giu may (?:thuc|bat)(?: nua)?|ngu binh thuong)"),
    ("page", rf"(?:mo |vao )?(?:cai dat|phan cai dat|setting|settings)(?: (?:cua|ve))? (?P<page>{_PAGE})(?: may(?: tinh)?| cua may| windows)?"),
    ("bin", r"(?:(?:don(?: dep| sach)?|xoa(?: sach)?|lam trong|lam sach|do|xem) )?thung rac(?: (?:may(?: tinh)?|windows|di))*"),
    ("network", r"(?:may(?: tinh)?(?: toi| minh)? )?(?:dang )?(?:noi|dung|ket noi|xai|bat)(?: (?:vao|voi|toi))? (?:mang|wifi) (?:nao|gi)|(?:dia chi )?ip(?: (?:cua |tren )?(?:may(?: tinh)?|toi|minh|noi bo))*(?: la)?(?: gi| bao nhieu)?|(?:mang|wifi)(?: may(?: tinh)?)? (?:dang )?(?:the nao|sao roi|co (?:on|vao duoc|chay) khong|ten gi)|mang"),
    ("speed", r"(?:(?:do|kiem tra|test|xem|check|thu) )?toc do (?:mang|wifi|internet)(?: (?:bao nhieu|the nao|hien tai))?|(?:mang|wifi|internet)(?: (?:dang|sao|co|bi))* (?:cham|lag|yeu|manh|nhanh)(?: (?:khong|qua|vay|the))*|speedtest"),
    ("busy", r"(?:(?:cai|app|ung dung|chuong trinh|phan mem) )?(?:gi|nao|cai gi)(?: dang)? (?:an|chiem|ngon|dung|ton|ngap)(?: (?:nhieu|het|nhat))* ?(?:cpu|chip|may|bo xu ly)(?: (?:nhat|vay|the|nhieu nhat))*|may(?: tinh)?(?: (?:toi|dang|bi|chay))* (?:cham|lag|nong|on|giat) (?:do|vi|tai|boi) (?:cai |dau|app |ung dung |chuong trinh )?(?:gi|nao|dau)?(?: vay| the)?|cpu"),
    ("kill", rf"(?:tat han|ep tat|ep dong|buoc (?:tat|dong|thoat)|kill|tat cung|dong han) (?:cai |app |ung dung |chuong trinh |phan mem )?{_APP}(?: (?:dang |bi )*(?:treo|do|lag|khong phan hoi|dung hinh))?"),
    ("desktop", r"(?:thu nho|an|ha|thu)(?: het| tat ca| toan bo)+(?: (?:cac )?(?:cua so|ung dung|app))?(?: xuong| lai)*|(?:thu nho|an) (?:cac )?(?:cua so|ung dung)|(?:hien|ve|ra|cho xem|xem|show|mo) (?:ra )?(?:man hinh chinh|desktop|man hinh nen)|desktop"),
    ("desktop_back", r"(?:mo|hien|dua)(?: lai)? (?:het|tat ca|toan bo)(?: (?:cac )?(?:cua so|ung dung|app))?(?: (?:len|lai|ra))+"),
    ("both", r"(?:chia doi|chia|xep|dat|de)(?: man hinh)?(?: (?:cho|giua))? (?P<app>[\w .+-]{2,30}?)(?:,| va| voi| cung) (?P<app2>[\w .+-]{2,30}?)(?: (?:canh nhau|song song|ben canh nhau|moi ben mot nua|moi cai mot nua|chia doi man hinh))|chia doi(?: man hinh)?(?: (?:cho|giua))? (?P<app3>[\w .+-]{2,30}?)(?:,| va| voi| cung) (?P<app4>[\w .+-]{2,30}?)"),
    ("place", rf"(?:dua|chuyen|day|keo|mang|de|dat|cho|xep) (?:cua so )?{_APP} (?:sang|qua|ve|o|ra|nam)(?: ben| nua| phia)* (?P<where>trai|phai|man hinh (?:kia|ben kia|khac|con lai|phu|thu hai|thu 2|2))(?: man hinh)?"),
    ("big", rf"(?:phong to|phong lon|mo to)(?: het co| toi da)? (?:cua so |app |ung dung )?{_APP}(?: (?:len|ra|het co|toi da))*"),
    ("small", rf"(?:thu nho|an|ha)(?: cua so| app| ung dung)? {_APP}(?: (?:xuong|lai|di))*"),
    ("record", r"(?:quay|ghi)(?: lai)?(?: video)? man hinh(?: may(?: tinh)?)?(?: (?:trong|khoang))?(?: (?P<n>\d{1,3}) ?(?P<unit>giay|s|phut|p))?"),
    ("key", r"(?:nhan|bam|an)(?: phim| to hop phim)+ (?P<keys>[\w+ ]{1,24})|(?:nhan|bam|an) (?P<keys2>enter|esc|escape|space|tab|(?:ctrl|alt|win|shift)(?: ?\+ ?\w+)+)"),
    ("clip", r"(?:xem |doc |cho xem )?(?:clipboard|bo nho tam)(?: (?:cua )?may(?: tinh)?)?(?: (?:dang |dang co |co |la |chua |giu )*(?:gi|noi dung gi|cai gi))?(?: vay)?|(?:toi |minh )?(?:vua |dang )?copy (?:cai )?gi (?:tren|o) may(?: tinh)?(?: vay)?"),
]]
# these need the words as they were typed
_COPY = re.compile(r"^(?:(?:hãy|giúp tôi|bạn)\s+)?(?:copy|sao chép|chép|dán|đưa|gửi)(?:\s+(?:đoạn|câu|dòng|chữ|link|nội dung))?(?:\s+(?:này|sau))?\s+(?:vào|qua|sang|lên)\s+(?:clipboard|bộ nhớ tạm|máy(?: tính)?)\s*(?:này|link này|đoạn này|câu này)?\s*:?\s+(?P<text>\S.*)$", re.IGNORECASE | re.DOTALL)
_TYPE = re.compile(r"^(?:(?:hãy|giúp tôi|bạn)\s+)?(?:gõ|nhập|đánh)(?:\s+(?:giúp tôi|hộ tôi))?\s+(?:vào|lên|trên)\s+(?:máy(?: tính)?|cửa sổ(?: đang mở| hiện tại)?)\s*(?:chữ|dòng|câu|này)?\s*:?\s+(?P<text>\S.*)$", re.IGNORECASE | re.DOTALL)
_COMPUTER_ONLY = {"dark", "light"}           # inside a project "giao diện tối" is about the app being built


def read(text: str) -> tuple[str, dict] | None:
    """(wish, its parts) when the whole sentence is one of these, else None."""
    folded = fold(" ".join((text or "").split())).casefold().strip(" .!?")
    if not folded or len(folded) > 110:
        return None
    for said in dict.fromkeys((folded, _LEAD.sub("", folded), _TAIL.sub("", _LEAD.sub("", folded)))):
        for name, pattern in _WISHES:
            if found := pattern.fullmatch(said):
                parts = {k: v.strip() for k, v in found.groupdict().items() if v}
                if name.startswith("app_") and _NOT_APP.match(parts["app"]):
                    continue
                return name, parts
    return None


# --------------------------------------------------------------------------- doing it
def _bright(parts: dict, way: str = ""):
    levels = machine.brightness()
    if not levels:
        raise MachineError("màn hình này không cho máy tính đọc hay chỉnh độ sáng, bạn chỉnh bằng nút trên màn hình")
    now, way = levels[0], way or parts.get("way", "")
    up, change = way in {"tang"}, way in {"tang", "giam", "ha"}
    step = None
    if "max" in parts or "min" in parts:
        goal = 100 if "max" in parts else 0
    elif "n" in parts:
        n = int(parts["n"])
        goal, step = (n, None) if not change or parts.get("to") or n > 25 else (now, n if up else -n)
    elif change:
        goal, step = now, (10 if "bit" in parts else 20) * (1 if up else -1)
    else:
        return _reply("🔆 Độ sáng: " + ", ".join(f"{n}%" for n in levels) + ".", [[("➖", "/set giảm độ sáng"), ("➕", "/set tăng độ sáng")]])
    machine.set_brightness(goal) if step is None else machine.set_brightness(step, by=True)
    after = machine.brightness() or [goal]
    back = [(f"↩ {now}%", f"/set độ sáng {now}")] if len(set(levels)) == 1 else []
    return _reply("🔆 Độ sáng màn hình: " + ", ".join(f"{n}%" for n in (after if len(set(after)) > 1 else after[:1])) + ".",
                  [[("➖", "/set giảm độ sáng"), ("➕", "/set tăng độ sáng"), *back]])


def _mic(change: bool | None):
    off = machine.mic_muted(change)
    if change is not None and off is not change:
        return _reply("Đã thử nhưng Windows chưa đổi trạng thái micro.", ok=False)
    return _reply("🎙 Micro đang tắt: ứng dụng không nghe được bạn." if off else "🎙 Micro đang bật.",
                  [[("Bật mic", "/set mic bật") if off else ("Tắt mic", "/set mic tắt")]])


def _program(name: str, known) -> str:
    """The program people mean by this name, among ``known`` ("" = none)."""
    from .window_control import _is_program
    name = re.sub(r"^(?:cai|app|ung dung|trinh duyet|phan mem) ", "", fold(name).strip())
    if name in known:
        return name
    return next((p for p in known if _is_program(name, p)), "")


def _app_sound(parts: dict, muted: bool | None = None):
    """None when no such program has sound: the sentence was not about one."""
    sounds = machine.app_sounds()
    program = _program(parts["app"], sounds)
    if not program:
        if _program(parts["app"], [w.program for w in windows.open_windows()]):
            return _reply(f"«{parts['app']}» đang mở nhưng lúc này không phát tiếng nào nên chưa chỉnh được.", ok=False)
        from .desktop import installed_apps, match_apps
        if (known := match_apps(parts["app"], installed_apps())) and known[0][0] >= 80:              # not "tắt tiếng", which would silence the video
            return _reply(f"{known[0][1]['name']} không mở nên không có tiếng để chỉnh.", ok=False)
        return None
    level = sounds[program][0]
    if muted is not None:
        machine.app_sounds(program, muted=muted)
        return _reply(f"{'🔇 Đã tắt' if muted else '🔊 Đã bật'} tiếng riêng của {program}.",
                      [[("🔊 Bật lại", f"/set bật tiếng {program}") if muted else ("🔇 Tắt", f"/set tắt tiếng {program}")]])
    goal = int(parts["n"]) if "n" in parts else level + (25 if parts.get("way") == "tang" else -25)
    goal = max(0, min(100, goal))
    machine.app_sounds(program, percent=goal, muted=False if goal else None)
    return _reply(f"🔊 Tiếng riêng của {program}: {goal}% (trước đó {level}%).", [[(f"↩ {level}%", f"/set tiếng {program} {level}")]])


def _seconds(n: str | None, unit: str | None, usual: int) -> int:
    if not n:
        return usual
    return int(n) * {"h": 3600, "gio": 3600, "tieng": 3600, "phut": 60, "p": 60}.get(unit or "", 1)


def _awake(parts: dict):
    seconds = _seconds(parts.get("n") or parts.get("n2"), parts.get("unit") or parts.get("unit2"), DEFAULT_AWAKE)
    machine.keep_awake(seconds)
    return _reply(f"☕ Máy sẽ không tự ngủ tới {datetime.fromtimestamp(time.time() + seconds):%H:%M} (nếu Agent Hub vẫn chạy). Màn hình vẫn tự tắt để đỡ tốn điện.",
                  [[("Cho ngủ bình thường", "/set ngủ bình thường")]])


def _awake_end(_parts: dict):
    machine.keep_awake(0)
    return "😴 Máy sẽ tự ngủ như bình thường."


def _size(size: float) -> str:
    return f"{size / 2**30:.1f} GB" if size >= 2**30 else f"{size / 2**20:.0f} MB"


def _bin(ctx, sure: bool = False):
    count, size = machine.bin_size()
    if not count:
        return "🗑 Thùng rác đang trống."
    if not sure:
        return _confirm(ctx, f"🗑 Thùng rác có {count} mục, {_size(size)}. Dọn rồi thì KHÔNG lấy lại được.", f"Dọn {_size(size)}", "/set dọn thùng rác ngay")
    machine.empty_bin()
    left = machine.bin_size()[0]
    return f"🗑 Đã dọn thùng rác, trống thêm {_size(size)}." if not left else _reply(f"Đã dọn nhưng còn {left} mục Windows không xoá được.", ok=False)


def _page(parts: dict):
    machine.open_settings(_PAGES[parts["page"]])
    return "⚙ Đã mở phần cài đặt đó trên máy tính."


def _network(_parts: dict):
    rows = machine.network()
    if not rows:
        return _reply("📡 Máy không nối mạng nào.", ok=False)
    lines = [f"- **{r['name']}** ({r['via']}): {'có internet' if r['online'] == 'Internet' else 'không ra internet'}, IP {r.get('ip') or 'chưa có'}" for r in rows]
    return _reply("📡 Mạng của máy:\n" + "\n".join(lines), [[("Đo tốc độ", "/info tốc độ mạng")]])


def _speed(_parts: dict):
    delay, down = machine.speed()
    feel = "nhanh" if down >= 50 else "đủ xem video HD" if down >= 10 else "chậm"
    return f"📡 Tải xuống khoảng {down:.0f} Mbps ({feel}), độ trễ {delay:.0f} ms. Đo từ máy tính tới Cloudflare."


def _busy(_parts: dict):
    from . import status
    rows = [(name, cpu) for name, cpu in machine.busy() if cpu >= 1][:5]
    big = status.heaviest()
    lines = [f"🐢 CPU đang dùng {status.numbers()['cpu']}%."]
    lines += ["", "Tốn CPU nhất:", *(f"- {name}: {cpu:.0f}%" for name, cpu in rows)] if rows else ["Không chương trình nào dùng nhiều CPU lúc này."]
    lines += ["", "Tốn RAM nhất:", *(f"- {name}: {gb:.1f} GB" for name, gb in big)] if big else []
    return _reply("\n".join(lines), [[("Xem tình trạng máy", "/status")]])


# ending one of these takes Windows, or the hub itself, down with it
_NEVER = {"system", "registry", "csrss", "wininit", "winlogon", "services", "lsass", "svchost", "smss", "dwm", "fontdrvhost", "explorer", "sihost", "ctfmon", "taskhostw",
          "runtimebroker", "memory compression", "python", "pythonw", "hub", "conhost", "searchhost", "startmenuexperiencehost", "msmpeng", "securityhealthservice", "audiodg", "spoolsv"}


def _kill(ctx, name: str, sure: bool = False):
    from . import status
    running = {p.casefold(): p for p in status.processes()}
    program = _program(name, list(running))
    if not program:
        return _reply(f"Không thấy «{name}» đang chạy trên máy.", ok=False)
    if program in _NEVER:
        return _reply(f"«{program}» là chương trình của Windows hoặc của chính Agent Hub nên tôi không tắt.", ok=False)
    if not sure:
        return _confirm(ctx, f"⚠️ Tắt hẳn {running[program]}: việc CHƯA LƯU trong đó sẽ mất. Đóng bình thường thì dùng `/close {program}`.", f"Tắt hẳn {program}"[:40], f"/kill {program} ngay")
    error = machine.kill(running[program])
    if program in {p.casefold() for p in status.processes()}:
        return _reply(f"Chưa tắt hết {program}: {error or 'nó tự chạy lại'}.", ok=False)
    return f"✖ Đã tắt hẳn {program}."


# --------------------------------------------------------------------------- windows
def _window(name: str, ctx):
    """The window meant: a program by name, or the one in front ("cửa sổ này")."""
    from .window_control import find, is_current
    shown = windows.open_windows()
    if is_current(name) or fold(name) in {"cua so", "cai nay", "no"}:
        if ctx is not None and ctx.at_computer:
            raise MachineError("cửa sổ ở trước là cửa sổ bạn đang gõ, hãy nói tên ứng dụng")
        return next((w for w in shown if w.handle == windows.front()), None)
    return next(iter(find(name, shown)), None)


_DONE = {"big": "🪟 Đã phóng to", "small": "🪟 Đã thu nhỏ", "left": "🪟 Đã đưa sang nửa trái màn hình:", "right": "🪟 Đã đưa sang nửa phải màn hình:", "other": "🪟 Đã chuyển sang màn hình kia:"}


def _place(ctx, name: str, how: str):
    window = _window(name, ctx)
    if window is None:
        return _reply(f"Không thấy cửa sổ nào của «{name}» đang mở.", ok=False)
    if how == "other" and machine.monitors() < 2:
        return _reply("Máy chỉ có một màn hình đang bật.", ok=False)
    if how not in {"small", "other"}:
        windows.show(window.handle)
    machine.place(window.handle, how)
    return f"{_DONE[how]} «{window.title[:70]}»."


def _both(ctx, first: str, second: str):
    a, b = _window(first, ctx), _window(second, ctx)
    if a is None or b is None or a.handle == b.handle:
        missing = first if a is None else second
        return _reply(f"Không thấy cửa sổ nào của «{missing}» đang mở.", ok=False)
    for window, how in ((b, "right"), (a, "left")):
        windows.show(window.handle)
        machine.place(window.handle, how)
    return f"🪟 Trái: «{a.title[:50]}», phải: «{b.title[:50]}»."


def _desktop(back: bool = False):
    machine.show_desktop(back)
    return _reply("🪟 Đã mở lại các cửa sổ." if back else "🪟 Đã thu nhỏ hết cửa sổ.", [] if back else [[("↩ Mở lại", "/win mở lại hết")]])


# --------------------------------------------------------------------------- keys, clipboard, recording
_KEY_NAMES = {"escape": "esc", "cach": "space", "xoa": "backspace", "del": "delete", "len": "up", "xuong": "down", "trai": "left", "phai": "right", "control": "ctrl", "windows": "win"}


@guard.needs_pin("key")
def key_command(arg: str, ctx) -> str:
    """/key enter | ctrl+s | gõ <chữ>"""
    arg = (arg or "").strip()
    if not arg:
        return "Dùng: `/key enter`, `/key ctrl+s`, `/key gõ xin chào`: vào cửa sổ đang ở trước trên máy."
    if ctx is not None and ctx.at_computer:
        return _reply("Cửa sổ đang ở trước là cửa sổ bạn đang gõ, nên lệnh này chỉ dùng từ Telegram.", ok=False)
    return _safe(_key, arg)


def _key(arg: str):
    front = next((w for w in windows.open_windows() if w.handle == windows.front()), None)
    if front is None or windows.locked():
        return _reply("Không có cửa sổ nào đang ở trước, hoặc máy đang khoá.", ok=False)
    from .agents.pc.policy import _SHELLS
    if front.program in _SHELLS:
        return _reply(f"Cửa sổ đang ở trước là «{front.title[:50]}» (dòng lệnh, trình sửa code hoặc công cụ hệ thống) nên tôi không gõ vào đó.", ok=False)
    shot = [[("Chụp màn hình", "/screen"), ("Enter", "/key enter")]]
    if typed := re.match(r"(?:gõ|go|nhập|nhap|type)\s+(.+)$", arg, re.IGNORECASE | re.DOTALL):
        done = machine.type_text(typed.group(1)[:2000])
        return _reply(f"⌨ Đã gõ vào «{front.title[:60]}»." if done else "Chưa gõ được: cửa sổ vừa đổi.", shot, bool(done))
    keys = [_KEY_NAMES.get(k, k) for k in re.split(r"[\s+]+", fold(arg).casefold().strip()) if k]
    if len(keys) > 4 or not machine.known_keys(keys):
        return _reply(f"Không biết phím «{arg[:40]}». Ví dụ: enter, esc, tab, ctrl+s, alt+f4, f5.", ok=False)
    if keys in (["win", "r"], ["win", "x"]):
        return _reply("Tổ hợp phím đó mở nơi chạy lệnh hệ thống nên tôi không bấm.", ok=False)
    machine.press(keys)
    return _reply(f"⌨ Đã nhấn {'+'.join(keys)} vào «{front.title[:60]}».", shot)


@guard.needs_pin("clip")
def clip_command(arg: str, _ctx) -> str:
    """/clip: what is on the clipboard of the computer; /clip <chữ>: put it there"""
    return _safe(_clip, (arg or "").strip())


def _clip(text: str):
    if text:
        machine.write_clip(text)
        return "📋 Đã chép vào clipboard của máy. Bấm Ctrl+V trên máy để dán." if machine.read_clip().replace("\r\n", "\n") == text else \
            _reply("Đã chép nhưng một ứng dụng khác vừa thay nội dung clipboard.", ok=False)
    now = machine.read_clip()
    if not now.strip():
        return "📋 Clipboard không có chữ nào (có thể đang là ảnh hoặc file)."
    return "📋 Clipboard của máy:\n" + now[:3000] + (f"\n… (còn {len(now) - 3000} ký tự)" if len(now) > 3000 else "")


@guard.needs_pin("record")
def record_command(arg: str, _ctx) -> str:
    """/record [giây]: a video of the screen, sent to the chat (never to a model)"""
    found = re.fullmatch(r"(\d{1,4})? ?(giay|s|phut|p)?", fold(arg or "").strip())
    if not found:
        return f"Dùng: `/record 15` (giây, tối đa {MAX_RECORD})."
    return _safe(_record, _seconds(found[1], found[2], DEFAULT_RECORD))


def _record(seconds: int):
    from .memory.store import data_dir
    from .progress import report
    wanted, seconds = seconds, max(2, min(MAX_RECORD, seconds))
    folder = data_dir() / "screens"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"quay-{datetime.now():%Y%m%d-%H%M%S}.mp4"
    report(f"Đang quay màn hình {seconds} giây…")
    machine.record(seconds, target)
    for old in sorted(folder.glob("quay-*.mp4"))[:-5]:
        old.unlink(missing_ok=True)
    return _reply(f"🎥 Màn hình trong {seconds} giây" + (f" (tối đa {MAX_RECORD} giây một lần)" if wanted > seconds else "") + ".", files=[target])


# --------------------------------------------------------------------------- commands
SETTERS, READERS, PLACES = (
    {"bright", "bright_up", "bright_down", "mic_on", "mic_off", "mic", "app_on", "app_off", "app_sound", "dark", "light", "blue_on", "blue_off", "awake", "awake_end", "page", "bin"},
    {"network", "speed", "busy"}, {"desktop", "desktop_back", "both", "place", "big", "small"})


def _run(name: str, parts: dict, ctx):
    from functools import partial
    side = {"trai": "left", "phai": "right"}
    todo = {"bright": partial(_bright, parts), "bright_up": partial(_bright, {}, "tang"), "bright_down": partial(_bright, {}, "giam"),
            "mic_on": partial(_mic, False), "mic_off": partial(_mic, True), "mic": partial(_mic, None),
            "app_on": partial(_app_sound, parts, False), "app_off": partial(_app_sound, parts, True), "app_sound": partial(_app_sound, parts),
            "dark": partial(_theme, True), "light": partial(_theme, False), "blue_on": partial(_blue, True), "blue_off": partial(_blue, False),
            "awake": partial(_awake, parts), "awake_end": partial(_awake_end, parts), "page": partial(_page, parts), "bin": partial(_bin, ctx),
            "network": partial(_network, parts), "speed": partial(_speed, parts), "busy": partial(_busy, parts), "kill": partial(_kill, ctx, parts.get("app", "")),
            "desktop": _desktop, "desktop_back": partial(_desktop, True), "both": partial(_both, ctx, parts.get("app") or parts.get("app3", ""), parts.get("app2") or parts.get("app4", "")),
            "place": partial(_place, ctx, parts.get("app", ""), side.get(parts.get("where", ""), "other")),
            "big": partial(_place, ctx, parts.get("app", ""), "big"), "small": partial(_place, ctx, parts.get("app", ""), "small")}
    return _safe(todo[name])


def _theme(on: bool):
    if machine.dark() is on:
        return f"{'🌙' if on else '☀'} Windows đang ở giao diện {'tối' if on else 'sáng'} rồi."
    machine.set_dark(on)
    return _reply(f"{'🌙' if on else '☀'} Đã chuyển Windows sang giao diện {'tối' if on else 'sáng'}.", [[("↩ Đổi lại", f"/set giao diện {'sáng' if on else 'tối'}")]])


def _blue(on: bool):
    if machine.bluetooth(on) is not on:
        return _reply("Đã thử nhưng Bluetooth chưa đổi trạng thái.", ok=False)
    return "🔵 Bluetooth đang bật." if on else _reply("⚪ Bluetooth đã tắt: chuột, bàn phím, tai nghe Bluetooth sẽ ngắt.", [[("Bật lại", "/set bluetooth bật")]])


def set_command(arg: str, ctx) -> str:
    folded = fold(arg or "").strip()
    if folded in {"don thung rac ngay", "thung rac ngay"}:
        return _safe(_bin, ctx, True)
    wish = read(arg)
    if wish is None or wish[0] not in SETTERS:
        return "Dùng: `/set độ sáng 50` · `mic tắt` · `giao diện tối` · `bluetooth bật` · `không ngủ 2h` · `tiếng chrome 30` · `cài đặt wifi` · `thùng rác`"
    return _run(*wish, ctx) or _reply(f"Không thấy «{wish[1].get('app', arg)}» đang phát tiếng.", ok=False)


def info_command(arg: str, ctx) -> str:
    wish = read(arg)
    return _run(*wish, ctx) if wish and wish[0] in READERS else "Dùng: `/info mạng` · `/info tốc độ mạng` · `/info cpu`"


_WIN_WORDS = {"to": "big", "nho": "small", "trai": "left", "phai": "right", "kia": "other"}


def win_command(arg: str, ctx) -> str:
    word, _, rest = " ".join((arg or "").split()).partition(" ")
    if rest and (how := _WIN_WORDS.get(fold(word))):
        return _safe(_place, ctx, rest, how)
    if rest and fold(word) == "doi" and len(pair := [p.strip() for p in re.split(r",| và | va ", rest) if p.strip()]) == 2:
        return _safe(_both, ctx, *pair)
    wish = read(arg)
    return _run(*wish, ctx) if wish and wish[0] in PLACES else "Dùng: `/win desktop` · `/win to chrome` · `nhỏ` · `trái` · `phải` · `kia` · `/win đôi chrome, word`"


def kill_command(arg: str, ctx) -> str:
    name = " ".join((arg or "").split())
    sure = name.endswith(" ngay")
    return _safe(_kill, ctx, name.removesuffix(" ngay"), sure) if name else "Dùng: `/kill <tên ứng dụng>`: tắt hẳn một ứng dụng bị treo."


# --------------------------------------------------------------------------- plain sentences
def natural(text: str, ctx) -> str | None:
    plain = (text or "").strip()
    if _ready() or len(plain) > 2500:
        return None
    if found := _COPY.match(plain):
        return clip_command(found["text"], ctx)
    if (found := _TYPE.match(plain)) and not ctx.at_computer:
        return key_command(f"gõ {found['text']}", ctx)
    wish = read(plain)
    if wish is None:
        return None
    name, parts = wish
    bound = bool((ctx.extra or {}).get("bound"))
    if name not in {"awake", "awake_end", "mic", *READERS, "clip"} and (intent.refused(plain) or intent.asks_or_tells(plain)):
        return None
    if bound and name in _COMPUTER_ONLY and not re.search(r"\b(?:may|windows)\b", fold(plain)):
        return None
    if name == "clip":
        return clip_command("", ctx)
    if name == "record":
        return record_command(f"{parts.get('n', '')} {parts.get('unit', '')}".strip(), ctx)
    if name == "key":
        return None if ctx.at_computer else key_command(parts.get("keys") or parts["keys2"], ctx)
    if name in {"big", "small", "place", "both"}:                    # only about a window that is there: "phóng to ảnh" is not
        try:
            if any(_window(parts[k], ctx) is None for k in ("app", "app2", "app3", "app4") if k in parts):
                return None
        except MachineError as exc:
            return _reply(f"{str(exc)[0].upper()}{str(exc)[1:]}.", ok=False)
    if name == "kill":
        from . import status
        if not _program(parts["app"], [p.casefold() for p in status.processes()]):
            return None
    return _run(name, parts, ctx)
