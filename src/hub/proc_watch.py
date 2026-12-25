"""«theo dõi server python đang chạy nền, nếu nó lỗi thì báo tôi và nói cách sửa»: a program without a window is watched.

Every 20 seconds: is that very process still there, and does the port it had still answer? When it ends, the user is told how
(exit code), the last error of its log and what to do (hub.why). A program that only prints to its own console leaves nothing
to read: then «Chạy lại» starts it with the same command and keeps what it prints, so that the next error is known.
0 requests; 1 when the error is one that no rule knows.
"""
from __future__ import annotations

import json
import re
import subprocess
import time
from datetime import datetime
from pathlib import Path

from . import guard, procs, until, why
from .faults import swallowed
from .memory.store import data_dir
from .schedules import fold

EVERY = 20
KEEP_ENDED = 10
_LOGS = {".log", ".out", ".err"}
_NAMES = {"python": {"python", "pythonw", "python3", "py"}, "node": {"node", "deno", "bun"}, "nodejs": {"node"}, "java": {"java", "javaw"}, "php": {"php", "php-cgi"}, "ruby": {"ruby"}, "dotnet": {"dotnet"}}
_ABOUT = re.compile(r"\b(?:server|may chu|tien trinh|process|script|bot|chuong trinh|backend|api|service|dich vu|container|docker)\b|\b(?:port|cong) \d{2,5}\b|\b[\w-]+\.(?:py|js|mjs|ts|jar|rb|php|exe)\b")
_ENDS = re.compile(r"\b(?:loi|crash|sap|chet|treo|down|ngung chay|dung chay|bi tat|tat|die|dung lai)\b")
_FOLLOW = re.compile(r"\b(?:theo doi|canh|canh chung|giam sat|trong chung|de y)\b")
_TELL = re.compile(r"\b(?:bao (?:cho |ngay )?(?:toi|minh|em)|thong bao|nhan (?:tin )?(?:cho )?(?:toi|minh)|bao tin)\b")
_NOT = re.compile(r"\b(?:viet|tao|code|them|ham|lam(?! on)|cach|the nao|tai sao|vi sao|la gi)\b(?! (?:moi|sua))")


# --------------------------------------------------------------------------- which one
def find(said: str, table: list[procs.Proc]) -> list[procs.Proc]:
    """The processes the sentence can mean, best first."""
    if file := re.search(r"([\w-]+\.(?:py|js|mjs|ts|jar|rb|php|exe))\b", said):
        return [p for p in table if fold(p.script).endswith(file[1]) or fold(Path(p.path).name) == file[1]]
    if port := re.search(r"\b(?:port|cong) (\d{2,5})\b", said):
        return [p for p in table if int(port[1]) in p.ports]
    kinds = [names for word, names in _NAMES.items() if re.search(rf"\b{word}\b", said)]
    if kinds:
        table = [p for p in table if p.program in kinds[0]]
    else:
        words = [w for w in re.findall(r"[a-z][\w-]{2,}", said) if any(w == p.program or w == fold(Path(p.folder).name) or w == fold(p.script).split(".")[0] for p in table)]
        if words:
            return [p for p in table if any(w in {p.program, fold(Path(p.folder).name), fold(p.script).split(".")[0]} for w in words)]
    serving = [p for p in table if p.ports]
    return serving if serving and re.search(r"\b(?:server|may chu|backend|api)\b", said) else table


def _title(p: procs.Proc) -> str:
    where = Path(p.folder).name if p.folder else ""
    return p.name + (f" · cổng {p.ports[0]}" if p.ports else "") + (f" · {where}" if where else "")


def watch(p: procs.Proc, ctx, log: str = "") -> str:
    from .background import nobody_listening
    from .quick import Reply
    until.drop(lambda r: r["kind"] == "process" and r["pid"] == p.pid and r["born"] == p.born)
    row = until.add("process", ctx, p.name, first=EVERY, pid=p.pid, born=p.born, path=p.path, args=p.args, folder=p.folder, ports=list(p.ports), log=log)
    procs.hold(p.pid, p.born)
    asks = f" hoặc cổng {', '.join(map(str, p.ports))} không trả lời" if p.ports else ""
    note = nobody_listening(ctx)
    return Reply(f"👀 Tôi canh **{_title(p)}** (pid {p.pid}). Nó tắt, bị lỗi{asks} thì tôi nhắn bạn ngay, kèm nguyên nhân và cách sửa nếu đọc được log." + (f"\n{note}" if note else ""),
                 buttons=[[("✖ Thôi canh", f"/canh bo {row['id']}")]])


