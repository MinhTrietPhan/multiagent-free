"""Waiting for something and then doing one thing, once (0 requests): ``<data dir>/watches.json``.

    video     the YouTube video on the screen ends → it starts again, or another one plays
    window    a program is done: its title stops telling how far it is, it says "xong" / "done", or it closes
    download  nothing is coming into the Downloads folder any more, and the files are there
    price     a coin or a currency is under or over a limit
    process   a program without a window ends, or its port does not answer any more (hub.proc_watch)
    github    a repository has something new; stays until the user drops it (hub.repo_watch)

``hub.background`` calls ``due()`` every few seconds; each row says when it is worth looking again, so a film of two hours
costs a handful of looks. A row that did its work, or whose subject is gone, removes itself.
"""
from __future__ import annotations

import json
import re
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from . import windows
from .faults import swallowed
from .memory.store import data_dir
from .schedules import _FileLock, fold

MOST, LONGEST = 12, timedelta(hours=24)
NEAR = 14                                              # seconds before the end of a video when waiting for it is worth it


def _path():
    return data_dir() / "watches.json"


def _lock() -> _FileLock:
    return _FileLock(data_dir() / "watches.lock")


def load() -> list[dict]:
    try:
        rows = json.loads(_path().read_text(encoding="utf-8"))
        return [r for r in rows if isinstance(r, dict) and r.get("kind") in LOOKS] if isinstance(rows, list) else []
    except (OSError, ValueError):
        return []


def _save(rows: list[dict]) -> None:
    tmp = _path().with_suffix(".tmp")
    tmp.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(_path())


def add(kind: str, ctx, about: str, then: str = "", first: float = 0, now: datetime | None = None, **more) -> dict:
    """``about``: what is waited for, in words. ``then``: what to do. ``first``: seconds until the first look."""
    now = now or datetime.now()
    row = {"id": uuid.uuid4().hex[:6], "kind": kind, "about": about, "then": then, "chat": getattr(ctx, "chat_id", 0) or 0, "since": now.isoformat(timespec="seconds"),
           "look": now.timestamp() + first, **more}
    with _lock():
        rows = load()
        if len(rows) >= MOST:
            raise ValueError(f"Đang canh {MOST} việc rồi, bỏ bớt một việc trước đã.")
        _save([*rows, row])
    return row


def drop(wanted) -> list[dict]:
    """Remove the rows ``wanted(row)`` is true for; returns them."""
    with _lock():
        rows = load()
        gone = [r for r in rows if wanted(r)]
        if gone:
            _save([r for r in rows if r not in gone])
    return gone


# --------------------------------------------------------------------------- the video on the screen
def _video(row: dict, now: datetime):
    """The end of the video ``row["title"]``. Returns None (look again), "" (over, nothing to say) or the news."""
    from . import opener, playing
    if any(r["kind"] == "video" and r["id"] != row["id"] and r["since"] <= row["since"] and r["then"] and r["title"] == row["title"] for r in _before(row)):
        row["look"] = now.timestamp() + 20                                     # another one plays first
        return None
    state = playing.tv().state() if playing.is_open() else None
    if state is None or not state.video:
        return "" if row.get("left") is None or row["left"] > 60 else _next(row, opener)
    if state.title != row["title"]:                                            # the user chose another one, or YouTube went on by itself
        return _next(row, opener) if (row["then"] or row.get("act")) and (row.get("left") or 999) <= 60 else ""
    left = max(0.0, state.length - state.time) if state.length else 60.0
    row["left"] = left
    if state.paused and left > 2:
        row["look"] = now.timestamp() + 20
        return None
    if left > NEAR:
        row["look"] = now.timestamp() + min(60.0, max(10.0, left / 2 - 5))      # half: it may play at double speed
        return None
    if left > 1.5:
        time.sleep(left - 1.5)
        state = playing.tv().state()
        if state is None or state.title != row["title"]:
            return _next(row, opener)
    if row["then"] or row.get("act"):
        return _next(row, opener)
    playing.tv().control("restart")
    playing.tv().control("play") if state.paused else None
    row["left"], row["look"] = None, now.timestamp() + 20
    return None


def _before(row: dict) -> list[dict]:
    rows = load()
    at = next((n for n, r in enumerate(rows) if r["id"] == row["id"]), 0)
    return rows[:at]


