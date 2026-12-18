"""Tell the user when long work in a program is done: looks at its window once a minute (0 requests).

The words to wait for ("Đã xong", "Có lỗi") are counted when the watch starts; one more of any of them is the news.
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta

from ... import windows
from ...memory.store import data_dir
from ...schedules import _FileLock, fold
from .driver import Driver, PcError

EVERY, LONGEST, MOST = 60, timedelta(hours=24), 5


def _path():
    return data_dir() / "pc_watches.json"


def _lock() -> _FileLock:
    return _FileLock(data_dir() / "pc_watches.lock")


def load() -> list[dict]:
    try:
        rows = json.loads(_path().read_text(encoding="utf-8"))
        return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []
    except (OSError, ValueError):
        return []


def _save(rows: list[dict]) -> None:
    tmp = _path().with_suffix(".tmp")
    tmp.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(_path())


def _texts(page: dict) -> list[str]:
    return [str(r.get("t") or r.get("name") or "") for r in page["rows"]]


def count(page: dict, words: list[str]) -> dict[str, int]:
    texts = [fold(t) for t in _texts(page)]
    return {w: sum(fold(w) in t for t in texts) for w in words}


def add(target: dict, words: list[str], page: dict, now: datetime | None = None) -> str:
    words = [w.strip()[:60] for w in words if w.strip()][:5]
    row = {"id": uuid.uuid4().hex[:6], "app": target["app"], "handle": target["handle"], "pid": target["pid"], "known": target["known"],
           "words": words, "before": count(page, words), "since": (now or datetime.now()).isoformat(), "looked": 0.0}
    with _lock():
        _save([r for r in load() if r["handle"] != row["handle"]][-MOST + 1:] + [row])
    return row["id"]


def clear() -> int:
    with _lock():
        rows = load()
        _save([])
    return len(rows)


def _news(row: dict, page: dict) -> str:
    """What changed, or ''; also lowers the counts when old notices were closed."""
    now = count(page, row["words"])
    grown = [w for w in row["words"] if now[w] > row["before"].get(w, 0)]
    row["before"] = now
    if not grown:
        return ""
    texts = _texts(page)
    at = next(i for i, t in enumerate(texts) if fold(grown[0]) in fold(t))          # the newest notice is listed first
    about = texts[at - 1] if at and len(texts[at]) < 60 else ""
    return f"🖥 {row['app']}: {texts[at][:300]}" + (f" · {about[:150]}" if about else "")


def due(now: datetime | None = None, driver=Driver) -> list:
    from ...quick import Reply
    now = now or datetime.now()
    if not load():
        return []
    with _lock():                                                   # the bot and VS Code share the list
        rows = load()
        mine = [r for r in rows if now.timestamp() - r["looked"] >= EVERY]
        for row in mine:
            row["looked"] = now.timestamp()
        if mine:
            _save(rows)
    out = []
    for row in mine:
        text, picture, over = "", "", now - datetime.fromisoformat(row["since"]) > LONGEST
        if not any(w.handle == row["handle"] and w.pid == row["pid"] for w in windows.open_windows()):
            text = f"🖥 {row['app']} đã đóng trong lúc tôi đang canh việc của nó."
        else:
            hand = driver(row["handle"], row["pid"], row["known"])
            try:
                text = _news(row, hand.look())
                picture = hand.picture() if text else ""
            except PcError:
                pass                                                # busy: next time
            finally:
                hand.close()
        if not text and over:
            text = f"🖥 {row['app']}: đã canh 24 giờ mà chưa thấy xong nên tôi thôi canh."
        with _lock():
            _save([{**r, "before": row["before"]} if r["id"] == row["id"] else r for r in load() if not (text and r["id"] == row["id"])])
        if text:
            out.append(Reply(text, files=[picture] if picture else []))
    return out


def running() -> str:
    rows = load()
    if not rows:
        return "Không canh ứng dụng nào."
    return "Đang canh:\n" + "\n".join(f"- {r['app']}: báo khi có «{'», «'.join(r['words'])}» (từ {r['since'][11:16]})" for r in rows) \
        + "\nThôi canh: `/pc thôi canh`"


