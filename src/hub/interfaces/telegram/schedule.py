"""Daily scheduled commands for the Telegram bot (``/schedule 07:30 /research tin AI hôm nay``).

Pure Python and stored as JSON in the hub data directory, so it needs no job-queue extra and
can be unit tested without Telegram. Times are the machine's local time. A run that was missed
while the bot was offline is only caught up within ``HUB_SCHEDULE_CATCHUP_MINUTES`` (default 30):
a 07:00 digest is not sent at 15:00 just because the bot started late.
"""
from __future__ import annotations

import json
import os
import re
import threading
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from pathlib import Path

from ...memory.store import data_dir

MAX_SCHEDULES = 10
_TIME = re.compile(r"^([01]?\d|2[0-3])[:hH.]([0-5]\d)$")


@dataclass
class Schedule:
    id: str
    time: str                 # "HH:MM", local time
    command: str              # what the user would have typed, e.g. "/research tin AI hôm nay"
    chat_id: int
    user_id: int
    last_run: str = ""        # ISO date of the last run, so each schedule fires once a day

    def at(self, day: datetime) -> datetime:
        hour, minute = (int(part) for part in self.time.split(":"))
        return day.replace(hour=hour, minute=minute, second=0, microsecond=0)


def parse_time(raw: str) -> str | None:
    match = _TIME.match((raw or "").strip())
    if not match:
        return None
    return f"{int(match.group(1)):02d}:{match.group(2)}"


def parse_schedule_args(args: str) -> tuple[str, object]:
    """``""``/``list`` → list · ``del <id>`` → delete · ``HH:MM <command>`` → add · else → help."""
    text = " ".join((args or "").split())
    if not text or text.casefold() in {"list", "ls", "danh sách"}:
        return "list", None
    head, _, rest = text.partition(" ")
    if head.casefold() in {"del", "delete", "rm", "xoá", "xóa"}:
        return ("delete", rest.strip()) if rest.strip() else ("help", None)
    when = parse_time(head)
    if when and rest.strip():
        return "add", (when, rest.strip())
    return "help", None


HELP = ("Cách dùng:\n"
        "/schedule 07:30 /research tin AI hôm nay — chạy mỗi ngày lúc 07:30 (giờ máy)\n"
        "/schedule list — xem lịch\n"
        "/schedule del <id> — xoá lịch")


def catchup_minutes() -> int:
    try:
        return max(1, int(os.getenv("HUB_SCHEDULE_CATCHUP_MINUTES", "30")))
    except ValueError:
        return 30


class ScheduleStore:
    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else data_dir() / "schedules.json"
        self._lock = threading.Lock()

    def _read(self) -> list[Schedule]:
        if not self.path.is_file():
            return []
        try:
            rows = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        items = []
        for row in rows if isinstance(rows, list) else []:
            try:
                items.append(Schedule(**row))
            except TypeError:
                continue
        return items

    def _write(self, items: list[Schedule]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps([asdict(item) for item in items], ensure_ascii=False, indent=1),
                       encoding="utf-8")
        tmp.replace(self.path)

    def list(self) -> list[Schedule]:
        with self._lock:
            return sorted(self._read(), key=lambda item: item.time)

    def add(self, when: str, command: str, chat_id: int, user_id: int,
            now: datetime | None = None) -> Schedule:
        when = parse_time(when) or ""
        if not when:
            raise ValueError("Giờ phải có dạng HH:MM, ví dụ 07:30.")
        command = " ".join(command.split())
        if not command:
            raise ValueError("Thiếu lệnh cần chạy.")
        with self._lock:
            items = self._read()
            if len(items) >= MAX_SCHEDULES:
                raise ValueError(f"Tối đa {MAX_SCHEDULES} lịch; xoá bớt bằng /schedule del <id>.")
            item = Schedule(id=uuid.uuid4().hex[:6], time=when, command=command,
                            chat_id=chat_id, user_id=user_id)
            now = now or datetime.now()
            if item.at(now) <= now:
                # Created after today's slot: the first run is tomorrow, not right now.
                item.last_run = now.date().isoformat()
            items.append(item)
            self._write(items)
            return item

    def remove(self, schedule_id: str) -> bool:
        with self._lock:
            items = self._read()
            kept = [item for item in items if item.id != schedule_id.strip()]
            if len(kept) == len(items):
                return False
            self._write(kept)
            return True

    def due(self, now: datetime | None = None) -> list[Schedule]:
        """Schedules to run now; each is marked as run for today before it is returned."""
        now = now or datetime.now()
        today = now.date().isoformat()
        window = timedelta(minutes=catchup_minutes())
        with self._lock:
            items = self._read()
            ready, changed = [], False
            for item in items:
                if item.last_run == today:
                    continue
                slot = item.at(now)
                if slot <= now:
                    item.last_run = today          # missed-too-long runs are skipped for today
                    changed = True
                    if now - slot <= window:
                        ready.append(item)
            if changed:
                self._write(items)
            return ready


def format_schedules(items: list[Schedule]) -> str:
    if not items:
        return "Chưa có lịch nào.\n" + HELP
    lines = ["Lịch chạy hằng ngày (giờ máy):"]
    lines += [f"- {item.id} · {item.time} · {item.command}" for item in items]
    return "\n".join(lines)