def _next(row: dict, opener):
    if row.get("act"):
        return _finish(row, f"«{row['title']}» đã phát hết.")
    if not row["then"]:
        return ""
    from . import playing
    state = playing.tv().state() if playing.is_open() else None
    reply = opener.play_youtube(row["then"], full=bool(state and state.fullscreen))
    now_on = playing.tv().state() if playing.is_open() else None
    with _lock():                                                              # the others wait for the end of the new one
        _save([{**r, "title": now_on.title, "left": None, "look": time.time() + 20} if r["kind"] == "video" and r["title"] == row["title"] and r["then"] and r["id"] != row["id"] and now_on else r
               for r in load()])
    return reply


# --------------------------------------------------------------------------- a program
_PROGRESS = re.compile(r"\d{1,3}(?:[.,]\d+)? ?%|\b(?:rendering|exporting|processing|converting|encoding|installing|downloading|copying|extracting|compressing|building|uploading|dang (?:render|xuat|tao|xu ly|chay|tai|cai|nen|lam|chep))\b")
_DONE = re.compile(r"\b(?:done|complete[d]?|finished|success(?:ful(?:ly)?)?|xong|hoan tat|hoan thanh|thanh cong|100 ?%)")
WORDS = ["Đã xong", "Hoàn tất", "Hoàn thành", "Có lỗi", "Completed", "Finished"]


def progress(title: str) -> bool:
    """The title tells how far the work is ("Rendering 45%")."""
    said = fold(title)
    return bool(_PROGRESS.search(said)) and not re.search(r"\b100 ?%", said)


def _inside(handle: int, pid: int, words: list[str]) -> dict | None:
    """How often each word stands in the window; None when it cannot be read."""
    from .agents.pc.driver import Driver
    from .agents.pc.watch import count
    hand = None
    try:
        hand = Driver(handle, pid)
        return count(hand.look(), words)
    except Exception:                                                          # busy, closed to other programs: the title is left
        swallowed()
        return None
    finally:
        if hand is not None:
            hand.close()


def words_in(window) -> dict:
    """What a watch on this window compares with later."""
    from .agents.pc.policy import refuse
    from .agents.pc.profiles import profile_for
    if refuse(window.program):
        return {"words": [], "before": None}
    words = profile_for(window.program, window.title).get("watch") or WORDS
    return {"words": words, "before": _inside(window.handle, window.pid, words)}


def _window(row: dict, now: datetime):
    row["look"] = now.timestamp() + 20
    window = next((w for w in windows.open_windows() if w.handle == row["handle"] and w.pid == row["pid"]), None)
    if window is None:
        return _finish(row, f"{row['about']} đã xong hoặc đã đóng: cửa sổ không còn nữa.")
    if _DONE.search(fold(window.title)) and not _DONE.search(fold(row["title"])):
        return _finish(row, f"{row['about']} báo xong: «{window.title[:90]}».")
    if progress(window.title):
        row["title"], row["quiet"] = window.title, 0
        return None
    if progress(row["title"]):                                                 # it told how far it was, and stopped: seen twice
        row["quiet"] = row.get("quiet", 0) + 1
        return _finish(row, f"{row['about']} đã xong: tiêu đề không còn ghi đang chạy nữa («{window.title[:80]}»).") if row["quiet"] >= 2 else None
    if row.get("before") is not None and now.timestamp() - row.get("read", 0) >= 60:
        row["read"] = now.timestamp()
        if (found := _inside(row["handle"], row["pid"], row["words"])) is not None:
            grown = [w for w in row["words"] if found[w] > row["before"].get(w, 0)]
            row["before"] = found
            if grown and "lỗi" in grown[0]:
                return f"⚠️ {row['about']} hiện «{grown[0]}»." + (" Tôi không làm bước sau nữa." if row.get("act") else "")
            if grown:
                return _finish(row, f"{row['about']} hiện «{grown[0]}».")
    return None


# --------------------------------------------------------------------------- downloads
PARTIAL = {".crdownload", ".part", ".partial", ".download", ".opdownload", ".aria2", ".!ut", ".!qb"}


def _downloads() -> list[Path]:
    from .find_files import roots
    out = []
    for folder in roots().get("Downloads", []):
        try:
            out += [p for p in Path(folder).iterdir() if p.is_file()]
        except OSError:
            continue
    return out