def start(said: str, ctx) -> str:
    """The answer to a wish to watch a program."""
    from .quick import Reply
    table = procs.listing()
    found = find(said, table)
    if len(found) == 1:
        return watch(found[0], ctx)
    if found:
        return Reply("Có vài chương trình đang chạy, bạn muốn canh cái nào?", buttons=[[(_title(p)[:40], f"/canh pid:{p.pid}")] for p in found[:6]])
    running = ", ".join(dict.fromkeys(_title(p) for p in table[:5]))
    return ("Tôi không thấy chương trình đó đang chạy trên máy này, nên chưa canh gì.\n"
            + (f"Đang chạy: {running}.\n" if running else "") + "Bật nó lên rồi nói lại, kèm tên file hoặc số cổng cho chắc, ví dụ «canh server.py, lỗi thì báo tôi».")


def natural(raw: str, said: str, ctx) -> str | None:
    from . import pc
    if not (_ABOUT.search(said) and _ENDS.search(said) and (_FOLLOW.search(said) or _TELL.search(said))) or _NOT.search(said) or not (_TELL.search(said) or _FOLLOW.match(said)):
        return None
    if ctx.in_group or not pc.enabled():
        return None
    if re.search(r"\b(?:docker|container|vps|tren cloud|may khac)\b|https?://", said):
        return ("⛔ Tôi chỉ canh được chương trình chạy thẳng trên máy này (python, node, java…), chưa canh được container Docker, máy chủ khác hay trang web.\n"
                "Khi nó lỗi, dán log vào đây, tôi chỉ nguyên nhân và cách sửa.")
    return start(said, ctx)


def by_pid(pid: int, ctx) -> str:
    found = next((p for p in procs.listing() if p.pid == pid), None)
    return watch(found, ctx) if found else "Chương trình đó đã tắt rồi."


# --------------------------------------------------------------------------- looking at it
def _read_end(path: Path, most: int = 12000) -> str:
    try:
        with path.open("rb") as handle:
            handle.seek(max(0, path.stat().st_size - most))
            return handle.read().decode("utf-8", "replace")
    except OSError:
        return ""


def log_of(row: dict) -> tuple[str, str]:
    """(name, end) of the log this program wrote to since it started; ("", "") when there is none."""
    if row.get("log"):
        return Path(row["log"]).name, _read_end(Path(row["log"]))
    folder = Path(row.get("folder") or "")
    if not row.get("folder") or folder == Path(folder.anchor) or folder == Path.home() or "system32" in str(folder).casefold():
        return "", ""
    found = []
    for place in (folder, folder / "logs", folder / "log"):
        try:
            found += [(p.stat().st_mtime, p) for p in place.iterdir() if p.suffix.casefold() in _LOGS and p.is_file() and p.stat().st_mtime >= row["born"]]
        except OSError:
            continue
    if not found:
        return "", ""
    newest = max(found)[1]
    return newest.name, _read_end(newest)


def _how(code: int | None) -> str:
    if code is None:
        return "không rõ mã thoát"
    known = {0: "kết thúc bình thường, mã 0", 1: "mã 1: thường do lỗi trong chương trình, hoặc bị tắt ngang", 0xC000013A: "bị đóng: Ctrl+C hoặc đóng cửa sổ",
             0xC0000005: "sập: truy cập sai vùng nhớ", 0xC0000409: "sập: lỗi bộ nhớ của chương trình", 0xC00000FD: "sập: tràn ngăn xếp, thường do gọi đệ quy mãi", 0x40010004: "máy tắt hoặc đăng xuất"}
    return known.get(code, f"mã {code}")


def _ended_file() -> Path:
    return data_dir() / "ended.json"


def _ended() -> list[dict]:
    try:
        rows = json.loads(_ended_file().read_text(encoding="utf-8"))
        return rows if isinstance(rows, list) else []
    except (OSError, ValueError):
        return []


def _remember(row: dict) -> None:
    rows = [r for r in _ended() if r.get("id") != row["id"]][-KEEP_ENDED + 1:]
    _ended_file().write_text(json.dumps([*rows, row], ensure_ascii=False, indent=1), encoding="utf-8")


