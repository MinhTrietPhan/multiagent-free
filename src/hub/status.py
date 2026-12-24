"""How the computer is doing, read by code (0 requests): load, memory, battery, disks, open windows, one named program.

    /status · "máy còn bao nhiêu pin" · "tình trạng máy"
    /status capcut · "máy tính đang chạy capcut để render, bạn thấy không"
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import windows
from .faults import swallowed
from .schedules import fold


def _windows_numbers() -> dict:
    import ctypes
    from ctypes import wintypes

    class Memory(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("load", wintypes.DWORD),
                    *[(n, ctypes.c_ulonglong) for n in ("total", "free", "page_total", "page_free", "virtual", "virtual_free", "extended")]]

    class Power(ctypes.Structure):
        _fields_ = [("ac", ctypes.c_byte), ("flag", ctypes.c_byte), ("percent", ctypes.c_ubyte), ("saver", ctypes.c_byte),
                    ("seconds", wintypes.DWORD), ("full", wintypes.DWORD)]
    kernel32 = ctypes.WinDLL("kernel32")
    memory, power = Memory(), Power()
    memory.size = ctypes.sizeof(memory)
    kernel32.GlobalMemoryStatusEx(ctypes.byref(memory))
    kernel32.GetSystemPowerStatus(ctypes.byref(power))

    def times():
        parts = [wintypes.FILETIME() for _ in range(3)]
        kernel32.GetSystemTimes(*map(ctypes.byref, parts))
        return [(p.dwHighDateTime << 32) + p.dwLowDateTime for p in parts]
    first = times()
    time.sleep(0.6)
    idle, kernel, user = (b - a for a, b in zip(first, times()))
    busy = kernel + user
    return {"cpu": round(100 * (busy - idle) / busy) if busy else 0, "ram": memory.load, "ram_total": memory.total / 2**30,
            "battery": power.percent if power.percent <= 100 and not power.flag & 128 else None, "charging": power.ac == 1}


def numbers() -> dict:
    if os.name == "nt":
        return _windows_numbers()
    load = os.getloadavg()[0] / (os.cpu_count() or 1) * 100
    return {"cpu": min(100, round(load))}


def fixed_drives() -> list[tuple[str, float, float]]:
    """(name, free GB, total GB) of the built-in drives: no USB sticks, no network drives."""
    roots = [str(Path.home())]
    if os.name == "nt":
        import ctypes
        kind = ctypes.WinDLL("kernel32").GetDriveTypeW
        roots = [f"{c}:\\" for c in "CDEFGHIJ" if kind(ctypes.c_wchar_p(f"{c}:\\")) == 3]
    out = []
    for root in roots:
        try:
            space = shutil.disk_usage(root)
        except OSError:
            continue
        out.append((root.rstrip("\\") or root, space.free / 2**30, space.total / 2**30))
    return out


def disks() -> list[str]:
    roots = [f"{c}:\\" for c in "CDEFGH" if os.path.exists(f"{c}:\\")] if os.name == "nt" else [str(Path.home())]
    out = []
    for root in roots:
        try:
            space = shutil.disk_usage(root)
        except OSError:
            continue
        out.append(f"{root.rstrip(chr(92))} còn {space.free / 2**30:.0f}/{space.total / 2**30:.0f} GB")
    return out


def processes(run=subprocess.run) -> list[str]:
    """Names of the programs that run, without ".exe"."""
    argv = ["tasklist", "/fo", "csv", "/nh"] if os.name == "nt" else ["ps", "-A", "-o", "comm="]
    extra = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    try:
        text = run(argv, capture_output=True, timeout=15, stdin=subprocess.DEVNULL, **extra).stdout.decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError):
        return []
    names = re.findall(r'(?m)^"([^"]+)"', text) if os.name == "nt" else [Path(line.strip()).name for line in text.splitlines()]
    return sorted({re.sub(r"\.exe$", "", n, flags=re.IGNORECASE) for n in names if n.strip()})


def heaviest(run=subprocess.run, top: int = 4) -> list[tuple[str, float]]:
    """(program, GB of memory) of the programs that hold the most, all their processes together."""
    argv = ["tasklist", "/fo", "csv", "/nh"] if os.name == "nt" else ["ps", "-A", "-o", "comm=,rss="]
    extra = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    try:
        text = run(argv, capture_output=True, timeout=15, stdin=subprocess.DEVNULL, **extra).stdout.decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError):
        return []
    rows = re.findall(r'(?m)^"([^"]+)".*"([\d.,\s\u00a0]+)[^"\d]*"\s*$', text) if os.name == "nt" else re.findall(r"(?m)^(.+?)\s+(\d+)\s*$", text)
    total: dict[str, int] = {}
    for name, kilobytes in rows:
        name = re.sub(r"\.exe$", "", Path(name.strip()).name, flags=re.IGNORECASE)
        total[name] = total.get(name, 0) + int(re.sub(r"\D", "", kilobytes) or 0)
    system = {"memory compression", "system", "registry", "svchost", "system idle process"}
    best = sorted(((n, kb / 2**20) for n, kb in total.items() if n.casefold() not in system), key=lambda x: -x[1])
    return [(n, gb) for n, gb in best[:top] if gb >= 0.2]


def why_slow(measure=None, heavy=None, drives=None) -> str:
    """"máy sao chậm vậy": what the numbers say, and which programs to close. Closes nothing."""
    from .quick import Reply
    n, big = (measure or numbers)(), (heavy or heaviest)()
    why = []
    if n["cpu"] >= 80:
        why.append(f"CPU đang bận {n['cpu']}%")
    if n.get("ram", 0) >= 85:
        why.append(f"RAM gần đầy ({n['ram']}% của {n['ram_total']:.0f} GB)")
    why += [f"ổ {name} sắp đầy (còn {free:.0f}/{total:.0f} GB)" for name, free, total in (drives or fixed_drives)() if total and free / total < 0.08]
    head = "🐢 Máy chậm vì: " + "; ".join(why) + "." if why else \
        (f"Lúc này máy không quá tải ({_load_line(n)}). Nếu chỉ một ứng dụng hay trang web bị chậm thì thường do chính nó hoặc do mạng: "
         "thử đóng rồi mở lại cái đó. Chậm toàn máy mà lâu chưa khởi động lại thì nên khởi động lại.")
    rows = [f"- {name}: {gb:.1f} GB" for name, gb in big]
    return Reply("\n".join([head, *(["", "Đang chiếm nhiều RAM nhất:", *rows] if rows else [])]),
                 buttons=[[("Xem tình trạng máy", "/status")]])


def rescue(heavy=None) -> str:
    """"cứu", right after "máy bị đơ": what to press now. Closes nothing by itself."""
    from .quick import Reply
    big = [(name, gb) for name, gb in (heavy or heaviest)() if name.casefold() not in {"explorer", "dwm"}][:2]
    return Reply("Làm lần lượt, máy đỡ thì dừng:\n1. Tắt hẳn ứng dụng nặng nhất (nút dưới, việc chưa lưu trong đó sẽ mất).\n2. Màn hình đứng hình: nhấn Ctrl + Shift + Win + B.\n"
                 "3. Vẫn đơ: khởi động lại máy. Chuột cũng không nhúc nhích thì giữ nút nguồn 10 giây.",
                 buttons=[[(f"Tắt hẳn {name} ({gb:.1f} GB)", f"/kill {name}")] for name, gb in big] + [[("Chụp màn hình", "/screen")]])


_RESCUE = re.compile(r"(?:cuu|help|sos)(?: (?:toi|minh|voi|may|gap|di|a))*|(?:giup|lam sao|phai lam sao|lam gi)(?: (?:toi|minh|voi|gio|bay gio|day|di|a|duoc))*")
_SLOW = re.compile(r"(?:(?:sao|tai sao|vi sao) )?(?:cai )?(?:may(?: tinh)?|laptop|pc)(?: (?:cua )?(?:toi|minh))?(?: (?:nay|hom nay|dao nay|bay gio|dang|bi|bua nay|tu nhien))*(?: (?:sao|tai sao|vi sao|lam sao))?(?: (?:ma|lai|cu|chay|dang|bi))*"
                   r" (?:cham|lag|giat|lac|do|i ach|nong)(?: (?:qua|the|vay|nhu rua|nhu sen|di|roi|ha|nhi|ta|troi|luon|ghe|hoai|lag|giat))*")
_DISK = re.compile(r"(?:o|o dia|o cung|dia)(?: (?P<name>[c-h]))?(?: (?:cua )?(?:may|toi|minh))*(?: (?:con|trong|du|day))+(?: (?:trong|lai|bao nhieu|nhieu|nhiu|may|gb|dung luong|cho|khong|chua|ko|roi|vay|the))*"
                   r"|(?:(?:may|may tinh|laptop|pc)(?: (?:cua )?(?:toi|minh|em))? )?con (?:bao nhieu|nhieu|nhiu|may) (?:gb |dung luong )?(?:o cung|o dia|dung luong|bo nho trong)(?: (?:trong|vay|the))*")


def _matches(name: str, text: str) -> bool:
    words, text = [w for w in re.split(r"[^a-z0-9]+", fold(name)) if w], fold(text)
    joined = re.sub(r"[^a-z0-9]", "", text)
    return bool(words) and (all(w in text for w in words) or "".join(words) in joined)


def _load_line(n: dict) -> str:
    parts = [f"CPU {n['cpu']}%"] + ([f"RAM {n['ram']}% của {n['ram_total']:.0f} GB"] if "ram" in n else [])
    if n.get("battery") is not None:
        parts.append(f"pin {n['battery']}%" + (" (đang sạc)" if n["charging"] else ""))
    return " · ".join(parts)


def status_command(arg: str, _ctx, listing=None, running=None, measure=None) -> str:
    from .quick import Reply
    name = " ".join((arg or "").split())
    shown = (listing or windows.open_windows)()
    load = _load_line((measure or numbers)())
    if name:
        mine = [w for w in shown if _matches(name, f"{w.title} {w.program}")]
        if mine:
            where = "đang ở trên màn hình" if mine[0].handle == windows.front() else "đang thu nhỏ" if mine[0].minimized else "đang mở, nằm sau cửa sổ khác"
            more = f" (và {len(mine) - 1} cửa sổ nữa)" if len(mine) > 1 else ""
            return f"✅ «{name}» {where}: «{mine[0].title[:90]}»{more}.\n{load}"
        found = [p for p in (running or processes)() if _matches(name, p)]
        if found:
            return f"✅ «{name}» đang chạy ở nền ({', '.join(found[:3])}), không có cửa sổ nào hiện.\n{load}"
        return Reply(f"❌ Không thấy «{name}» đang chạy trên máy.\n{load}", ok=True)
    lines = [f"🖥 **Máy tính** · {load}", "💾 " + " · ".join(disks())]
    if windows.locked():
        lines.append("🔒 Đang khoá màn hình.")
    if shown:
        lines += ["", "**Cửa sổ đang mở** (trên cùng trước):"]
        lines += [f"- {w.title[:80]}" + (" _(thu nhỏ)_" if w.minimized else "") for w in shown[:10]]
        if len(shown) > 10:
            lines.append(f"- … và {len(shown) - 10} cửa sổ nữa")
    elif sys.platform != "win32":
        lines.append("(Danh sách cửa sổ mới hỗ trợ Windows.)")
    return Reply("\n".join(lines), buttons=[[("Chụp màn hình", "/screen")]])


_WHOLE = re.compile(r"(?:(?:xem|kiem tra|cho (?:toi|minh) (?:xem|biet)) )?(?:tinh trang|trang thai|suc khoe|thong so) (?:cua )?(?:may(?: tinh)?|laptop|pc)(?: hien tai| bay gio| the nao| sao roi)*"
                    r"|(?:may(?: tinh)?|laptop|pc) (?:con (?:bao nhieu|may) (?:phan tram )?pin|dang (?:the nao|ra sao)|(?:co |dang )*(?:bi )?(?:nong|lag|cham|bat|mo|chay|online) khong|con (?:nhieu )?pin khong)"
                    r"|(?:pin|o cung|o dia|ram|cpu)(?: (?:may(?: tinh)?|laptop))? (?:con (?:bao nhieu|nhieu khong|trong bao nhieu)|dang (?:bao nhieu|the nao)|bao nhieu)(?: phan tram| gb)?"
                    r"|(?:dang|co nhung) (?:mo|chay) (?:nhung )?(?:cua so|ung dung|app|chuong trinh) (?:gi|nao)")
_PART = re.compile(r"(?:(?:may(?: tinh)?|laptop|pc)(?: (?:toi|minh))? )?(?P<part>pin|ram|cpu)(?: (?:cua )?(?:may(?: tinh)?|laptop)(?: (?:toi|minh))?)? (?:(?:con|dang|dung|xai|trong|het|o muc|chay|la) )*(?:bao nhieu|nhieu|nhiu|may)(?: (?:phan tram|gb|%|roi|vay|the|nhi|a))*"
                   r"|(?:may(?: tinh)?|laptop|pc) con (?:bao nhieu|may|nhiu|nhieu) (?:phan tram )?(?:(?P<part2>pin|ram))(?: (?:vay|the|nhi|a))*")


def one_number(part: str) -> str:
    """"ram còn nhiêu": that number and nothing else."""
    now = numbers()
    if part == "ram" and "ram" in now and now.get("ram_total"):
        return f"🧠 RAM còn khoảng {now['ram_total'] * (100 - now['ram']) / 100:.1f} GB trống (đang dùng {now['ram']}% của {now['ram_total']:.0f} GB)."
    if part == "cpu" and "cpu" in now:
        return f"⚙️ CPU đang dùng {now['cpu']}%."
    if part == "pin" and now.get("battery") is not None:
        return f"🔋 Pin còn {now['battery']}%{' (đang sạc)' if now.get('charging') else ''}."
    return ""


_ONE = re.compile(r"^(?:(?:kiem tra|xem)(?: giup (?:toi|minh))?(?: xem)? )?(?:may(?: tinh)?|laptop|pc)(?: (?:cua )?(?:toi|minh))?(?: co)? (?:dang|con) (?:chay|mo|bat) (?P<a>[\w .+-]{2,40}?)"
                  r"(?: (?:de|ma) [\w ]{2,40})?(?: (?:ban|cau|may))? ?(?:co )?(?:khong|chua|thay khong|co thay khong|dung khong|phai khong)$"
                  r"|^(?P<b>[\w .+-]{2,30}?) (?:co )?(?:dang|con) (?:chay|mo|bat)(?: tren may(?: tinh)?)? khong$")
_NOT_A_PROGRAM = re.compile(r"\b(?:test|server|localhost|code|ham|file|du an|project|video|nhac|youtube|gi|nao|bot|agent|hub|ban|quan|shop|cua hang|tiem|nha hang)\b")


_NOW = re.compile(r"(?:(?:bay gio|gio)(?: la| dang la)? may gio(?: roi)?|may gio roi|(?:hom nay|nay) (?:la )?(?:thu may|ngay may|ngay bao nhieu|ngay nao)(?: ngay may)?)(?: (?:vay|the|nhi|a))?")


def _youtube_open() -> bool:
    from . import playing
    try:
        return playing.is_open()
    except Exception:
        swallowed()
        return False


def natural(text: str, ctx) -> str | None:
    raw = " ".join((text or "").split())
    folded = fold(raw).strip(" .!?,")
    if _NOW.fullmatch(folded):
        from datetime import datetime

        from .schedules import DAY_NAMES
        now = datetime.now()
        return f"🕐 {now:%H:%M}, {DAY_NAMES[now.weekday()]} ngày {now:%d/%m/%Y}."
    if len(folded) > 120:
        return None
    if _SLOW.fullmatch(folded):
        return why_slow()
    if _RESCUE.fullmatch(folded):
        from . import activity
        last = activity.latest(ctx, 1800)
        return rescue() if last and re.match(r"🐢|Lúc này máy không quá tải|Làm lần lượt", last["done"]) else None
    if found := _DISK.fullmatch(folded):
        wanted = (found["name"] or "").upper()
        rows = [d for d in disks() if not wanted or d.upper().startswith(wanted)]
        return "💾 " + " · ".join(rows) if rows else f"Máy không có ổ {wanted}."
    if (found := _PART.fullmatch(folded)) and (line := one_number(found["part"] or found["part2"])):
        return line
    if _WHOLE.fullmatch(folded) or re.fullmatch(r"(?:(?:may|may tinh) )?dang (?:mo|chay) (?:nhung )?(?:cai )?gi(?: vay| the| do| tren may)*", folded) and not _youtube_open():
        return status_command("", ctx)
    found = _ONE.match(folded)
    name = (found["a"] or found["b"] or "").strip() if found else ""
    return status_command(name, ctx) if name and not _NOT_A_PROGRAM.search(name) else None
