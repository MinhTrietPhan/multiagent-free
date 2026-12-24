"""Small things the hub does to this computer when its owner asks: pause what plays, lock, sleep, shut down.

Windows first (the hub's usual home); Linux and macOS use the desktop's own commands when they exist. Nothing here
takes text from a web page or a model: the action names are fixed and the arguments are ours.
HUB_PC=0 turns all of it off.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys

GRACE_SECONDS = 60               # a shutdown always leaves this long to cancel it

ACTION_NAMES = {"pause": "tạm dừng video", "mute": "tắt tiếng", "lock": "khoá máy", "sleep": "cho máy ngủ",
                "shutdown": "tắt máy", "restart": "khởi động lại máy", "hibernate": "cho máy ngủ đông"}


def enabled() -> bool:
    return os.getenv("HUB_PC", "1").strip().lower() not in {"0", "false", "no", "off"}


def _hidden() -> dict:
    return {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}


def powershell(script: str, timeout: float = 20, run=subprocess.run) -> tuple[int, str]:
    """(exit code, output) of one of OUR scripts in Windows PowerShell; never text from the user in ``script``."""
    argv = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command",
            "[Console]::OutputEncoding=[Text.Encoding]::UTF8\n" + script]
    try:
        done = run(argv, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL, **_hidden())
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, f"{type(exc).__name__}: {exc}"
    return done.returncode, (done.stdout or b"").decode("utf-8", "replace").strip()


# Windows knows which app plays (the same list as the media flyout): pause only what is playing. The media key is a
# toggle, so pressing it on a paused video would start it again.
_PAUSE = r"""
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$as = ([System.WindowsRuntimeSystemExtensions].GetMethods() | ? { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Wait-Op($op, $type) { $task = $as.MakeGenericMethod($type).Invoke($null, @($op)); $null = $task.Wait(5000); $task.Result }
$null = [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager,Windows.Media.Control,ContentType=WindowsRuntime]
$t = [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager]
$m = Wait-Op ($t::RequestAsync()) $t
$n = 0
foreach ($s in $m.GetSessions()) {
  if ("$($s.GetPlaybackInfo().PlaybackStatus)" -eq 'Playing') { if (Wait-Op ($s.TryPauseAsync()) ([bool])) { $n++ } }
}
Write-Output "paused=$n"
"""


def pause_media(shell=powershell, press=None) -> str:
    """Pause whatever is playing; '' when nothing was playing is also fine (reported as text)."""
    if os.name == "nt":
        code, out = shell(_PAUSE)
        if code == 0 and "paused=" in out:
            return "⏸ Đã tạm dừng video/nhạc." if not out.rstrip().endswith("paused=0") else \
                "⏸ Không có video/nhạc nào đang phát."
    from .opener import press_media
    error = (press or press_media)("play_pause", 1)
    return error or "⏸ Đã bấm Tạm dừng/Phát."


def _first(*commands: list[str], run=subprocess.run) -> str:
    """Run the first command that exists; '' = done."""
    for argv in commands:
        if not shutil.which(argv[0]):
            continue
        try:
            done = run(argv, capture_output=True, timeout=20, stdin=subprocess.DEVNULL, **_hidden())
        except (OSError, subprocess.SubprocessError) as exc:
            return f"{type(exc).__name__}: {exc}"
        if done.returncode == 0:
            return ""
        return (done.stderr or done.stdout or b"").decode("utf-8", "replace").strip()[:200] or f"mã lỗi {done.returncode}"
    return "máy này không có lệnh phù hợp"


def lock(run=subprocess.run) -> str:
    if os.name == "nt":
        error = _first(["rundll32.exe", "user32.dll,LockWorkStation"], run=run)
    elif sys.platform == "darwin":
        error = _first(["pmset", "displaysleepnow"], run=run)
    else:
        error = _first(["loginctl", "lock-session"], ["xdg-screensaver", "lock"], run=run)
    return f"Không khoá được máy: {error}" if error else "🔒 Đã khoá máy."


# rundll32 hands SetSuspendState a text pointer as its first argument, so "powrprof.dll,SetSuspendState 0,1,0"
# hibernates when hibernation is on, or does nothing. The real call, a few seconds later from its own process, lets
# the reply reach the chat before the computer sleeps.
SLEEP_DELAY = 5
_SLEEP_SOON = "import ctypes, time; time.sleep({delay}); ctypes.WinDLL('powrprof').SetSuspendState(0, 0, 0)"


def sleep(run=subprocess.run, start=subprocess.Popen) -> str:
    if os.name == "nt":
        try:
            start([sys.executable, "-c", _SLEEP_SOON.format(delay=SLEEP_DELAY)], stdin=subprocess.DEVNULL,
                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                  creationflags=subprocess.CREATE_NO_WINDOW | subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)
        except OSError as exc:
            return f"Không cho máy ngủ được: {exc}"
        return f"😴 Máy sẽ ngủ sau {SLEEP_DELAY} giây. Bot sẽ nghỉ tới khi máy thức lại."
    elif sys.platform == "darwin":
        error = _first(["pmset", "sleepnow"], run=run)
    else:
        error = _first(["systemctl", "suspend"], run=run)
    return f"Không cho máy ngủ được: {error}" if error else "😴 Đã cho máy ngủ. Bot sẽ nghỉ tới khi máy thức lại."


def shutdown(run=subprocess.run, grace: int = GRACE_SECONDS) -> str:
    """Shut down after a grace period (no /f: an app with unsaved work can still hold it)."""
    if os.name == "nt":
        error = _first(["shutdown", "/s", "/t", str(grace)], run=run)
    else:
        error = _first(["shutdown", "-h", "+1"], run=run)
    return f"Không tắt được máy: {error}" if error else f"⏻ Máy sẽ tắt sau {grace} giây. Bấm Huỷ nếu đổi ý."


def restart(run=subprocess.run, grace: int = GRACE_SECONDS) -> str:
    """Restart after the same grace period; the same command cancels it."""
    error = _first(["shutdown", "/r", "/t", str(grace)] if os.name == "nt" else ["shutdown", "-r", "+1"], run=run)
    return f"Không khởi động lại được máy: {error}" if error else \
        f"🔄 Máy sẽ khởi động lại sau {grace} giây. Bấm Huỷ nếu đổi ý. Bot chạy lại khi Agent Hub được mở lại."


def hibernate(run=subprocess.run) -> str:
    error = _first(["shutdown", "/h"] if os.name == "nt" else ["systemctl", "hibernate"], run=run)
    return f"Không cho máy ngủ đông được: {error} (Windows có thể đang tắt ngủ đông; dùng «cho máy ngủ» thay thế)" if error else "😴 Máy đang ngủ đông."


def cancel_shutdown(run=subprocess.run) -> str:
    error = _first(["shutdown", "/a"] if os.name == "nt" else ["shutdown", "-c"], run=run)
    return "Không có lệnh tắt máy nào đang chờ." if error else "✅ Đã huỷ tắt máy."


def mute(press=None) -> str:
    from .opener import MEDIA_DONE, press_media
    return (press or press_media)("mute", 1) or MEDIA_DONE["mute"]


_POWER_WORDS = {"ngu": "sleep", "sleep": "sleep", "khoa": "lock", "lock": "lock", "tat": "shutdown", "tat may": "shutdown",
                "shutdown": "shutdown", "khoi dong lai": "restart", "restart": "restart", "reboot": "restart", "ngu dong": "hibernate", "hibernate": "hibernate"}


def power_command(arg: str, ctx=None):
    """/may ngủ | khoá | tắt | huỷ: the computer itself, now (hẹn giờ: /timer)."""
    from .schedules import fold
    word = fold(arg or "").strip(" .!")
    if word in {"huy", "huy tat", "huy tat may"}:
        return cancel_shutdown()
    action = _POWER_WORDS.get(word)
    if action is None:
        return "Dùng: /may ngủ | ngủ đông | khoá | tắt | khởi động lại | huỷ (huỷ lệnh tắt máy). Hẹn giờ: /timer 23h tắt máy"
    done = do(action)
    return with_cancel(action, done)


def with_cancel(action: str, done: str) -> str:
    """A shutdown or a restart waits a minute: with a button to stop it."""
    from .quick import Reply
    label = {"shutdown": "Huỷ tắt máy", "restart": "Huỷ khởi động lại"}.get(action)
    return Reply(done, buttons=[[(label, "/remind huytatmay")]]) if label else done


def do(action: str) -> str:
    """Run one action of ACTION_NAMES."""
    if not enabled():
        return "Điều khiển máy đang tắt (HUB_PC=0 trong .env)."
    return {"pause": pause_media, "mute": mute, "lock": lock, "sleep": sleep, "shutdown": shutdown, "restart": restart, "hibernate": hibernate}[action]()
