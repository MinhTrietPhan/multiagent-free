"""The programs that run on this computer: how they were started, in which folder, on which port, how they ended.

Standard library only (Windows API; /proc on Linux). Nothing here changes a process. Of a process of another user or of the
system only the name is known.
"""
from __future__ import annotations

import os
import re
import socket
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from .faults import swallowed

# programs that run somebody's script or serve something; the others (browsers, editors…) are not what "server" means
SERVERS = {"python", "pythonw", "python3", "py", "node", "deno", "bun", "java", "javaw", "ruby", "php", "php-cgi", "perl", "dotnet", "go", "uvicorn", "gunicorn", "flask", "streamlit", "nginx", "httpd",
           "caddy", "redis-server", "mongod", "postgres", "mysqld", "ollama", "cloudflared", "ngrok", "powershell", "pwsh"}
_OWN = re.compile(r"\bhub(?:\.interfaces|\.evals|\.exe|-eval)|[\\/]hub(?:\.exe)?\"?\s|-m\"? \"?hub\b", re.IGNORECASE)      # the bot, the window and the measurements of the hub itself


@dataclass(frozen=True)
class Proc:
    pid: int
    parent: int = 0
    program: str = ""            # "python"
    path: str = ""               # the program file
    args: str = ""               # the whole command line, as it was typed
    folder: str = ""             # where it was started
    born: float = 0              # seconds since 1970: a number is used again for another process later
    ports: tuple[int, ...] = ()

    @property
    def script(self) -> str:
        """"server.py" of "python -u src\\server.py --port 80"; "" when it runs no file."""
        found = re.search(r"([^\s\"\\/]+\.(?:py|pyw|js|mjs|cjs|ts|jar|rb|php|ps1|bat|cmd|dll))\b", self.args.split(" ", 1)[-1], re.IGNORECASE)
        module = re.search(r"\s-m\"?\s+\"?([\w.]+)(?:\"?\s+([\w.:]+))?", self.args)
        return found[1] if found else f"{module[1]} {module[2] or ''}".strip() if module else ""

    @property
    def name(self) -> str:
        return self.script or self.program


# --------------------------------------------------------------------------- Windows
def _kernel():
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.restype = k.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    k.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    k.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k.GetProcessTimes.argtypes = [wintypes.HANDLE, *[ctypes.POINTER(wintypes.FILETIME)] * 4]
    k.ReadProcessMemory.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p]
    k.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    return ctypes, wintypes, k


def _windows_table() -> list[tuple[int, int, str]]:
    ctypes, wintypes, k = _kernel()

    class Entry(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("usage", wintypes.DWORD), ("pid", wintypes.DWORD), ("heap", ctypes.c_size_t), ("module", wintypes.DWORD),
                    ("threads", wintypes.DWORD), ("parent", wintypes.DWORD), ("priority", wintypes.LONG), ("flags", wintypes.DWORD), ("exe", ctypes.c_wchar * 260)]
    for name in ("Process32FirstW", "Process32NextW"):
        getattr(k, name).argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
    snapshot = k.CreateToolhelp32Snapshot(2, 0)
    entry, out = Entry(size=ctypes.sizeof(Entry)), []
    try:
        more = k.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            out.append((entry.pid, entry.parent, entry.exe))
            more = k.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        k.CloseHandle(snapshot)
    return out


def _windows_born(api, handle) -> float:
    ctypes, wintypes, k = api
    times = [wintypes.FILETIME() for _ in range(4)]
    if not k.GetProcessTimes(handle, *[ctypes.byref(t) for t in times]):
        return 0
    return ((times[0].dwHighDateTime << 32) + times[0].dwLowDateTime) / 1e7 - 11644473600


