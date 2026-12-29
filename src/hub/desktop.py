"""The screen and the apps of the computer that runs the hub (0 requests).

    /screen                      a picture of the screen, sent to the chat (never to a model)
    /app word · "mở word"        start an installed app; only apps the system itself lists can be started

App names come from the Start menu (Windows), /Applications (macOS) or .desktop files (Linux); the user's text only
picks one of them, it never becomes a command line. HUB_PC=0 turns both off.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from . import pc
from .guard import needs_pin
from .memory.store import data_dir
from .schedules import fold

KEEP_SHOTS = 10
CACHE_SECONDS = 24 * 3600


# --------------------------------------------------------------------------- screenshot
def take_screenshot(grab=None) -> Path:
    if grab is None:
        try:
            from PIL import ImageGrab
        except ImportError:
            raise RuntimeError('Chụp màn hình cần Pillow: pip install -e ".[images]"') from None

        def grab():
            return ImageGrab.grab(all_screens=True) if os.name == "nt" else ImageGrab.grab()
    image = grab()
    folder = data_dir() / "screens"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"man-hinh-{datetime.now():%Y%m%d-%H%M%S}.png"
    image.save(target, format="PNG")
    for old in sorted(folder.glob("man-hinh-*.png"))[:-KEEP_SHOTS]:
        old.unlink(missing_ok=True)
    return target


@needs_pin("screen")
def screen_command(_arg: str, _ctx, grab=None) -> str:
    from .quick import Reply
    if not pc.enabled():
        return "Điều khiển máy đang tắt (HUB_PC=0 trong .env)."
    try:
        path = take_screenshot(grab)
    except Exception as exc:          # locked screen, no display, no Pillow
        return f"Không chụp được màn hình: {exc or type(exc).__name__}. (Máy đang khoá hoặc không có màn hình?)"
    return Reply(f"🖥 Màn hình lúc {datetime.now():%H:%M:%S}.", files=[path],
                 buttons=[[("Chụp lại", "/screen"), ("⏯ Dừng/Phát", "/media toggle"), ("🔒 Khoá máy", "/media lock")]])


_SCREEN = re.compile(r"(?:(?:hay|ban) )?(?:chup|xem|gui|cho (?:toi|minh) xem)(?: (?:cho )?(?:toi|minh))?(?: (?:anh|hinh))?"
                     r"(?: chup)?(?: lai)? (?:man hinh|screen)(?: may(?: tinh)?)?(?: hien tai| luc nay| bay gio)?"
                     r"(?: (?:giup|gium|ho|cho|gui)(?: (?:cho )?(?:toi|minh))?)?(?: (?:voi|di|nhe|nha))?|screenshot")
_WATCHING = re.compile(r"(?:be|con|may tinh|may|tivi|tv)(?: nha(?: minh)?)? dang (?:xem|mo|chay|phat) (?:gi|cai gi)(?: vay| the)?")


def natural_screen(text: str, ctx) -> str | None:
    folded = fold(" ".join((text or "").split())).strip(" .!?")
    return screen_command("", ctx) if _SCREEN.fullmatch(folded) or _WATCHING.fullmatch(folded) else None


@needs_pin("look")
def look_command(arg: str, _ctx, grab=None, llm_factory=None) -> str:
    """A screenshot and one vision request: "màn hình đang báo lỗi gì"."""
    from .images import answer_images, images_enabled, load_image
    from .quick import Reply
    if not pc.enabled():
        return "Điều khiển máy đang tắt (HUB_PC=0 trong .env)."
    if not images_enabled():
        return Reply("Gửi ảnh cho model đang tắt (HUB_IMAGES=false), nên tôi chỉ gửi ảnh màn hình cho bạn được: /screen", ok=False)
    try:
        path = take_screenshot(grab)
    except Exception as exc:
        return Reply(f"Không chụp được màn hình: {exc or type(exc).__name__}. (Máy đang khoá hoặc không có màn hình?)", ok=False)
    question = (arg or "").strip() or "Trên màn hình đang có gì? Nói ngắn gọn cửa sổ nào đang mở và có gì cần chú ý."
    answer = answer_images([load_image(path)], "Đây là ảnh chụp màn hình máy tính của người dùng ngay lúc này. " + question, llm_factory)
    return Reply(answer, files=[path])


_LOOK = re.compile(r"^(?:(?:ban|hay|thu) )*(?:nhin|xem|doc|kiem tra|ngo)(?: (?:giup|ho|cho) (?:toi|minh))?(?: thu)?(?: vao| len)? man hinh(?: may(?: tinh)?)?(?: (?:hien tai|cua toi|giup toi|di))*"
                   r"(?: (?:va|roi|xem|de|coi|thay|dang|co|bao|bi|the|noi|giai|tra)\b.{2,})$"
                   r"|^(?:tren )?man hinh(?: may(?: tinh)?)?(?: (?:hien tai|cua toi))? (?:dang |co |dang co )?(?:bao |hien |ghi |viet |hien thi |co )?(?:loi )?(?:gi|the nao|cai gi)(?: vay| the| do| khong)?$"
                   r"|^(?:ban )?(?:co )?(?:thay|nhin thay) (?:gi|nhung gi|cai gi) (?:tren|o) man hinh(?: vay| khong)?$")


def as_command(text: str) -> str | None:
    """"nhìn màn hình xem lỗi gì" → /look (the picture goes to the model only for such a sentence)."""
    raw = " ".join((text or "").split())
    folded = fold(raw).strip(" .!?,")
    return f"/look {raw}" if len(folded) < 200 and _LOOK.match(folded) and not _SCREEN.fullmatch(folded) else None


def media_command(arg: str, ctx) -> str:
    """/media next | prev | pause | full | close… | lock: the buttons under a reply."""
    from .opener import chat_key, media
    if not pc.enabled():
        return "Điều khiển máy đang tắt (HUB_PC=0 trong .env)."
    keys = {"next": "next", "prev": "prev", "pause": "pause", "play": "play", "toggle": "toggle", "mute": "mute",
            "up": "volume_up", "down": "volume_down", "full": "full", "thoat": "exit_full", "show": "show", "close": "close",
            "tua": "forward", "lui": "back", "dau": "restart", "status": "status"}
    name = (arg or "").strip().casefold()
    if " " in name or name in {"lap", "sub"}:
        from . import playing, tv_words
        if done := playing.safe(tv_words.command, " ".join((arg or "").split()), ctx):
            return done
    if level := re.fullmatch(r"(?:vol|volume|am luong|âm lượng)\s*(\d{1,3})\s*%?", name):
        from .opener import set_volume
        return set_volume(int(level.group(1)))
    if name == "lock":
        return pc.do("lock")
    if name not in keys:
        return "Dùng: /media next | prev | pause | play | mute | up | down | vol 50 | tua | lui | dau | full | thoat | show | close | status | den 2:10 | toc do 1.5 | phu de [tat] | lap | thoi lap | sau <bài>"
    return media(keys[name], 3 if name in {"up", "down"} else 1, key=chat_key(ctx))


# --------------------------------------------------------------------------- apps
_JUNK = re.compile(r"\b(?:uninstall|readme|read me|help|website|web site|manual|documentation|docs|release notes|faqs?|"
                   r"about|license|sample|module docs|go cai dat)\b")
ALIASES = {"may tinh bo tui": "calculator", "may tinh cam tay": "calculator", "so tay": "notepad",
           "cai dat": "settings", "trinh quan ly tac vu": "task manager", "ve": "paint", "may anh": "camera",
           "thu muc": "file explorer", "ppt": "powerpoint", "vs code": "visual studio code", "vscode": "visual studio code",
           "chrome": "google chrome", "edge": "microsoft edge"}
APP_FIRST = {"zalo", "spotify", "messenger", "telegram"}           # installed app before the web page of the same name


def _windows_apps() -> list[dict]:
    code, out = pc.powershell("Get-StartApps | Select-Object Name,AppID | ConvertTo-Json -Compress", timeout=40)
    rows = json.loads(out) if code == 0 and out else []
    rows = rows if isinstance(rows, list) else [rows]
    apps = [{"name": str(r["Name"]), "id": str(r["AppID"])} for r in rows if r.get("Name") and r.get("AppID")]
    apps = [a for a in apps if not (re.match(r"[A-Za-z]:\\", a["id"]) and os.path.isdir(a["id"]))]      # a shortcut to a folder is no program
    names = {fold(a["name"]) for a in apps}
    return apps + [a for a in _desktop_shortcuts() if fold(a["name"]) not in names]


_SHORTCUTS = ("$s=New-Object -ComObject WScript.Shell; @('Desktop','CommonDesktopDirectory' | % { Get-ChildItem ([Environment]::GetFolderPath($_)) -Filter *.lnk "
              "-ErrorAction SilentlyContinue } | % { @{ path=$_.FullName; target=$s.CreateShortcut($_.FullName).TargetPath } }) | ConvertTo-Json -Compress")


def _desktop_shortcuts() -> list[dict]:
    """Programs the user starts from the desktop; many small ones are in no Start menu."""
    try:
        code, out = pc.powershell(_SHORTCUTS, timeout=40)
        rows = json.loads(out) if code == 0 and out else []
    except (OSError, ValueError, subprocess.SubprocessError):
        return []
    found = []
    for row in rows if isinstance(rows, list) else [rows]:
        path, target = str(row.get("path") or ""), str(row.get("target") or "")
        if target.casefold().endswith((".exe", ".cmd", ".bat", ".lnk")):
            name = re.sub(r"(?: - (?:shortcut|lối tắt))$", "", re.split(r"[\\/]", path)[-1][:-4], flags=re.IGNORECASE)
            found.append({"name": re.sub(r"\.(?:exe|cmd|bat)$", "", name, flags=re.IGNORECASE), "id": target, "path": path})
    return found


def _other_apps() -> list[dict]:
    if sys.platform == "darwin":
        return [{"name": p.stem, "id": str(p)} for root in ("/Applications", "/System/Applications")
                for p in Path(root).glob("*.app")]
    found = []
    for root in (Path("/usr/share/applications"), Path.home() / ".local/share/applications"):
        for path in root.glob("*.desktop") if root.is_dir() else ():
            name = re.search(r"(?m)^Name=(.+)$", path.read_text(encoding="utf-8", errors="replace"))
            if name:
                found.append({"name": name.group(1).strip(), "id": path.stem})
    return found


def installed_apps(refresh: bool = False) -> list[dict]:
    cache = data_dir() / "programs.json"
    if not refresh:
        try:
            if time.time() - cache.stat().st_mtime < CACHE_SECONDS:
                return json.loads(cache.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    apps = _windows_apps() if os.name == "nt" else _other_apps()
    if apps:
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(apps, ensure_ascii=False), encoding="utf-8")
    return apps


def match_apps(query: str, apps: list[dict]) -> list[tuple[int, dict]]:
    """(score, app) best first: 100 the whole name, 80 the name starts with it ("word" → "Word 2016"), 60 all words."""
    wanted = fold(" ".join((query or "").split()))
    if wanted in {"doc", "docx", "file doc", "file word"} and "đ" not in query.casefold():      # "đọc" folds to the same letters
        wanted = "word"
    wanted = " ".join(re.split(r"[^\w+#.]+", ALIASES.get(wanted, wanted))).strip()            # as the names below: "Solitaire & Casual Games"
    if not wanted:
        return []
    found = []
    for app in apps:
        name = " ".join(re.split(r"[^\w+#.]+", fold(app["name"]))).strip()
        if _JUNK.search(name) and name != wanted:
            continue
        words = name.split()
        score = 100 if name == wanted else 80 if name.startswith(wanted + " ") or name == f"microsoft {wanted}" else \
            60 if all(w in words for w in wanted.split()) else 0
        if score:
            found.append((score, app))
    return sorted(found, key=lambda x: (-x[0], len(x[1]["name"])))


def launch(app: dict, popen=subprocess.Popen) -> str:
    """'' when the system was asked to start it."""
    if os.name == "nt":
        argv = ["explorer.exe", app.get("path") or f"shell:AppsFolder\\{app['id']}"]
    elif sys.platform == "darwin":
        argv = ["open", app["id"]]
    else:
        argv = ["gtk-launch", app["id"]]
    try:
        popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as exc:
        return f"Không mở được: {exc}"
    return ""


FOLDERS = {"downloads": "Downloads", "download": "Downloads", "tai ve": "Downloads", "tai xuong": "Downloads", "desktop": "Desktop", "man hinh nen": "Desktop",
           "documents": "Documents", "tai lieu": "Documents", "pictures": "Pictures", "anh": "Pictures", "hinh anh": "Pictures", "videos": "Videos",
           "music": "Music", "nhac": "Music"}
_FOLDER = re.compile(r"(?:thu muc|folder) (?P<name>.+)")


def open_folder(name: str, start=None) -> str | None:
    """One of the usual folders, or None when ``name`` is not one of them ("thư mục downloads", "file explorer")."""
    from .quick import Reply
    folded = fold(name).strip()
    found = _FOLDER.fullmatch(folded)
    if folded in {"file explorer", "explorer", "thu muc", "my computer", "this pc"}:
        path = Path.home()
    elif found and found["name"] in FOLDERS:
        path = next((p for p in (Path.home() / FOLDERS[found["name"]], Path.home() / "OneDrive" / FOLDERS[found["name"]]) if p.is_dir()), Path.home())
    else:
        return None
    if start is None and os.name != "nt":
        return Reply("Mở thư mục mới hỗ trợ Windows.", ok=False)
    (start or os.startfile)(str(path))
    return f"📂 Đã mở thư mục {path.name} trên máy tính."


def app_command(arg: str, _ctx, apps=None, start=launch) -> str:
    from .quick import Reply
    query = (arg or "").strip()
    if pc.enabled() and start is launch and (folder := open_folder(query)):
        return folder
    if not pc.enabled():
        return "Điều khiển máy đang tắt (HUB_PC=0 trong .env)."
    if not query:
        return "Dùng: `/app <tên ứng dụng>`, ví dụ `/app word`, `/app máy tính bỏ túi`."
    found = match_apps(query, apps if apps is not None else installed_apps())
    if not found and apps is None:
        found = match_apps(query, installed_apps(refresh=True))          # installed since the list was read
    if not found:
        return f"Không thấy ứng dụng «{query}» trên máy."
    best = [app for score, app in found if score == found[0][0]]
    if len(best) > 1 and found[0][0] < 100 and len({a["name"] for a in best}) > 1 and found[0][0] < 80:
        return Reply(f"Có {len(best)} ứng dụng khớp «{query}», chọn một:",
                     buttons=[[(a["name"][:40], f"/app {a['name']}")] for a in best[:6] if len(a["name"].encode()) < 50])
    from . import windows
    real = start is launch and windows.supported()
    before = {w.handle for w in windows.open_windows()} if real else set()
    if error := start(best[0]):
        return Reply(error, ok=False)
    name = best[0]["name"]
    if not real:
        return f"🚀 Đã mở {name} trên máy tính."
    window = windows.wait_new(before, lambda w: w.handle not in before or _same_app(name, w), 12)
    if window and windows.show(window.handle):
        return f"🚀 Đã mở {name}, đang ở trên màn hình."
    if window:
        why = "máy đang khoá màn hình" if windows.locked() else "cửa sổ đang nằm sau cửa sổ khác"
        return Reply(f"🚀 {name} đã mở nhưng {why}.", ok=False)
    return Reply(f"Đã gọi mở {name} nhưng sau 12 giây chưa thấy cửa sổ nào hiện ra (có thể đang khởi động).", ok=False)


def _same_app(name: str, window) -> bool:
    words = [w for w in fold(name).split() if len(w) > 2 and not w.isdigit()]
    return bool(words) and any(w in fold(f"{window.title} {window.program}") for w in words)


_OPEN_APP = re.compile(r"^(?:(?:hay|vui long|lam on) )?(?:mo|bat|khoi dong|open|launch|start)"
                       r"(?: (?:giup|gium|ho|cho)(?: (?:toi|minh|tui))?)? (?P<app>(?:app|ung dung|phan mem|chuong trinh) )?(?P<name>.+)$")


def _several(name: str, ctx, apps, start) -> str | None:
    """"mở word với chrome lên": each name one program, or nothing at all is opened here."""
    from .quick import Reply
    names = [re.sub(r"(?: (?:len|ra|di|luon|giup|gium|cho|toi|minh|nhe|nha))+$", "", re.sub(r"^(?:mo|bat|ca|them|app) ", "", n.strip()))
             for n in re.split(r"\s*,\s*(?:va |voi )?| (?:va|voi|cung|cung voi|roi) ", name)]
    if not 2 <= len(names) <= 4 or not all(names):
        return None
    known = apps if apps is not None else installed_apps()
    found = [match_apps(n, known) for n in names]
    if any(not f or f[0][0] < 80 for f in found):
        return None
    replies = [app_command(f[0][1]["name"], ctx, [f[0][1]], start) for f in found]
    return Reply("\n".join(str(r) for r in replies), ok=all(getattr(r, "ok", True) for r in replies))


def natural_app(text: str, ctx, apps=None, start=launch) -> str | None:
    """"mở word", "mở ứng dụng zalo"; only a confident match, so "mở …" about a page or a file goes on."""
    from .opener import _NOT_OURS, _POLITE, _QUESTION, sites
    folded = _POLITE.sub("", fold(" ".join((text or "").split())).strip(" .!")).strip()
    found = _OPEN_APP.match(folded)
    if found and "?" not in text and pc.enabled() and start is launch and (folder := open_folder(found["name"].strip())):
        return folder
    if not found or "?" in text or len(folded) > 70 or _NOT_OURS.search(folded) or _QUESTION.search(folded):
        return None
    name = re.sub(r"(?: (?:len|ra))?(?: (?:giup|gium|dum|cho)(?: (?:toi|minh|em))?)?$", "", found["name"].strip()).strip() or found["name"].strip()
    if pc.enabled() and re.search(r",| (?:va|voi|cung|roi) ", name) and (done := _several(name, ctx, apps, start)):
        return done
    if not pc.enabled() or len(name.split()) > 5 or not found["app"] and name in sites() and name not in APP_FIRST:
        return None
    matches = match_apps(name, apps if apps is not None else installed_apps())
    if not matches or matches[0][0] < (60 if found["app"] else 80):
        return app_command(name, ctx, apps, start) if found["app"] else None
    return app_command(matches[0][1]["name"], ctx, [matches[0][1]], start)
