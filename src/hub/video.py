"""/video: hand a topic to the user's own video tool and send the file back when it is ready (0 requests).

The hub makes no video. HUB_VIDEO_COMMAND in .env names the tool, for example

    HUB_VIDEO_COMMAND='"D:\\tools\\python.exe" "D:\\tools\\make_video.py" --topic "{input}" --out "{output}"'

(single quotes around the whole value: .env cannot read it otherwise; the settings page adds its own).

``{input}`` is the text after /video and ``{output}`` the .mp4 to write (or set HUB_VIDEO_OUTPUT to the folder where the
tool puts its files). The command is split once and started without a shell, so the topic is always one argument and can
never add a command. It runs in the background, one at a time, without the hub's keys in its environment.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import threading
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from .guard import needs_pin
from .memory.store import data_dir
from .schedules import _FileLock, fold

VIDEO_TYPES = {".mp4", ".mov", ".webm", ".mkv"}
MAX_SEND = 49 * 1024 * 1024
KEEP_JOBS = 20
SETUP = ("Chưa nối công cụ làm video. Agent Hub không tự dựng video, nó chỉ gọi công cụ của bạn và gửi file về.\n"
         "Điền vào .env (bọc cả lệnh trong nháy đơn), ví dụ:\n"
         "`HUB_VIDEO_COMMAND='\"D:\\tools\\python.exe\" \"D:\\tools\\make_video.py\" --topic \"{input}\" --out \"{output}\"'`\n"
         "hoặc ở Cài đặt → Việc hằng ngày trong VS Code (không cần nháy đơn).\n"
         "`{input}` là chữ sau /video, `{output}` là file .mp4 cần ghi (hoặc đặt `HUB_VIDEO_OUTPUT` là thư mục công cụ lưu video).")
HELP = "`/video <chủ đề>` làm video ở nền · `/video` xem trạng thái · `/video dừng` · `/video gửi <mã>` gửi lại file"
_running: dict[str, subprocess.Popen] = {}


def _folder() -> Path:
    return data_dir() / "videos"


def _lock() -> _FileLock:
    return _FileLock(data_dir() / "videos.lock")


def _load() -> list[dict]:
    try:
        rows = json.loads((_folder() / "jobs.json").read_text(encoding="utf-8"))
        return rows if isinstance(rows, list) else []
    except (OSError, ValueError):
        return []


def _save(rows: list[dict]) -> None:
    _folder().mkdir(parents=True, exist_ok=True)
    tmp = _folder() / "jobs.tmp"
    tmp.write_text(json.dumps(rows[-KEEP_JOBS:], ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(_folder() / "jobs.json")


def _set(job_id: str, **values) -> None:
    with _lock():
        _save([{**j, **values} if j["id"] == job_id else j for j in _load()])


def timeout_minutes() -> int:
    try:
        return max(1, min(600, int(os.getenv("HUB_VIDEO_TIMEOUT", "60"))))
    except ValueError:
        return 60


def build_argv(template: str, topic: str, output: Path) -> list[str]:
    """The configured command split into arguments first, filled in afterwards: the topic cannot add arguments."""
    parts = shlex.split(template, posix=os.name != "nt")
    if os.name == "nt":                                  # non-posix mode keeps the quotes
        parts = [p[1:-1] if len(p) > 1 and p[0] == p[-1] and p[0] in "\"'" else p for p in parts]
    return [p.replace("{input}", topic).replace("{output}", str(output)) for p in parts]


def _environment() -> dict[str, str]:
    from .agents.code.commands import _SECRET_ENV
    return {k: v for k, v in os.environ.items() if not _SECRET_ENV.search(k)} | {"PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}


def _result(job: dict) -> Path | None:
    """The file the tool made: {output}, or the newest video in HUB_VIDEO_OUTPUT written since the job began."""
    target = Path(job["output"])
    if target.is_file() and target.stat().st_size:
        return target
    folder = os.getenv("HUB_VIDEO_OUTPUT", "").strip()
    if not folder or not Path(folder).is_dir():
        return None
    since = datetime.fromisoformat(job["started"]).timestamp() - 2
    made = [p for p in Path(folder).rglob("*") if p.suffix.lower() in VIDEO_TYPES and p.stat().st_mtime >= since]
    return max(made, key=lambda p: p.stat().st_mtime) if made else None


def _tail(job: dict) -> str:
    try:
        lines = (_folder() / f"{job['id']}.log").read_text(encoding="utf-8", errors="replace").strip().splitlines()
    except OSError:
        return ""
    return "\n".join(line[:200] for line in lines[-6:])


def _finish(job: dict, process: subprocess.Popen) -> None:
    """In its own thread: wait for the tool, then leave the outcome for the background loop to deliver."""
    from .agents.code.commands import _kill_tree
    try:
        code = process.wait(timeout=timeout_minutes() * 60)
        state = "ok" if code == 0 else "failed"
    except subprocess.TimeoutExpired:
        _kill_tree(process)
        state = "timeout"
    _running.pop(job["id"], None)
    if next((j for j in _load() if j["id"] == job["id"]), {}).get("state") != "stopped":
        _set(job["id"], state=state)


def start(topic: str, ctx, popen=subprocess.Popen) -> str:
    from .background import nobody_listening
    from .quick import Reply
    job_id = uuid.uuid4().hex[:6]
    _folder().mkdir(parents=True, exist_ok=True)
    job = {"id": job_id, "topic": topic[:300], "started": datetime.now().isoformat(timespec="seconds"), "state": "running",
           "output": str(_folder() / f"{job_id}.mp4"), "chat_id": ctx.chat_id, "told": False, "owner": os.getpid()}
    try:
        argv = build_argv(os.getenv("HUB_VIDEO_COMMAND", ""), topic, Path(job["output"]))
        with (_folder() / f"{job_id}.log").open("wb") as log:
            extra = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {"start_new_session": True}
            process = popen(argv, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, env=_environment(),
                            cwd=str(_folder()), **extra)
    except (OSError, ValueError) as exc:
        return f"Không chạy được công cụ làm video: {exc}\nKiểm tra HUB_VIDEO_COMMAND."
    with _lock():
        _save([*_load(), job])
    _running[job_id] = process
    threading.Thread(target=_finish, args=(job, process), name="hub-video", daemon=True).start()
    text = f"🎬 Đang làm video «{topic[:80]}». Xong tôi gửi file về đây."
    if warning := nobody_listening(ctx):
        text += f"\n{warning}"
    return Reply(text, buttons=[[("Trạng thái", "/video"), ("⏹ Dừng", "/video dừng")]])


def _minutes(job: dict) -> int:
    return int((datetime.now() - datetime.fromisoformat(job["started"])).total_seconds() // 60)


@needs_pin("video")
def video_command(arg: str, ctx, popen=subprocess.Popen) -> str:
    from .agents.code.commands import _kill_tree
    from .quick import Reply
    topic = " ".join((arg or "").split())
    jobs = _load()
    busy = next((j for j in jobs if j["state"] == "running"), None)
    resend = re.fullmatch(r"gui ([0-9a-f]{6})", fold(topic))
    if fold(topic) in {"dung", "stop", "huy"}:
        if busy is None:
            return "Không có video nào đang làm."
        process = _running.get(busy["id"])
        if process is None:
            return "Video này được bắt đầu ở một cửa sổ khác của Agent Hub (bot hoặc VS Code); hãy dừng ở đó."
        _set(busy["id"], state="stopped", told=True)
        _kill_tree(process)
        return "⏹ Đã dừng làm video."
    if resend:
        job = next((j for j in jobs if j["id"] == resend.group(1)), None)
        path = _result(job) if job else None
        return Reply(f"🎬 {job['topic'][:80]}", files=[path]) if path else "Không còn file video này."
    if not os.getenv("HUB_VIDEO_COMMAND", "").strip():
        return SETUP
    if not topic:
        names = {"running": "đang làm", "ok": "xong", "failed": "lỗi", "timeout": "quá giờ", "stopped": "đã dừng", "lost": "bị ngắt"}
        lines = [f"- `{j['id']}` {names.get(j['state'], j['state'])}" + (f" ({_minutes(j)} phút)" if j["state"] == "running" else "")
                 + f" · {j['topic'][:60]}" for j in jobs[-5:][::-1]]
        return "\n".join(["🎬 **Video**", *lines, "", HELP]) if lines else HELP
    if busy:
        return f"Đang làm một video khác ({_minutes(busy)} phút): «{busy['topic'][:60]}». Chờ xong hoặc `/video dừng`."
    return start(topic, ctx, popen)


def due(now: datetime | None = None) -> list[tuple[dict, str]]:
    """Finished jobs nobody has been told about yet (claimed under the lock: told once)."""
    from .quick import Reply
    now = now or datetime.now()
    if not (_folder() / "jobs.json").is_file():
        return []
    with _lock():
        jobs, ready = _load(), []
        for job in jobs:
            if job["state"] == "running" and job["owner"] != os.getpid() \
                    and now - datetime.fromisoformat(job["started"]) > timedelta(minutes=timeout_minutes() + 5):
                job["state"] = "lost"                   # the hub that started it was closed
            if job["state"] != "running" and not job["told"]:
                job["told"] = True
                ready.append(job)
        if ready:
            _save(jobs)
    out = []
    for job in ready:
        path, name = _result(job), f"«{job['topic'][:80]}»"
        if path is None:
            why = {"timeout": f"quá {timeout_minutes()} phút nên đã dừng", "ok": "công cụ chạy xong nhưng không thấy file video",
                   "lost": "Agent Hub bị đóng giữa chừng"}.get(job["state"], "công cụ báo lỗi")
            tail = _tail(job)
            out.append((job, f"🎬 Video {name} không xong: {why}." + (f"\n```\n{tail}\n```" if tail else "")))
        elif path.stat().st_size > MAX_SEND:
            out.append((job, f"🎬 Video {name} đã xong nhưng nặng {path.stat().st_size // 1048576} MB, quá giới hạn 49 MB của bot.\n{path}"))
        else:
            out.append((job, Reply(f"🎬 Video {name} đã xong.", files=[path])))
    return out
