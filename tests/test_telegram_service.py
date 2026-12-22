"""The Telegram bot in the background: one instance, restarts after a crash, start at login (per user)."""
import subprocess
import sys
import types

import pytest

from hub.interfaces.telegram import service


@pytest.fixture
def hubdir(tmp_path, monkeypatch):
    root = tmp_path / "hub"
    root.mkdir()
    monkeypatch.chdir(root)                    # supervise() changes directory: restored after the test
    monkeypatch.setattr(service, "hub_dir", lambda: root)
    return root


def test_lock_is_exclusive_and_released(tmp_path):
    first, second = service.Lock(tmp_path / "x.lock"), service.Lock(tmp_path / "x.lock")
    assert first.acquire()
    assert not second.acquire() and second.held_by_other()
    assert first.owner() and first.owner() == second.owner()
    first.release()
    assert not second.held_by_other() and second.acquire()
    second.release()


def test_a_crashed_process_leaves_no_stale_lock(tmp_path):
    path = tmp_path / "bot.lock"
    holder = subprocess.Popen([sys.executable, "-c", (
        "import sys, time; from hub.interfaces.telegram.service import Lock\n"
        f"lock = Lock(r'{path}'); assert lock.acquire(); print('ok', flush=True); time.sleep(60)")],
        stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "ok"
        assert service.Lock(path).held_by_other()
    finally:
        holder.kill()
        holder.wait()
    assert not service.Lock(path).held_by_other()


def test_a_second_bot_refuses_to_start(capsys):
    lock = service.hold_bot_lock()
    try:
        with pytest.raises(SystemExit) as stop:
            service.hold_bot_lock()
        assert stop.value.code == service.ALREADY_RUNNING
        assert "hub telegram stop" in capsys.readouterr().err
    finally:
        lock.release()


class FakeChild:
    def __init__(self, code):
        self.code = code

    def wait(self):
        return self.code

    def poll(self):
        return self.code


def test_supervisor_restarts_a_crashed_bot_with_backoff(hubdir):
    codes, launched, slept = [1, 1, 0], [], []

    def popen(argv, **kwargs):
        launched.append((argv, kwargs["cwd"]))
        kwargs["stdout"].write(b"bot output\n")
        return FakeChild(codes[len(launched) - 1])

    assert service.supervise(popen=popen, sleep=slept.append) == 0
    assert len(launched) == 3 and slept == [5, 10]
    assert launched[0][0][1:] == ["-m", "hub.interfaces.telegram.bot"] and launched[0][1] == str(hubdir)
    assert service._state()["restarts"] == 2
    log = service.log_path().read_text(encoding="utf-8")
    assert log.count("bắt đầu bot") == 3 and "bot dừng (mã 1); chạy lại sau 5 giây" in log
    assert not service.Lock(service.data_dir() / service.SERVICE_LOCK).held_by_other()   # released


def test_supervisor_gives_up_when_another_bot_runs(hubdir):
    slept = []
    assert service.supervise(popen=lambda argv, **kw: FakeChild(service.ALREADY_RUNNING),
                             sleep=slept.append) == service.ALREADY_RUNNING
    assert slept == []


def test_only_one_supervisor(hubdir):
    held = service.Lock(service.data_dir() / service.SERVICE_LOCK)
    assert held.acquire()
    try:
        assert service.supervise(popen=lambda *a, **k: pytest.fail("must not start")) == service.ALREADY_RUNNING
    finally:
        held.release()


def test_status_and_stop_when_nothing_runs(hubdir):
    state = service.status()
    assert not state.running and not state.background
    assert "không chạy" in state.text() and "hub telegram start" in state.text()
    assert service.stop() == "Bot Telegram không chạy."


def test_a_bot_started_in_a_terminal_is_not_killed_by_stop(hubdir):
    lock = service.hold_bot_lock()
    try:
        state = service.status()
        assert state.running and not state.background
        assert "Ctrl+C" in service.stop()
        assert "đã chạy rồi" in service.start()
    finally:
        lock.release()


def test_start_needs_token_and_user(hubdir, monkeypatch):
    monkeypatch.delenv("HUB_TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.setattr(service, "_load_env", lambda root=None: None)
    assert "HUB_TELEGRAM_BOT_TOKEN" in service.start(popen=lambda *a, **k: pytest.fail("must not start"))
    monkeypatch.setenv("HUB_TELEGRAM_BOT_TOKEN", "123:abc")
    monkeypatch.delenv("HUB_TELEGRAM_ALLOWED_USER_ID", raising=False)
    assert "HUB_TELEGRAM_ALLOWED_USER_ID" in service.start(popen=lambda *a, **k: pytest.fail("must not start"))


def test_runner_command_starts_the_supervisor_without_a_window(hubdir):
    argv = service.runner_command(hubdir)
    assert argv[1:] == ["-m", "hub.interfaces.telegram.service", "run", "--dir", str(hubdir)]
    if sys.platform == "win32":
        assert argv[0].lower().endswith("pythonw.exe")


def fake_winreg():
    values = {}

    class Key:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def query(key, name):
        if name not in values:
            raise FileNotFoundError(name)
        return values[name], 1

    def delete(key, name):
        if name not in values:
            raise FileNotFoundError(name)
        del values[name]

    module = types.SimpleNamespace(
        HKEY_CURRENT_USER=1, KEY_SET_VALUE=2, REG_SZ=1, OpenKey=lambda *a: Key(),
        SetValueEx=lambda key, name, _r, _t, value: values.__setitem__(name, value),
        QueryValueEx=query, DeleteValue=delete)
    return module, values


def test_autostart_on_windows_uses_the_users_run_key(hubdir, monkeypatch):
    module, values = fake_winreg()
    monkeypatch.setattr(service, "_platform", lambda: "windows")
    monkeypatch.setattr(service, "_registry", lambda: module)
    monkeypatch.setattr(service, "_not_ready", lambda: "")
    assert not service.autostart_enabled()
    assert "tự chạy nền" in service.set_autostart(True)
    assert service.autostart_enabled()
    command = values[service.NAME]
    assert "hub.interfaces.telegram.service run --dir" in command and str(hubdir) in command
    assert "Đã tắt" in service.set_autostart(False)
    assert not service.autostart_enabled() and service.NAME not in values
    service.set_autostart(False)                                        # twice: no error


def test_autostart_refused_without_a_token(hubdir, monkeypatch):
    module, values = fake_winreg()
    monkeypatch.setattr(service, "_platform", lambda: "windows")
    monkeypatch.setattr(service, "_registry", lambda: module)
    monkeypatch.setattr(service, "_not_ready", lambda: "Chưa có HUB_TELEGRAM_BOT_TOKEN trong .env")
    assert "HUB_TELEGRAM_BOT_TOKEN" in service.set_autostart(True) and not values


def test_autostart_on_linux_with_and_without_systemd(hubdir, tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(service, "_platform", lambda: "linux")
    monkeypatch.setattr(service, "_not_ready", lambda: "")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setattr(service.shutil, "which", lambda name: "/usr/bin/systemctl")

    def run(argv, **kwargs):
        calls.append(argv[2:])
        return types.SimpleNamespace(returncode=0)

    service.set_autostart(True, run=run)
    unit = tmp_path / "cfg" / "systemd" / "user" / "agent-hub-telegram.service"
    text = unit.read_text(encoding="utf-8")
    assert "hub.interfaces.telegram.service run --dir" in text and "Restart=on-failure" in text
    assert ["enable", "agent-hub-telegram.service"] in calls and service.autostart_enabled()
    service.set_autostart(False, run=run)
    assert not unit.exists() and ["disable", "agent-hub-telegram.service"] in calls

    monkeypatch.setattr(service.shutil, "which", lambda name: None)       # no systemd: desktop autostart
    service.set_autostart(True, run=run)
    desktop = tmp_path / "cfg" / "autostart" / "agent-hub-telegram.desktop"
    assert "service run --dir" in desktop.read_text(encoding="utf-8") and service.autostart_enabled()
    service.set_autostart(False, run=run)
    assert not desktop.exists() and not service.autostart_enabled()


def test_autostart_on_macos_writes_a_launch_agent(hubdir, tmp_path, monkeypatch):
    monkeypatch.setattr(service, "_platform", lambda: "macos")
    monkeypatch.setattr(service, "_not_ready", lambda: "")
    monkeypatch.setattr(service.Path, "home", lambda: tmp_path)
    service.set_autostart(True)
    plist = tmp_path / "Library" / "LaunchAgents" / "com.agenthub.telegram.plist"
    text = plist.read_text(encoding="utf-8")
    assert "<string>hub.interfaces.telegram.service</string>" in text and "<key>RunAtLoad</key><true/>" in text
    service.set_autostart(False)
    assert not plist.exists()


def test_update_restarts_a_background_bot(monkeypatch):
    said = []
    monkeypatch.setattr(service, "status", lambda: types.SimpleNamespace(background=True))
    monkeypatch.setattr(service, "restart", lambda: "✅ Đã bật bot Telegram chạy nền.\n…")
    service.restart_if_running(say=said.append)
    assert said == ["Khởi động lại bot Telegram để dùng bản mới…", "✅ Đã bật bot Telegram chạy nền."]

    def broken():
        raise OSError("boom")

    monkeypatch.setattr(service, "status", broken)
    said.clear()
    service.restart_if_running(say=said.append)
    assert "hub telegram restart" in said[0]


def test_cli_and_settings_page(hubdir, monkeypatch, capsys):
    from hub import cli, settings_api
    monkeypatch.setattr(service, "autostart_enabled", lambda: False)
    monkeypatch.setattr(sys, "argv", ["hub", "telegram", "status"])
    with pytest.raises(SystemExit) as done:
        cli.main()
    assert done.value.code == 0 and "Bot Telegram không chạy" in capsys.readouterr().out
    assert service.main(["autostart"]) == 2
    state = settings_api.get_all()["telegram"]
    assert state["running"] is False and state["error"] == ""
    assert "(chưa có log)" in settings_api.handle("settings.telegram", {"action": "log"})["text"]
    with pytest.raises(ValueError):
        settings_api.handle("settings.telegram", {"action": "xoá"})


def test_start_waits_until_telegram_accepted_the_token(hubdir, monkeypatch):
    monkeypatch.setattr(service, "_not_ready", lambda: "")
    launched = []

    def popen(argv, **kwargs):
        launched.append(argv)
        service.mark_ready("my_hub_bot")              # what the bot's post_init does

    reply = service.start(popen=popen, wait=3)
    assert reply.startswith("✅ Đã bật bot Telegram chạy nền") and launched[0][2:4] == ["hub.interfaces.telegram.service",
                                                                                      "run"]


def test_start_reports_a_bot_that_died(hubdir, monkeypatch):
    monkeypatch.setattr(service, "_not_ready", lambda: "")
    monkeypatch.setattr(service.time, "sleep", lambda s: None)
    service.log_path().write_text("ERROR Telegram từ chối HUB_TELEGRAM_BOT_TOKEN\n", encoding="utf-8")
    alive = iter([True, True, False])
    monkeypatch.setattr(service.Lock, "held_by_other", lambda self: next(alive, False))
    monkeypatch.setattr(service, "status", lambda: types.SimpleNamespace(running=False))
    reply = service.start(popen=lambda *a, **k: None, wait=30)
    assert reply.startswith("❌ Bot không khởi động được") and "từ chối HUB_TELEGRAM_BOT_TOKEN" in reply


def test_status_names_the_bot_once_it_is_ready(hubdir):
    lock = service.hold_bot_lock()
    try:
        service.mark_ready("my_hub_bot")
        assert "@my_hub_bot" in service.status().text()
    finally:
        lock.release()


def test_the_token_never_reaches_the_log(tmp_path):
    import logging
    token = "123456:SECRET-token"
    stream = __import__("io").StringIO()
    handler = logging.StreamHandler(stream)
    logger = logging.getLogger("test-telegram-token")
    logger.addHandler(handler)
    handler.addFilter(service.HideToken(token))
    try:
        logger.warning("HTTP Request: POST https://api.telegram.org/bot%s/getUpdates", token)
        try:
            raise RuntimeError(f"The token `{token}` was rejected by the server.")
        except RuntimeError:
            logger.exception("failed")
    finally:
        logger.removeHandler(handler)
    text = stream.getvalue()
    assert "SECRET" not in text and text.count("<token>") == 2 and "RuntimeError" in text


def test_settings_state_for_the_vscode_checkbox(hubdir, monkeypatch):
    from hub import settings_api
    monkeypatch.setattr(service, "autostart_enabled", lambda: False)      # not this computer's real setting
    state = settings_api.handle("settings.telegram", {"action": "state"})["telegram"]
    assert state["autostart"] is False and state["running"] is False


def test_telegram_menu_matches_the_handlers():
    import re
    from pathlib import Path

    from hub import quick
    from hub.interfaces.telegram import bot
    from hub.registry import AGENTS
    from hub.menu import MAIN as menu
    from hub.menu import short_help
    source = Path(bot.__file__).read_text(encoding="utf-8")
    handled = set(re.findall(r'CommandHandler\("(\w+)"', source)) | {"open", "youtube"} | {a.name for a in AGENTS} \
        | {c.name for c in quick.COMMANDS}
    assert [name for name, _ in menu] == ["code", "research", "project", "new", "sessions", "undo", "youtube", "screen", "status", "stop", "lock", "help"]
    assert "/help tất cả" in short_help() and "/privacy" not in short_help()
    for name, text in menu:
        assert name in handled and re.fullmatch(r"[a-z0-9_]{1,32}", name) and 3 <= len(text) <= 256