def partials() -> list[Path]:
    """Files on their way: touched in the last day, so that one given up long ago is not waited for."""
    out = []
    for path in _downloads():
        try:
            if path.suffix.casefold() in PARTIAL and time.time() - path.stat().st_mtime < 86400:
                out.append(path)
        except OSError:
            continue
    return out


def clean_name(path: Path) -> str:
    return "file chưa rõ tên" if re.match(r"Unconfirmed \d+$|Chưa xác nhận", path.stem) else path.stem


def _download(row: dict, now: datetime):
    row["look"] = now.timestamp() + 15
    if partials():
        row["quiet"] = 0
        return None
    row["quiet"] = row.get("quiet", 0) + 1                                     # the browser renames the file: seen twice
    if row["quiet"] < 2:
        return None
    since, here = datetime.fromisoformat(row["since"]).timestamp(), []
    for path in _downloads():
        try:
            if path.name in row["names"] or path.stat().st_ctime >= since:
                here.append(path.name)
        except OSError:
            continue
    if here:
        return _finish(row, f"Tải xong: {', '.join(here[:3])}{f' và {len(here) - 3} file nữa' if len(here) > 3 else ''}.")
    return f"⚠️ {', '.join(row['names'][:3])} không còn tải nữa nhưng cũng không thấy file, có thể đã bị huỷ." + (" Tôi không làm bước sau nữa." if row.get("act") else "")


# --------------------------------------------------------------------------- prices
def price(coin: str, code: str, unit: str) -> float:
    from . import facts
    return float(facts.coin(coin)[unit]) if coin else facts.rate(code)[1]


def _price(row: dict, now: datetime):
    from .facts import _vn
    row["look"] = now.timestamp() + 600
    at = price(row["coin"], row["code"], row["unit"])
    if not (at < row["limit"] if row["below"] else at > row["limit"]):
        return None
    return _finish(row, f"{row['about']}: hiện {_vn(at)} {'USD' if row['unit'] == 'usd' else '₫'}.")


def _finish(row: dict, what: str):
    """The news, after doing what was asked for then."""
    from . import pc
    from .quick import Reply
    act = row.get("act") or ""
    if act in {"", "notify"}:
        return f"✅ {what}"
    done = pc.with_cancel(act, pc.do(act))
    return Reply(f"✅ {what}\n{done}", buttons=getattr(done, "buttons", []))


def _process(row: dict, now: datetime):
    from .proc_watch import look
    return look(row, now)


def _github(row: dict, now: datetime):
    from .repo_watch import look
    return look(row, now)


LOOKS = {"video": _video, "window": _window, "download": _download, "price": _price, "process": _process, "github": _github}
STAYS = {"process", "github"}                          # news does not end them; ``row["over"]`` does
DAYS = {"price": 30, "process": 90, "github": 3650}


# --------------------------------------------------------------------------- looking (hub.background)
def due(now: datetime | None = None) -> list:
    """The news of the watches that are over."""
    now = now or datetime.now()
    if not load():
        return []
    with _lock():                                                              # the bot and VS Code share the list
        rows = load()
        mine = [r for r in rows if r["look"] <= now.timestamp()]
        for row in mine:
            row["look"] = now.timestamp() + 60                                 # claimed; the look itself says when to come back
        if mine:
            _save(rows)
    out = []
    for claimed in mine:
        row = next((r for r in load() if r["id"] == claimed["id"]), None)       # the one before may have changed it
        if row is None or row["title" if "title" in row else "id"] != claimed["title" if "title" in row else "id"]:
            continue
        days = DAYS.get(row["kind"], 0)
        over = now - datetime.fromisoformat(row["since"]) > (timedelta(days=days) if days else LONGEST)
        try:
            news = LOOKS[row["kind"]](row, now)
        except Exception as exc:
            row["failed"] = row.get("failed", 0) + 1
            news = f"⚠️ Tôi thôi canh {row['about']}: {type(exc).__name__}: {exc}" if row["failed"] >= 5 else None
        if news is None and over:
            news = "" if row["kind"] == "video" else f"👀 Đã canh {row['about']} {f'{days} ngày' if days else '24 giờ'} mà chưa thấy nên tôi thôi."
        keep = news is None or row["kind"] in STAYS and not (row.get("over") or over or row.get("failed", 0) >= 5)
        with _lock():
            _save([row if r["id"] == row["id"] else r for r in load() if keep or r["id"] != row["id"]])
        if news:
            out.append(news)
    return out