def _windows_details(pid: int) -> dict:
    """path, args, folder, born; what cannot be read stays empty."""
    api = ctypes, wintypes, k = _kernel()
    out: dict = {}
    handle = k.OpenProcess(0x0400 | 0x0010, False, pid) or k.OpenProcess(0x1000, False, pid)       # everything, or at least when and what
    if not handle:
        return out
    try:
        size, buffer = wintypes.DWORD(600), ctypes.create_unicode_buffer(600)
        if k.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            out["path"] = buffer.value
        out["born"] = _windows_born(api, handle)
        if ctypes.sizeof(ctypes.c_void_p) != 8:
            return out

        def read(address: int, count: int) -> bytes:
            data = ctypes.create_string_buffer(count)
            return data.raw if address and k.ReadProcessMemory(handle, ctypes.c_void_p(address), data, count, None) else b""

        def pointer(address: int) -> int:
            return int.from_bytes(read(address, 8), "little")

        def text(address: int) -> str:                                    # a UNICODE_STRING: length, room, address
            head = read(address, 16)
            length = int.from_bytes(head[:2], "little")
            return read(int.from_bytes(head[8:16], "little"), length).decode("utf-16-le", "replace") if head and length else ""
        basic = (ctypes.c_void_p * 6)()
        ntdll = ctypes.WinDLL("ntdll")
        ntdll.NtQueryInformationProcess.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.ULONG, ctypes.c_void_p]
        if ntdll.NtQueryInformationProcess(handle, 0, basic, ctypes.sizeof(basic), None) == 0 and basic[1]:
            parameters = pointer(basic[1] + 0x20)
            if parameters:
                out["folder"], out["args"] = text(parameters + 0x38).rstrip("\\"), text(parameters + 0x70)
        return out
    finally:
        k.CloseHandle(handle)


# --------------------------------------------------------------------------- Linux, macOS
def _posix_table() -> list[tuple[int, int, str]]:
    text = subprocess.run(["ps", "-A", "-o", "pid=,ppid=,comm="], capture_output=True, text=True, timeout=15, stdin=subprocess.DEVNULL).stdout
    return [(int(p), int(pp), Path(name).name) for p, pp, name in re.findall(r"(?m)^\s*(\d+)\s+(\d+)\s+(.+?)\s*$", text)]


def _posix_details(pid: int) -> dict:
    here = Path(f"/proc/{pid}")
    try:
        words: list[str] = []
        for wait in (0, 0.01, 0.04, 0.15):                   # started this very moment: its words are not there yet
            time.sleep(wait)
            words = [w for w in (here / "cmdline").read_bytes().decode("utf-8", "replace").split("\0") if w]
            if words or not os.access(here / "exe", os.R_OK):  # a part of the system has neither
                break
        return {"path": os.path.realpath(here / "exe"), "args": " ".join(words), "folder": os.path.realpath(here / "cwd"), "born": here.stat().st_ctime}
    except OSError:
        return {}


# --------------------------------------------------------------------------- what the others ask
def ports_by_pid(run=subprocess.run) -> dict[int, set[int]]:
    """pid → the ports it listens on."""
    argv = ["netstat", "-ano", "-p", "tcp"] if os.name == "nt" else ["ss", "-ltnpH"]
    flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    try:
        text = run(argv, capture_output=True, timeout=15, stdin=subprocess.DEVNULL, **flags).stdout.decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError):
        return {}
    pairs = re.findall(r"(?m)^\s*TCP\s+\S+:(\d+)\s+(?:0\.0\.0\.0|\[::\]):0\s+\S+\s+(\d+)", text) if os.name == "nt" else re.findall(r"(?m)^\S+\s+\d+\s+\d+\s+\S+:(\d+)\s.*?pid=(\d+)", text)
    out: dict[int, set[int]] = {}
    for port, pid in pairs:
        out.setdefault(int(pid), set()).add(int(port))
    return out


def details(pid: int) -> dict:
    try:
        return _windows_details(pid) if os.name == "nt" else _posix_details(pid)
    except (OSError, ValueError):
        swallowed()
        return {}


def listing(programs: set[str] | None = None) -> list[Proc]:
    """The processes of these programs (all of ``SERVERS`` when not named) that were started by hand, without the hub's own."""
    wanted = programs or SERVERS
    table = _windows_table() if os.name == "nt" else _posix_table()
    mine, parents = {os.getpid()}, {pid: parent for pid, parent, _n in table}
    up = os.getpid()
    while (up := parents.get(up, 0)) and up not in mine:
        mine.add(up)
    ports, out = ports_by_pid(), []
    for pid, parent, exe in table:
        program = re.sub(r"\.exe$", "", exe, flags=re.IGNORECASE).casefold()
        if pid in mine or not (program in wanted or program.rstrip("0123456789.") in wanted):
            continue
        found = Proc(pid, parent, program, ports=tuple(sorted(ports.get(pid, ()))), **details(pid))
        if found.args and not _OWN.search(found.args):
            out.append(found)
    # the python of a venv starts the real one with the same words: only the real one counts
    return [p for p in out if not any(c.parent == p.pid and c.args.split(" ", 1)[-1] == p.args.split(" ", 1)[-1] for c in out)]


