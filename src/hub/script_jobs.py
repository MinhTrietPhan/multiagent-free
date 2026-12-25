"""«mỗi ngày 8h sáng chạy script sao_luu.py ngoài desktop»: a file of the user runs by itself, and they hear how it went.

    "mỗi 30 phút chạy kiem_tra.py" · "8h tối nay chạy D:\\viec\\bao cao.ps1"        plain words set it
    /script · /script <file> [tham số] · /script bo <số | tên> · /script lai <số>      see, run now, drop, run again

Only a file the user named and that is really there: the chat model has no /script, and hub.act refuses a file the user did not write.
The times are kept like the other schedules (hub.schedules) in a file of their own: a script may take long, so it runs in a
thread of ``hub.background`` and holds up neither the chat nor another job. 0 requests; at most 1 for an error no rule knows.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
import threading
import unicodedata
from datetime import datetime, timedelta
from pathlib import Path

from . import guard, process, procs, why
from .faults import swallowed
from .memory.store import data_dir
from .schedules import ScheduleStore, fmt_at, fold, next_run

KINDS = (".py", ".pyw", ".ps1", ".bat", ".cmd", ".js", ".mjs", ".exe", ".sh")
MOST = 20
LATE = timedelta(hours=6)                                  # the computer was off at 8:00: run it when it is on again
OUTPUT = 1500
_EXT = "|".join(k[1:] for k in KINDS)
_PATH = re.compile(rf"[\"“«']([^\"”»'\n]+?\.(?:{_EXT}))[\"”»']|([A-Za-z]:[\\/][^\"\n]*?\.(?:{_EXT}))(?=\s|$|,)|(?<![\w.\\/-])([\w.-]+\.(?:{_EXT}))(?![\w])", re.IGNORECASE)
_RUN = re.compile(r"\b(?:chay|khoi dong|thuc thi|run)\b")
_NOT = re.compile(r"\b(?:nhac|viet|tao|sua|code|ham|cach|the nao|tai sao|vi sao|la gi|loi|test)\b|\bxong (?:thi|roi)\b.*\b(?:tat may|khoa may)\b")
_running: dict[str, threading.Thread] = {}
_lock = threading.Lock()
_looked = False
_told: list = []                                           # events of finished runs, handed over at the next look


def minutes() -> int:
    try:
        return max(1, int(os.getenv("HUB_SCRIPT_MINUTES", "30")))
    except ValueError:
        return 30


def store() -> ScheduleStore:
    return ScheduleStore(data_dir() / "script_jobs.json", limit=MOST, catchup=LATE, told=timedelta(hours=20))


# --------------------------------------------------------------------------- which file, and how it is started
def find_file(name: str, said: str = "") -> list[Path]:
    from .find_files import parse, search
    path = Path(name.strip()).expanduser()
    if path.is_absolute():
        return [path] if path.is_file() else []
    words = [w for w in re.split(r"[_\-.\s]+", fold(path.name)) if w]
    return [p for p in search(words, place=parse(said)["place"] if said else "") if fold(p.name) == fold(path.name)]


def _python(folder: Path) -> str:
    from .agents.code.commands import venv_python
    for place in (folder, *list(folder.parents)[:2]):
        if found := venv_python(place):
            return str(found)
    named = shutil.which("python")
    return named if named and "WindowsApps" not in named else shutil.which("py") or sys.executable


def argv(path: Path, extra: list[str]) -> list[str]:
    """How this file is started; ValueError in words for the user when it cannot be."""
    kind = path.suffix.casefold()
    if kind in {".py", ".pyw"}:
        return [_python(path.parent), str(path), *extra]
    if kind == ".ps1":                                     # own scripts run; an unsigned one from the internet stays refused by Windows
        return ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "RemoteSigned", "-File", str(path), *extra]
    if kind in {".bat", ".cmd"}:
        return ["cmd", "/c", str(path), *extra]
    if kind == ".exe":
        return [str(path), *extra]
    program = shutil.which("node" if kind in {".js", ".mjs"} else "bash")
    if not program:
        raise ValueError(f"Máy này chưa có {'Node.js' if kind in {'.js', '.mjs'} else 'bash'} để chạy {path.name}.")
    return [program, str(path), *extra]


def _split(command: str) -> tuple[Path, list[str]]:
    """('"D:\\x y.py" --full') → (path, ["--full"])."""
    found = re.match(r'"([^"]+)"\s*(.*)', command)
    file, rest = (found[1], found[2]) if found else (command, "")
    return Path(file), [a or b for a, b in re.findall(r'"([^"]*)"|(\S+)', rest)]


# --------------------------------------------------------------------------- one run
def _state_file() -> Path:
    return data_dir() / "script_state.json"


def _state() -> dict:
    try:
        data = json.loads(_state_file().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _keep(job: str, **values) -> None:
    with _lock:
        state = _state()
        state.pop(job, None)
        state[job] = values
        _state_file().write_text(json.dumps(dict(list(state.items())[-40:]), ensure_ascii=False, indent=1), encoding="utf-8")


def _seconds(n: float) -> str:
    return f"{n:.0f} giây" if n < 90 else f"{n / 60:.0f} phút"


def _launch(path: Path, extra: list[str]) -> process.Done:
    return process.run(argv(path, extra), path.parent, minutes() * 60, env=procs.own_env(), stoppable=False)


def run(command: str, job: str = "", late: str = "", often: bool = False) -> str | None:
    """Run it to its end and say what happened. None: nothing new to tell (``often``: it went well, like the time before)."""
    from .quick import Reply
    path, extra = _split(command)
    before = _state().get(job, {}) if job else {}
    again = [[("▶ Chạy lại", f"/script lai {job}")]] if job else []
    if not path.is_file():
        _keep(job, ok=False, error="gone")
        return None if often and before.get("error") == "gone" else Reply(f"❌ **{path.name}** không chạy được: file không còn ở `{path.parent}`.", buttons=[[("✖ Bỏ lịch này", f"/script bo {job}")]] if job else [])
    try:
        done = _launch(path, extra)
    except (OSError, ValueError) as exc:
        return Reply(f"❌ **{path.name}** không chạy được: {exc}", buttons=again)
    if done.code == 0:
        if job:
            _keep(job, ok=True, error="")
        if often and before.get("ok"):
            return None
        shown = done.out.strip()
        shown = "…" + shown[-OUTPUT:] if len(shown) > OUTPUT else shown
        return Reply(f"✅ **{path.name}** chạy xong ({_seconds(done.seconds)}).{late}" + (f"\n```\n{shown}\n```" if shown else "\n(Script không in ra gì.)"))
    if done.code is None:
        what, error, fix = f"chạy quá {minutes()} phút nên tôi đã dừng", done.out.strip()[-600:], "Việc cần lâu hơn thì tăng `HUB_SCRIPT_MINUTES` trong .env; nếu nó đang chờ nhập từ bàn phím thì bỏ phần hỏi đó đi."
    else:
        what, error = f"bị lỗi (mã {done.code})", why.last_error(done.out)
        fix = before["why"] if before.get("error") == error and before.get("why") else why.explain(error)          # the same error every day costs one request, not thirty
    if job:
        _keep(job, ok=False, error=error, why=fix)
    if often and before.get("error") == error:
        return None
    return Reply(f"❌ **{path.name}** {what}.{late}" + (f"\n```\n{error}\n```" if error else "") + (f"\n**Cách sửa:** {fix}" if fix else ""), buttons=again)


def _broken_off() -> list[tuple[str, str]]:
    """(id, name) of the runs whose hub was closed in the middle: nobody would hear of them otherwise."""
    out = []
    for job, row in _state().items():
        if (by := row.get("by")) and not procs.is_running(*by):
            _keep(job, ok=False, error="cut")
            out.append((job, row.get("name", "")))
    return out


def _often(rule: dict) -> bool:
    """More than every few hours: only changes are told."""
    now = datetime.now()
    first = next_run(rule, now)
    second = next_run(rule, first) if first else None
    return bool(second and second - first < timedelta(hours=4))


def _start(job: str, chat: int, command: str, late: str = "", often: bool = False) -> bool:
    """In a thread of its own; False when the run before is not over yet."""
    from .background import Event

    def work() -> None:
        try:
            said = run(command, job, late, often)
        except Exception as exc:
            swallowed()
            said = f"❌ {_split(command)[0].name}: {type(exc).__name__}: {exc}"
        state = _state().get(job, {})
        if state.pop("by", None):                          # not written down by ``run`` itself
            _keep(job, **state)
        if said:
            _told.append(Event("▶ Script", said, chat))
    with _lock:
        if (there := _running.get(job)) and there.is_alive():
            return False
        _running[job] = threading.Thread(target=work, name=f"hub-script-{job}", daemon=True)
    _keep(job, **{**_state().get(job, {}), "name": _name(command), "by": [os.getpid(), procs.details(os.getpid()).get("born", 0)]})
    _running[job].start()
    return True


def due(now: datetime | None = None) -> list:
    """What finished since the last look; starts what is due now (hub.background calls this every few seconds)."""
    from .background import Event
    global _looked
    now = now or datetime.now()
    jobs, missed = store(), []
    if not _looked:                                        # once after every start of the hub
        _looked = True
        chats = {i.id: i.chat_id for i in jobs.list()} if jobs.path.is_file() else {}
        _told.extend(Event("▶ Script", f"⚠️ **{name}** bị ngắt giữa chừng vì hub tắt hoặc khởi động lại. Chạy lại: `/script lai {job}`.", chats[job]) for job, name in _broken_off() if job in chats)
    for item in jobs.due(now, missed=missed) if jobs.path.is_file() else []:
        behind = now - item.due_at
        late = f" Trễ {int(behind.total_seconds() // 60)} phút: đúng giờ {item.due_at:%H:%M} thì hub chưa chạy." if behind > timedelta(minutes=5) else ""
        if not _start(item.id, item.chat_id, item.command, late, _often(item.rule)):
            _told.append(Event("▶ Script", f"⏳ {_name(item.command)}: lần trước chưa chạy xong nên tôi bỏ qua lần {item.due_at:%H:%M}.", item.chat_id))
    for item in missed:
        _told.append(Event("▶ Script", f"⚠️ **{_name(item.command)}** không chạy lúc {item.due_at:%H:%M %d/%m}: máy hoặc hub tắt quá lâu. Cần thì gõ `/script lai {item.id}`.", item.chat_id))
    return [_told.pop(0) for _ in range(len(_told))]


# --------------------------------------------------------------------------- words
def _name(command: str) -> str:
    return _split(command)[0].name


def lines() -> list[tuple[str, str]]:
    """(id, line) of every job, for /script and /lich."""
    state = _state()
    marks = {True: " · lần trước tốt", False: " · ⚠️ lần trước lỗi"}
    return [(i.id, f"- ▶ {i.when}: chạy {_name(i.command)} (lần tới {fmt_at(i.next_at)}){marks.get(state.get(i.id, {}).get('ok'), '')}") for i in store().list()]


def drop(name: str) -> list[str]:
    jobs, words = store(), fold(name).split()
    everything = fold(name) in {"het", "tat ca"}
    mine = [i for i in jobs.list() if everything or i.id in words or fold(_name(i.command)) in words or fold(_name(i.command)).rsplit(".", 1)[0] in words]
    return [f"{_name(i.command)} ({i.when})" for i in mine if jobs.remove(i.id)]


def schedule(rule: dict, name: str, said: str, ctx, now: datetime | None = None) -> str:
    from .background import nobody_listening
    from .quick import Reply
    found = find_file(name, said)
    if not found:
        return f"Tôi không thấy file `{name}` " + ("ở đó" if Path(name).is_absolute() else "trong Desktop, Documents, Downloads") + ", nên chưa đặt lịch. Gửi cho tôi đường dẫn đầy đủ, ví dụ «mỗi ngày 8h chạy D:\\viec\\sao_luu.py»."
    if len(found) > 1:
        return "Có vài file trùng tên, chưa đặt lịch. Bạn nói lại với đường dẫn đầy đủ của một file:\n" + "\n".join(f"- `{p}`" for p in found[:6])
    path = found[0]
    try:
        argv(path, [])
        item = store().add(rule, f'"{path}"', ctx.chat_id or 0, ctx.user_id or 0, now)
    except ValueError as exc:
        return str(exc).replace("/schedule del <id>", "/script bo <số>")
    tells = "Lần đầu và khi có thay đổi (lỗi, hết lỗi) tôi nhắn bạn." if _often(rule) else "Chạy xong tôi nhắn kết quả, lỗi thì kèm cách sửa."
    note = nobody_listening(ctx)
    return Reply(f"▶ {item.when[:1].upper()}{item.when[1:]} tôi sẽ chạy `{path}`.\nLần tới: {fmt_at(item.next_at)}. {tells}\nMáy phải đang bật; tắt máy đúng giờ đó thì bật lên tôi chạy bù (trong {int(LATE.total_seconds() // 3600)} tiếng)."
                 + (f"\n{note}" if note else ""), buttons=[[("▶ Chạy thử ngay", f"/script lai {item.id}"), ("✖ Bỏ lịch này", f"/script bo {item.id}")]])


def natural(text: str, ctx, now: datetime | None = None) -> str | None:
    """A sentence with a file that can run, the word "chạy" and a time; anything else is not for this."""
    from . import pc
    from .intent import no_wish
    from .reminders import find_time
    raw = unicodedata.normalize("NFC", " ".join((text or "").split())).strip(" .!")
    said = fold(raw)
    if not _RUN.search(said) or len(raw) > 300 or ctx.in_group or not pc.enabled():
        return None
    file = _PATH.search(raw)
    around = f"{raw[:file.start()]} {raw[file.end():]}" if file else raw
    if "?" in around or no_wish(around) or _NOT.search(fold(around)):
        return None
    timed = find_time(" ".join(around.split()), now)
    if not timed:
        return None
    if guard.blocks(ctx):
        return guard.Ask(raw)
    if not file:
        return "Bạn muốn chạy file nào? Nói tên file, ví dụ «mỗi ngày 8h chạy sao_luu.py ngoài desktop»." if re.search(r"\bchay (?:cai |file )?script\b", said) else None
    return schedule(timed[0], next(g for g in file.groups() if g), said, ctx, now)


@guard.needs_pin("script")
def script_command(arg: str, ctx) -> str:
    """/script [file [tham số] | bo <số | tên | het> | lai <số>]"""
    from . import pc
    from .quick import Reply
    arg = " ".join((arg or "").split())
    if not pc.enabled():
        return "Điều khiển máy đang tắt (HUB_PC=0 trong .env)."
    if not arg:
        rows = lines()
        if not rows:
            return "Chưa có script nào chạy theo lịch. Ví dụ: «mỗi ngày 8h sáng chạy sao_luu.py ngoài desktop», «mỗi 30 phút chạy D:\\viec\\kiem_tra.ps1»."
        return Reply("**Script chạy theo lịch:**\n" + "\n".join(line for _id, line in rows), buttons=[[("▶ Chạy ngay", f"/script lai {job}"), ("✖ Bỏ", f"/script bo {job}")] for job, _line in rows[:6]])
    if found := re.match(r"(?:bo|bỏ|xoa|xoá|xóa|huy|huỷ|hủy|del)\s+(.+)$", arg, re.IGNORECASE):
        gone = drop(found[1])
        return f"✖ Đã bỏ lịch: {', '.join(gone)}. File vẫn còn nguyên." if gone else f"Không có lịch chạy script nào khớp «{found[1]}»."
    if found := re.fullmatch(r"lai (\w+)", fold(arg)):
        item = next((i for i in store().list() if i.id == found[1]), None)
        if item is None:
            return "Lịch đó không còn nữa."
        job, command = item.id, item.command
    else:
        if natural_reply := natural(arg, ctx):
            return natural_reply
        file = _PATH.match(arg)
        named = next((g for g in file.groups() if g), "") if file else ""
        paths = find_file(named) if named else []
        if len(paths) != 1:
            return "Có vài file trùng tên, gõ đường dẫn đầy đủ:\n" + "\n".join(f"- `{p}`" for p in paths[:6]) if paths else f"Không thấy file `{named or arg}`. Dùng: `/script D:\\viec\\sao_luu.py`."
        job, command = "", f'"{paths[0]}" {arg[file.end():].strip()}'.strip()
    if ctx.interface == "cli":                             # nobody would hand over the result later
        return run(command, job) or "Đã chạy."
    if not _start(job or f"tay-{_name(command)}", ctx.chat_id or 0, command):
        return f"{_name(command)} đang chạy rồi, xong tôi báo."
    return f"▶ Đang chạy {_name(command)}, xong tôi nhắn kết quả."
