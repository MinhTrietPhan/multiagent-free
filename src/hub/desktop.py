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


def screen_command(_arg: str, _ctx, grab=None) -> str:
    from .quick import Reply
    if not pc.enabled():
        return "Điều khiển máy đang tắt (HUB_PC=0 trong .env)."
    try:
        path = take_screenshot(grab)
    except Exception as exc:          # locked screen, no display, no Pillow
        return f"Không chụp được màn hình: {exc or type(exc).__name__}. (Máy đang khoá hoặc không có màn hình?)"
    return Reply(f"🖥 Màn hình lúc {datetime.now():%H:%M:%S}.", files=[path],
                 buttons=[[("Chụp lại", "/screen"), ("⏯ Dừng/Phát", "/media pause"), ("🔒 Khoá máy", "/media lock")]])


_SCREEN = re.compile(r"(?:(?:hay|ban) )?(?:chup|xem|gui|cho (?:toi|minh) xem)(?: (?:cho )?(?:toi|minh))?(?: (?:anh|hinh))?"
                     r"(?: chup)?(?: lai)? (?:man hinh|screen)(?: may(?: tinh)?)?(?: hien tai| luc nay| bay gio)?"
                     r"(?: (?:giup|gium|ho|cho|gui)(?: (?:cho )?(?:toi|minh))?)?(?: (?:voi|di|nhe|nha))?|screenshot")
_WATCHING = re.compile(r"(?:be|con|may tinh|may|tivi|tv)(?: nha(?: minh)?)? dang (?:xem|mo|chay|phat) (?:gi|cai gi)(?: vay| the)?")


def natural_screen(text: str, ctx) -> str | None:
    folded = fold(" ".join((text or "").split())).strip(" .!?")
    return screen_command("", ctx) if _SCREEN.fullmatch(folded) or _WATCHING.fullmatch(folded) else None


def media_command(arg: str, _ctx) -> str:
    """/media next | prev | pause | mute | up | down | lock: the buttons under a reply."""
    from .opener import MEDIA_DONE, press_media
    if not pc.enabled():
        return "Điều khiển máy đang tắt (HUB_PC=0 trong .env)."
    keys = {"next": "next", "prev": "prev", "pause": "play_pause", "play": "play_pause", "mute": "mute",
            "up": "volume_up", "down": "volume_down"}
    name = (arg or "").strip().casefold()
    if name == "lock":
        return pc.do("lock")
    if name not in keys:
        return "Dùng: /media next | prev | pause | mute | up | down"
    return press_media(keys[name], 3 if name in {"up", "down"} else 1) or MEDIA_DONE[keys[name]]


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
    return [{"name": str(r["Name"]), "id": str(r["AppID"])} for r in rows if r.get("Name") and r.get("AppID")]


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
    cache = data_dir() / "apps.json"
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
    wanted = ALIASES.get(wanted, wanted)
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
        argv = ["explorer.exe", f"shell:AppsFolder\\{app['id']}"]
    elif sys.platform == "darwin":
        argv = ["open", app["id"]]
    else:
        argv = ["gtk-launch", app["id"]]
    try:
        popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as exc:
        return f"Không mở được: {exc}"
    return ""


def app_command(arg: str, _ctx, apps=None, start=launch) -> str:
    from .quick import Reply
    query = (arg or "").strip()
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
    return start(best[0]) or f"🚀 Đã mở {best[0]['name']} trên máy tính."


_OPEN_APP = re.compile(r"^(?:(?:hay|vui long|lam on) )?(?:mo|bat|khoi dong|open|launch|start)"
                       r"(?: (?:giup|gium|ho|cho)(?: (?:toi|minh|tui))?)? (?P<app>(?:app|ung dung|phan mem|chuong trinh) )?(?P<name>.+)$")


def natural_app(text: str, ctx, apps=None, start=launch) -> str | None:
    """"mở word", "mở ứng dụng zalo"; only a confident match, so "mở …" about a page or a file goes on."""
    from .opener import _NOT_OURS, _POLITE, _QUESTION, sites
    folded = _POLITE.sub("", fold(" ".join((text or "").split())).strip(" .!")).strip()
    found = _OPEN_APP.match(folded)
    if not found or "?" in text or len(folded) > 70 or _NOT_OURS.search(folded) or _QUESTION.search(folded):
        return None
    name = found["name"].strip()
    if not pc.enabled() or len(name.split()) > 5 or not found["app"] and name in sites() and name not in APP_FIRST:
        return None
    matches = match_apps(name, apps if apps is not None else installed_apps())
    if not matches or matches[0][0] < (60 if found["app"] else 80):
        return app_command(name, ctx, apps, start) if found["app"] else None
    return app_command(matches[0][1]["name"], ctx, [matches[0][1]], start)
