"""Run the Telegram bot in the background, and optionally start it when you log in.

    hub telegram start | stop | restart | status | log
    hub telegram autostart on | off

* ``start`` launches a small supervisor with no window (``pythonw`` on Windows). It runs the bot as a child process
  and starts it again after a crash (waits 5 s, 10 s, … up to 5 min). Output goes to ``<data dir>/logs/telegram.log``
  (the logs of the previous runs are kept as ``telegram.log.1`` (newest) … ``.5``).
* Only one bot runs at a time: two bots polling the same token make Telegram answer 409 Conflict. The bot holds
  ``<data dir>/telegram.lock`` (``hub-telegram`` in a terminal too) and the supervisor ``telegram-service.lock``;
  the OS frees both when the process dies, so a crash never leaves a stale lock behind.
* ``autostart on`` registers the supervisor to start at login, for the current user only (no admin rights):
  Windows: ``HKCU\\...\\CurrentVersion\\Run`` (listed in Task Manager > Startup apps);
  Linux: a systemd user unit (``~/.config/systemd/user``), or ``~/.config/autostart`` without systemd;
  macOS: a LaunchAgent (``~/Library/LaunchAgents``).
The bot itself is unchanged: same .env, same data dir as the CLI and VS Code.
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

NAME = "AgentHubTelegram"
UNIT = "agent-hub-telegram"
PLIST = "com.agenthub.telegram"
BOT_LOCK = "telegram.lock"
SERVICE_LOCK = "telegram-service.lock"
STATE = "telegram-service.json"
READY = "telegram-ready.json"          # written by the bot once Telegram accepted the token
ALREADY_RUNNING = 3                    # exit code of a bot that found another one holding the lock
BAD_TOKEN = 4                          # Telegram rejected the token: starting again cannot help
MAX_LOG = 5 * 2**20
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


# ------------------------------------------------------------------ paths
def hub_dir() -> Path:
    """Folder with the .env the bot uses: the current folder if it has one, else the checkout."""
    here = Path.cwd()
    if (here / ".env").is_file():
        return here
    return Path(__file__).resolve().parents[4]


def _load_env(root: Path | None = None) -> None:
    from dotenv import load_dotenv
    load_dotenv((root or hub_dir()) / ".env")         # does not override what is already set


def data_dir() -> Path:
    from ...memory.store import data_dir as hub_data_dir
    return hub_data_dir()


def log_path() -> Path:
    path = data_dir() / "logs" / "telegram.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


# ------------------------------------------------------------------ single instance
class Lock:
    """An exclusive lock on a file, released by the OS when the process exits (no stale lock after a crash)."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._file = None

    def acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(self.path, "a+b")
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            return False
        self._file = handle
        try:          # the locked file cannot be read by others on Windows: the pid goes next to it
            self.path.with_suffix(".pid").write_text(str(os.getpid()), encoding="utf-8")
        except OSError:
            pass
        return True

    def release(self) -> None:
        if self._file is None:
            return
        try:
            if os.name == "nt":
                import msvcrt
                self._file.seek(0)
                msvcrt.locking(self._file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self._file.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        self._file.close()
        self._file = None

    def held_by_other(self) -> bool:
        if self._file is not None:
            return False
        if not self.acquire():
            return True
        self.release()
        return False

    def owner(self) -> int | None:
        try:
            return int(self.path.with_suffix(".pid").read_text(encoding="utf-8").strip() or 0) or None
        except (OSError, ValueError):
            return None


class HideToken:
    """Logging filter: the bot token never reaches a log line (httpx puts it in every request URL, and
    python-telegram-bot in its InvalidToken message)."""

    def __init__(self, token: str):
        self.token = token

    def filter(self, record) -> bool:
        if not self.token:
            return True
        message = record.getMessage()
        if self.token in message:
            record.msg, record.args = message.replace(self.token, "<token>"), ()
        if record.exc_info and not record.exc_text:
            import logging
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        if record.exc_text and self.token in record.exc_text:
            record.exc_text = record.exc_text.replace(self.token, "<token>")
        return True


def quiet_logs(token: str) -> None:
    """Hide the token in every handler, and drop httpx's one-line-per-request INFO log (a long poll every ~10 s)."""
    import logging
    hide = HideToken(token)
    for handler in logging.getLogger().handlers:
        handler.addFilter(hide)
    logging.getLogger("httpx").setLevel(logging.WARNING)


def bot_lock() -> Lock:
    return Lock(data_dir() / BOT_LOCK)


def hold_bot_lock() -> Lock:
    """Called by the bot at startup; exits when another bot already runs on this data dir."""
    lock = bot_lock()
    if not lock.acquire():
        pid = _state().get("pid") or lock.owner()
        print(f"Bot Telegram đã chạy rồi{f' (pid {pid})' if pid else ''}. Hai bot cùng token sẽ tranh tin nhắn "
              "(Telegram báo 409 Conflict).\nDừng bản đang chạy: hub telegram stop", file=sys.stderr)
        raise SystemExit(ALREADY_RUNNING)
    return lock


# ------------------------------------------------------------------ state
def _state() -> dict:
    try:
        return json.loads((data_dir() / STATE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write_state(**values) -> None:
    path = data_dir() / STATE
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(values, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def mark_ready(username: str = "") -> None:
    """Called by the bot after Telegram accepted the token (post_init): `start` waits for this."""
    path = data_dir() / READY
    path.write_text(json.dumps({"pid": os.getpid(), "username": username,
                                "at": time.strftime("%Y-%m-%d %H:%M")}), encoding="utf-8")


def _ready() -> dict:
    try:
        return json.loads((data_dir() / READY).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _clear_ready() -> None:
    try:
        (data_dir() / READY).unlink()
    except OSError:
        pass


@dataclass
class Status:
    running: bool                 # a bot is polling (in the background or in a terminal)
    background: bool              # the supervisor of `hub telegram start` is up
    pid: int | None
    since: str
    restarts: int
    autostart: bool
    autostart_where: str
    log: str
    supported: bool
    username: str = ""

    def text(self) -> str:
        name = f" @{self.username}" if self.username else ""
        if self.background:
            line = f"🟢 Bot Telegram{name} đang chạy nền (pid {self.pid}, từ {self.since}"
            line += f", đã tự khởi động lại {self.restarts} lần)" if self.restarts else ")"
        elif self.running:
            line = f"🟢 Bot Telegram{name} đang chạy (mở tay trong một terminal: hub-telegram)"
        else:
            line = "⚪ Bot Telegram không chạy. Bật: hub telegram start"
        auto = (f"Tự bật khi đăng nhập: BẬT ({self.autostart_where})" if self.autostart
                else "Tự bật khi đăng nhập: TẮT (bật: hub telegram autostart on)")
        if not self.supported:
            auto = "Tự bật khi đăng nhập: chưa hỗ trợ trên hệ điều hành này"
        return f"{line}\n{auto}\nLog: {self.log}"


def status() -> Status:
    _load_env()
    state = _state()
    background = Lock(data_dir() / SERVICE_LOCK).held_by_other()
    lock = bot_lock()
    running = background or lock.held_by_other()
    ready = _ready()
    username = ready.get("username", "") if running and ready.get("pid") == lock.owner() else ""
    where = autostart_location()
    return Status(running=running, background=background, pid=state.get("pid") if background else None,
                  since=state.get("since", "") if background else "", restarts=int(state.get("restarts", 0) or 0),
                  autostart=autostart_enabled(), autostart_where=where, log=str(log_path()),
                  supported=bool(where), username=username)


# ------------------------------------------------------------------ supervisor
KEEP_LOGS = 5


def _rotate(path: Path) -> None:
    try:
        if path.exists() and path.stat().st_size > 0:
            for n in range(KEEP_LOGS - 1, 0, -1):
                if (old := path.with_suffix(f".log.{n}")).exists():
                    old.replace(path.with_suffix(f".log.{n + 1}"))
            path.replace(path.with_suffix(".log.1"))
    except OSError:
        pass


def _bot_command() -> list[str]:
    return [sys.executable, "-m", "hub.interfaces.telegram.bot"]


def supervise(*, popen=subprocess.Popen, sleep=time.sleep, max_restarts: int | None = None) -> int:
    """Run the bot and start it again after a crash. Returns the exit code to leave with."""
    root = hub_dir()
    os.chdir(root)
    _load_env(root)
    lock = Lock(data_dir() / SERVICE_LOCK)
    if not lock.acquire():
        print("Bot Telegram đã chạy nền rồi.", file=sys.stderr)
        return ALREADY_RUNNING
    child: list = [None]

    def stop(signum, frame):              # `hub telegram stop` on Linux/macOS: take the bot down with us
        if child[0] is not None and child[0].poll() is None:
            child[0].terminate()
        raise SystemExit(0)

    if os.name != "nt":
        signal.signal(signal.SIGTERM, stop)
    restarts, delay = 0, 5
    since = time.strftime("%Y-%m-%d %H:%M")
    log = log_path()
    _rotate(log)
    try:
        while True:
            _write_state(pid=os.getpid(), since=since, restarts=restarts, root=str(root))
            _clear_ready()
            started = time.monotonic()
            with open(log, "ab") as out:
                out.write(f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} bắt đầu bot (lần {restarts + 1}) ===\n"
                          .encode("utf-8"))
                out.flush()
                env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}
                child[0] = popen(_bot_command(), cwd=str(root), stdout=out, stderr=subprocess.STDOUT,
                                 stdin=subprocess.DEVNULL, env=env, **_hidden())
                code = child[0].wait()
            if code in (0, ALREADY_RUNNING, BAD_TOKEN) or (max_restarts is not None and restarts >= max_restarts):
                if code == BAD_TOKEN:
                    with open(log, "ab") as out:
                        out.write("=== Telegram từ chối token: dừng hẳn (sửa token rồi hub telegram start) ===\n"
                                  .encode("utf-8"))
                return code
            if time.monotonic() - started > 600:
                delay = 5                  # it ran fine for a while: this is a new problem
            with open(log, "ab") as out:
                out.write(f"=== bot dừng (mã {code}); chạy lại sau {delay} giây ===\n".encode("utf-8"))
            sleep(delay)
            restarts += 1
            delay = min(delay * 2, 300)
    finally:
        lock.release()


def _hidden() -> dict:
    if os.name != "nt":
        return {}
    return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}


def _pythonw() -> str:
    exe = Path(sys.executable)
    if os.name == "nt":
        quiet = exe.with_name("pythonw.exe")
        if quiet.is_file():
            return str(quiet)
    return str(exe)


def runner_command(root: Path | None = None) -> list[str]:
    """How the OS starts the supervisor (at login, or by `hub telegram start`)."""
    return [_pythonw(), "-m", "hub.interfaces.telegram.service", "run", "--dir", str(root or hub_dir())]


def start(*, popen=subprocess.Popen, wait: float = 25.0) -> str:
    current = status()
    if current.running:
        return "Bot Telegram đã chạy rồi.\n" + current.text()
    problem = _not_ready()
    if problem:
        return problem
    root = hub_dir()
    _clear_ready()
    flags = {}
    if os.name == "nt":
        flags["creationflags"] = (subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
                                  | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
    else:
        flags["start_new_session"] = True
    popen(runner_command(root), cwd=str(root), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
          stderr=subprocess.DEVNULL, close_fds=True, **flags)
    started, seen = time.monotonic(), False
    supervisor = Lock(data_dir() / SERVICE_LOCK)
    while time.monotonic() - started < wait:
        time.sleep(0.5)
        if _ready():
            return "✅ Đã bật bot Telegram chạy nền.\n" + status().text()
        alive = supervisor.held_by_other()
        seen = seen or alive
        if (seen and not alive) or (not seen and time.monotonic() - started > 10):
            break                                  # the supervisor gave up (bad token, missing library…)
    else:
        return "⏳ Bot vẫn đang khởi động (mạng chậm?). Xem lại sau: hub telegram status\n" + status().text()
    return f"❌ Bot không khởi động được. Log ({log_path()}):\n" + _tail(log_path(), 6)


def _not_ready() -> str:
    _load_env()
    if not os.getenv("HUB_TELEGRAM_BOT_TOKEN", "").strip():
        return "Chưa có HUB_TELEGRAM_BOT_TOKEN trong .env (Cài đặt > Telegram)."
    if not os.getenv("HUB_TELEGRAM_ALLOWED_USER_ID", "").strip():
        return "Chưa có HUB_TELEGRAM_ALLOWED_USER_ID trong .env (Cài đặt > Telegram)."
    try:
        import telegram  # noqa: F401
    except ImportError:
        return 'Chưa cài thư viện Telegram. Chạy: pip install -e ".[telegram]"'
    return ""


def _kill(pid: int) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, **_hidden())
    else:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass


def stop() -> str:
    current = status()
    if not current.background:
        if current.running:
            return ("Bot đang chạy trong một terminal (hub-telegram), không phải chạy nền: "
                    "dừng nó bằng Ctrl+C ở terminal đó.")
        return "Bot Telegram không chạy."
    _kill(int(current.pid))
    for _ in range(20):
        if not Lock(data_dir() / SERVICE_LOCK).held_by_other() and not bot_lock().held_by_other():
            break
        time.sleep(0.25)
    else:
        bot = bot_lock().owner()
        if bot:
            _kill(bot)
    still = status().running
    return "⚠️ Bot chưa dừng hẳn, thử lại sau vài giây." if still else "⏹ Đã dừng bot Telegram."


def restart() -> str:
    if status().background:
        stop()
    return start()


def restart_if_running(say=print) -> None:
    """After `hub update`: a background bot picks up the new code."""
    try:
        if status().background:
            say("Khởi động lại bot Telegram để dùng bản mới…")
            say(restart().splitlines()[0])
    except Exception as exc:                 # never fail an update because of the bot
        say(f"(Không khởi động lại được bot Telegram: {exc}. Chạy: hub telegram restart)")


def _tail(path: Path, lines: int = 40) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "(chưa có log)"
    return "\n".join(text.splitlines()[-lines:])


# ------------------------------------------------------------------ autostart at login
def _platform() -> str:
    if os.name == "nt":
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    return "linux" if sys.platform.startswith("linux") else ""


def _systemd_dir() -> Path:
    return Path(os.getenv("XDG_CONFIG_HOME") or Path.home() / ".config") / "systemd" / "user"


def _xdg_autostart() -> Path:
    return Path(os.getenv("XDG_CONFIG_HOME") or Path.home() / ".config") / "autostart" / f"{UNIT}.desktop"


def _launch_agent() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{PLIST}.plist"


def _has_systemd(run=subprocess.run) -> bool:
    if not shutil.which("systemctl"):
        return False
    try:
        return run(["systemctl", "--user", "show-environment"], capture_output=True, timeout=5).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _quote_win(parts: list[str]) -> str:
    return subprocess.list2cmdline(parts)


def _registry():
    import winreg
    return winreg


def autostart_location() -> str:
    kind = _platform()
    if kind == "windows":
        return "Windows: Task Manager > Startup apps (" + NAME + ")"
    if kind == "macos":
        return str(_launch_agent())
    if kind == "linux":
        unit = _systemd_dir() / f"{UNIT}.service"
        return str(unit if unit.exists() or not _xdg_autostart().exists() and _has_systemd() else _xdg_autostart())
    return ""


def autostart_enabled() -> bool:
    kind = _platform()
    if kind == "windows":
        try:
            winreg = _registry()
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
                winreg.QueryValueEx(key, NAME)
            return True
        except OSError:
            return False
    if kind == "macos":
        return _launch_agent().is_file()
    if kind == "linux":
        return (_systemd_dir() / f"{UNIT}.service").is_file() or _xdg_autostart().is_file()
    return False


def set_autostart(on: bool, *, run=subprocess.run) -> str:
    kind = _platform()
    root = hub_dir()
    command = runner_command(root)
    if not kind:
        return "Tự bật khi đăng nhập chưa hỗ trợ trên hệ điều hành này."
    if on and (problem := _not_ready()):
        return problem
    if kind == "windows":
        winreg = _registry()
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            if on:
                winreg.SetValueEx(key, NAME, 0, winreg.REG_SZ, _quote_win(command))
            else:
                try:
                    winreg.DeleteValue(key, NAME)
                except OSError:
                    pass
    elif kind == "macos":
        plist = _launch_agent()
        if on:
            plist.parent.mkdir(parents=True, exist_ok=True)
            args = "".join(f"<string>{_xml(a)}</string>" for a in command)
            plist.write_text(
                '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
                '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n<plist version="1.0"><dict>'
                f"<key>Label</key><string>{PLIST}</string><key>ProgramArguments</key><array>{args}</array>"
                f"<key>WorkingDirectory</key><string>{_xml(str(root))}</string>"
                "<key>RunAtLoad</key><true/></dict></plist>\n", encoding="utf-8")
        elif plist.exists():
            plist.unlink()
    else:
        unit, desktop = _systemd_dir() / f"{UNIT}.service", _xdg_autostart()
        if on and _has_systemd(run):
            unit.parent.mkdir(parents=True, exist_ok=True)
            unit.write_text(
                "[Unit]\nDescription=Agent Hub Telegram bot\nAfter=network-online.target\n\n"
                f"[Service]\nWorkingDirectory={root}\nExecStart={_quote_posix(command)}\n"
                "Restart=on-failure\nRestartSec=10\n\n[Install]\nWantedBy=default.target\n", encoding="utf-8")
            run(["systemctl", "--user", "daemon-reload"], capture_output=True)
            run(["systemctl", "--user", "enable", f"{UNIT}.service"], capture_output=True)
        elif on:
            desktop.parent.mkdir(parents=True, exist_ok=True)
            desktop.write_text("[Desktop Entry]\nType=Application\nName=Agent Hub Telegram\n"
                               f"Exec={_quote_posix(command)}\nPath={root}\nX-GNOME-Autostart-enabled=true\n"
                               "NoDisplay=true\n", encoding="utf-8")
        else:
            if unit.exists():
                run(["systemctl", "--user", "disable", f"{UNIT}.service"], capture_output=True)
                unit.unlink()
            if desktop.exists():
                desktop.unlink()
    if on:
        return "✅ Bot Telegram sẽ tự chạy nền mỗi khi bạn đăng nhập."
    return "Đã tắt tự bật khi đăng nhập (bot đang chạy, nếu có, vẫn chạy tới khi bạn dừng)."


def _xml(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _quote_posix(parts: list[str]) -> str:
    import shlex
    return " ".join(shlex.quote(p) for p in parts)


# ------------------------------------------------------------------ command line
HELP = """hub telegram: chạy bot Telegram nền (không cần mở terminal hay VS Code)

  hub telegram start          bật bot chạy nền (tự chạy lại nếu bị lỗi)
  hub telegram stop           dừng bot
  hub telegram restart        dừng rồi bật lại (sau khi đổi .env)
  hub telegram status         đang chạy không, có tự bật khi đăng nhập không
  hub telegram log [N]        N dòng log cuối (mặc định 40)
  hub telegram autostart on   tự bật bot mỗi khi đăng nhập máy (chỉ tài khoản của bạn, không cần quyền admin)
  hub telegram autostart off  thôi tự bật

Chạy bot trong terminal như trước: hub-telegram"""


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    action = args[0].casefold() if args else "status"
    if action == "run":                                    # what the OS starts: the supervisor itself
        if "--dir" in args and args.index("--dir") + 1 < len(args):
            os.chdir(args[args.index("--dir") + 1])
        return supervise()
    if action in {"-h", "--help", "help"}:
        print(HELP)
        return 0
    if action == "start":
        print(start())
    elif action == "stop":
        print(stop())
    elif action == "restart":
        print(restart())
    elif action == "status":
        print(status().text())
    elif action == "log":
        count = int(args[1]) if len(args) > 1 and args[1].isdigit() else 40
        _load_env()
        print(_tail(log_path(), count))
    elif action == "autostart":
        choice = args[1].casefold() if len(args) > 1 else ""
        if choice not in {"on", "off", "bật", "tắt"}:
            print("Dùng: hub telegram autostart on | off")
            return 2
        on = choice in {"on", "bật"}
        _load_env()
        print(set_autostart(on))
        if on and not status().running:
            print(start())
    else:
        print(HELP)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