def is_running(pid: int, born: float) -> bool:
    """This very process, not another one that got its number."""
    if os.name != "nt":
        found = details(pid)
        return bool(found) and abs(found["born"] - born) < 5
    ctypes, wintypes, k = _kernel()
    handle = k.OpenProcess(0x1000 | 0x00100000, False, pid)
    if not handle:
        return ctypes.get_last_error() == 5 and any(row[0] == pid for row in _windows_table())      # 5: it is there, but not ours to open
    try:
        return k.WaitForSingleObject(handle, 0) != 0 and abs(_windows_born((ctypes, wintypes, k), handle) - born) < 2
    finally:
        k.CloseHandle(handle)


_held: dict[int, tuple[float, int]] = {}                   # pid → (born, handle): Windows keeps the exit code while somebody holds it


def hold(pid: int, born: float) -> None:
    if os.name != "nt" or _held.get(pid, (0, 0))[0] == born:
        return
    _ctypes, _wintypes, k = _kernel()
    if handle := k.OpenProcess(0x1000 | 0x00100000, False, pid):
        _held[pid] = (born, handle)


def exit_code(pid: int, born: float) -> int | None:
    """How a process that was held ended; None: not known (it ended while nobody was looking)."""
    since, handle = _held.get(pid, (0, 0))
    if not handle or since != born:
        return None
    ctypes, wintypes, k = _kernel()
    code = wintypes.DWORD()
    known = k.GetExitCodeProcess(handle, ctypes.byref(code))
    k.CloseHandle(handle)
    del _held[pid]
    return code.value if known and code.value != 259 else None


_START = """import json, subprocess, sys
job = json.loads(sys.stdin.buffer.read())
with open(job["log"], "wb") as out:
    child = subprocess.Popen(job["args"], executable=job["path"] or None, cwd=job["folder"] or None, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, **job["flags"])
try:
    code = child.wait(timeout=3)
except subprocess.TimeoutExpired:
    code = None
print(json.dumps([child.pid, code]))
"""


def start_apart(args: str, path: str, folder: str, log: Path) -> tuple[int, int | None]:
    """Start a program that goes on when the hub is restarted, what it prints kept in ``log`` → (pid, exit code if it ended within
    3 seconds). A helper starts it and leaves: `hub telegram restart` ends everything that hangs below the bot."""
    import json
    import sys
    flags = {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
    job = {"args": args if os.name == "nt" else args.split(), "path": path, "folder": folder, "log": str(log), "flags": flags}
    done = subprocess.run([sys.executable, "-I", "-c", _START], input=json.dumps(job).encode(), capture_output=True, timeout=30, env=own_env(),
                          **({"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}))
    if done.returncode:
        raise OSError(done.stderr.decode("utf-8", "replace").strip().splitlines()[-1])
    pid, code = json.loads(done.stdout)
    return pid, code


def answers(port: int, timeout: float = 3) -> bool:
    """Somebody takes a connection on this port of this computer."""
    for host in ("127.0.0.1", "::1"):
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return True
        except OSError:
            continue
    return False


def booted() -> float:
    if os.name != "nt":
        return 0
    import ctypes
    ctypes.windll.kernel32.GetTickCount64.restype = ctypes.c_ulonglong
    return time.time() - ctypes.windll.kernel32.GetTickCount64() / 1000


def own_env() -> dict[str, str]:
    """The environment the user's own programs would have without the hub: the keys of its .env are not theirs to see."""
    from dotenv import dotenv_values, find_dotenv
    ours = {name for name, value in dotenv_values(find_dotenv(usecwd=True)).items() if value and os.environ.get(name) == value}
    env = {k: v for k, v in os.environ.items() if k not in ours and not k.startswith("HUB_")}
    return {**env, "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