def ended(row: dict, now: datetime, code: int | None) -> str:
    from .quick import Reply
    row["over"] = True
    _remember(row)
    again = [[("▶ Chạy lại", f"/canh chay {row['id']}")]]
    if procs.booted() > datetime.fromisoformat(row["since"]).timestamp():
        return Reply(f"⚠️ **{row['about']}** không còn chạy: máy đã khởi động lại từ lúc tôi canh.", buttons=again)
    name, text = log_of(row)
    if code == 0:
        return Reply(f"⏹ **{row['about']}** đã dừng ({_how(code)}).", buttons=again)
    error = why.last_error(text) if text else ""
    told = f"❌ **{row['about']}** đã tắt lúc {now:%H:%M} ({_how(code)})."
    if not error:
        return Reply(told + "\nTôi không đọc được lỗi: chương trình chỉ in ra cửa sổ của nó, không ghi file log.\n"
                     "**Cách làm:** bấm «Chạy lại», tôi chạy đúng lệnh cũ ở nền và giữ lại những gì nó in ra; lỗi lần nữa thì tôi chỉ được nguyên nhân.", buttons=again)
    fix = why.explain(error)
    return Reply(f"{told}\n```\n{error}\n```\n" + (f"**Cách sửa:** {fix}" if fix else f"Lỗi nằm trong {name}; dán thêm log vào đây nếu cần tôi xem kỹ hơn."), buttons=again)


def look(row: dict, now: datetime):
    row["look"] = now.timestamp() + EVERY
    procs.hold(row["pid"], row["born"])
    if not procs.is_running(row["pid"], row["born"]):
        return ended(row, now, procs.exit_code(row["pid"], row["born"]))
    silent = [p for p in row["ports"] if not procs.answers(p)]
    row["silent"] = row.get("silent", 0) + 1 if silent else 0
    if row["silent"] >= 3 and not row.get("told"):                             # a minute: not just a busy moment
        row["told"] = True
        _name, text = log_of(row)
        error = why.last_error(text) if why.speaks_of_error(text) else ""
        return (f"⚠️ **{row['about']}** vẫn chạy nhưng cổng {silent[0]} không trả lời đã 1 phút: có thể bị treo hoặc quá tải." + (f"\n```\n{error}\n```" if error else "")
                + "\n**Cách sửa:** tắt nó rồi chạy lại; nếu lặp lại, xem việc nó làm ngay trước lúc treo.")
    if not silent and row.get("told"):
        row["told"] = False
        return f"✅ **{row['about']}** đã trả lời lại ở cổng {row['ports'][0]}."
    return None


# --------------------------------------------------------------------------- starting it again
def run_again(ended_id: str, ctx) -> str:
    """The same command in the same folder, in the background, with what it prints kept in a file."""
    from . import pc
    row = next((r for r in _ended() if r["id"] == ended_id), None)
    if row is None or not row.get("args"):
        return "Tôi không còn giữ lệnh của chương trình đó, bạn chạy lại bằng tay giúp."
    if not pc.enabled():
        return "Điều khiển máy đang tắt (HUB_PC=0 trong .env)."
    if guard.blocks(ctx):                                  # starts a program
        return guard.Ask(f"/canh chay {ended_id}")
    if any(p.args == row["args"] and p.folder == row["folder"] for p in procs.listing({re.sub(r"\.exe$", "", Path(row["path"]).name.casefold())})):
        return f"{row['about']} đang chạy rồi."
    folder = data_dir() / "logs"
    folder.mkdir(parents=True, exist_ok=True)
    log = folder / f"chay-{re.sub(r'[^A-Za-z0-9]+', '-', row['about'])[:40]}.log"
    try:
        pid, code = procs.start_apart(row["args"], row["path"], row["folder"], log)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        swallowed()
        return f"Không chạy lại được: {exc}"
    if code is not None:
        return ended({**row, "log": str(log), "since": datetime.now().isoformat(timespec="seconds"), "born": time.time()}, datetime.now(), code)
    found = procs.details(pid)
    ports = tuple(sorted(procs.ports_by_pid().get(pid, ())))
    fresh = procs.Proc(pid, 0, re.sub(r"\.exe$", "", Path(row["path"]).name.casefold()), row["path"], row["args"], row["folder"], found.get("born", time.time()), ports)
    reply = watch(fresh, ctx, log=str(log))
    return reply.with_text(f"▶ Đã chạy lại {row['about']} ở nền.\n{reply}")
