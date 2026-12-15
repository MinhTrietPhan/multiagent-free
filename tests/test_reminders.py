"""Reminders and timers: plain sentences, the store, what happens when the time comes. Nothing touches the real PC."""
import json
from datetime import datetime, timedelta

import pytest

from hub import background, pc, quick, reminders, schedules

NOW = datetime(2026, 12, 15, 10, 0, 30)               # a Tuesday


@pytest.fixture(autouse=True)
def safe(monkeypatch):
    def refuse(*_a, **_k):
        raise AssertionError("a test must never control the real computer")
    for name in ("pause_media", "lock", "sleep", "shutdown", "cancel_shutdown", "mute", "powershell"):
        monkeypatch.setattr(pc, name, refuse)
    monkeypatch.setattr(background, "bot_running", lambda: False)


@pytest.fixture
def ctx():
    return quick.Context("telegram", 7, 7)


@pytest.mark.parametrize("text, when, what", [
    ("30 phút nữa nhắc tôi cho bé uống sữa", "10:30 hôm nay", "cho bé uống sữa"),
    ("nhắc tôi cho bé uống sữa 30 phút nữa", "10:30 hôm nay", "cho bé uống sữa"),
    ("nhac toi 5 phut nua tat bep", "10:05 hôm nay", "tat bep"),
    ("1 tiếng rưỡi nữa nhắc mẹ tắt bếp", "11:30 hôm nay", "tắt bếp"),
    ("2h30 nữa nhắc tôi ăn trưa", "12:30 hôm nay", "ăn trưa"),
    ("nửa tiếng nữa nhắc tôi gọi điện", "10:30 hôm nay", "gọi điện"),
    ("nhắc tôi 8h tối mai họp phụ huynh", "20:00 ngày mai", "họp phụ huynh"),
    ("tối nay 8h nhắc tôi xem phim", "20:00 hôm nay", "xem phim"),
    ("nhắc tôi lúc 3h đón bé", "15:00 hôm nay", "đón bé"),
    ("nhắc tôi thứ 6 nộp báo cáo lúc 17h", "17:00 thứ 6 18/12", "nộp báo cáo"),
    ("nhắc tôi mua sữa lúc 9h sáng mai", "09:00 ngày mai", "mua sữa"),
    ("nhắc tôi ngày 20/12 9h đi khám", "09:00 chủ nhật 20/12", "đi khám"),
    ("nhắc mình uống thuốc lúc 9h sáng mỗi ngày", "mỗi ngày lúc 09:00", "uống thuốc"),
    ("đặt báo thức 6h sáng mai", "06:00 ngày mai", "Báo thức!"),
])
def test_reminder_sentences(text, when, what):
    kind, rule, value = reminders.parse(text, NOW)
    assert (kind, reminders.when_text(rule, NOW), value) == ("remind", when, what)


@pytest.mark.parametrize("text, when, kind, value", [
    ("45 phút nữa tắt video", "10:45 hôm nay", "do", "pause"),
    ("hẹn giờ tắt nhạc sau 20 phút", "10:20 hôm nay", "do", "pause"),
    ("hẹn 30 phút tắt video", "10:30 hôm nay", "do", "pause"),
    ("11h đêm tắt máy", "23:00 hôm nay", "do", "shutdown"),
    ("sau 1 tiếng khoá máy", "11:00 hôm nay", "do", "lock"),
    ("10 phút nữa mở youtube hoạt hình cho bé", "10:10 hôm nay", "open", "mở youtube hoạt hình cho bé"),
])
def test_timer_sentences(text, when, kind, value):
    found = reminders.parse(text, NOW)
    assert (found[0], reminders.when_text(found[1], NOW), found[2]) == (kind, when, value)


@pytest.mark.parametrize("text", [
    "bật nhạc cho mình", "nhắc lại câu trả lời trước", "nhắc tôi đang làm gì", "viết hàm tắt video sau 30 phút",
    "video này dài 30 phút", "trong 5 phút tóm tắt bài này", "sao 30 phút nữa máy lại tắt?", "tạm dừng",
    "sửa lỗi màn hình bị khoá máy", "tắt video",
])
def test_other_talk_is_left_alone(text, ctx):
    assert reminders.natural(text, ctx, NOW) is None


def test_commands_read_clock_times_and_delays(ctx):
    assert "Sẽ nhắc lúc 10:30 hôm nay: «uống thuốc»" in reminders.remind_command("30 phút uống thuốc", ctx, NOW)
    assert "Sẽ tắt máy lúc 23:00 hôm nay" in reminders.timer_command("23h tắt máy", ctx, NOW)
    assert "«Hết giờ!»" in reminders.timer_command("5 phút", ctx, NOW)
    assert "Chưa rõ thời gian" in reminders.remind_command("uống thuốc", ctx, NOW)
    listed = reminders.remind_command("", ctx, NOW)
    assert listed.index("Hết giờ") < listed.index("uống thuốc") < listed.index("tắt máy") and listed.buttons
    item = reminders.store().list()[0]
    assert "Đã huỷ" in reminders.remind_command(f"xoá {item.id}", ctx)
    assert "Không có mục" in reminders.remind_command(f"xoá {item.id}", ctx)


def test_warning_when_nothing_will_deliver_it():
    assert "hub telegram start" in reminders.remind_command("5 phút uống nước", quick.Context("cli"), NOW)
    assert "VS Code" in reminders.remind_command("5 phút uống nước", quick.Context("vscode"), NOW)


def test_due_reminder_once_with_snooze(ctx):
    reminders.remind_command("30 phút nữa uống thuốc", ctx, NOW)
    assert reminders.due(NOW + timedelta(minutes=29)) == []
    [(item, text)] = reminders.due(NOW + timedelta(minutes=30, seconds=5))
    assert "Nhắc bạn:** uống thuốc" in text and item.chat_id == 7
    assert reminders.due(NOW + timedelta(minutes=31)) == []
    snooze = text.buttons[0][1][1]
    assert snooze == f"/remind lai {item.id} 10"
    command, arg = quick.find(snooze)
    assert "«uống thuốc»" in reminders.remind_command(arg, ctx, NOW + timedelta(minutes=30))
    assert len(snooze.encode()) + 2 <= 64                     # Telegram callback_data limit


def test_repeating_reminder_stays(ctx):
    reminders.natural("nhắc tôi uống thuốc lúc 9h sáng mỗi ngày", ctx, NOW)
    tomorrow = datetime(2026, 12, 16, 9, 0, 5)
    assert len(reminders.due(tomorrow)) == 1 and len(reminders.due(tomorrow + timedelta(days=1))) == 1


def test_late_reminder_is_told_late_timer_is_dropped(ctx):
    reminders.remind_command("30 phút nữa uống thuốc", ctx, NOW)
    reminders.timer_command("30 phút tắt máy", ctx, NOW)
    done = []
    texts = [text for _i, text in reminders.due(NOW + timedelta(hours=3), do=lambda a: done.append(a) or "x")]
    assert any("Trễ 150 phút" in t for t in texts) and any("Bỏ qua hẹn giờ «tắt máy»" in t for t in texts)
    assert done == []


def test_timer_runs_its_action_and_open_sentence(ctx):
    reminders.timer_command("10 phút tắt video", ctx, NOW)
    reminders.natural("10 phút nữa mở youtube hoạt hình cho bé", ctx, NOW)
    reminders.timer_command("10 phút tắt máy", ctx, NOW)
    done, opened = [], []
    out = reminders.due(NOW + timedelta(minutes=10, seconds=3), do=lambda a: done.append(a) or f"đã {a}",
                        open_sentence=lambda s: opened.append(s) or "▶️ Đang phát")
    assert sorted(done) == ["pause", "shutdown"] and opened == ["mở youtube hoạt hình cho bé"]
    buttons = [t.buttons for _i, t in out if "shutdown" in t][0]
    assert buttons == [[("Huỷ tắt máy", "/remind huytatmay")]]


def test_immediate_power_words_need_the_whole_sentence(ctx, monkeypatch):
    done = []
    monkeypatch.setattr(pc, "do", lambda a: done.append(a) or "ok")
    assert reminders.natural("khoá máy giúp tôi", ctx) == "ok" and done == ["lock"]
    reply = reminders.natural("tắt máy tính", ctx)
    assert done == ["lock", "shutdown"] and reply.buttons[0][0][1] == "/remind huytatmay"
    assert reminders.natural("cách tắt máy tính từ xa", ctx) is None
    assert reminders.natural("tắt máy ảo docker", ctx) is None and len(done) == 2


def test_turned_off(ctx, monkeypatch):
    monkeypatch.setenv("HUB_PC", "0")
    assert "HUB_PC=0" in reminders.timer_command("5 phút tắt máy", ctx, NOW)
    assert "HUB_PC=0" in pc.do("lock")


def test_background_delivers_to_inbox_and_telegram(ctx, monkeypatch):
    reminders.remind_command("5 phút nữa uống nước", ctx, NOW)
    events = background.collect(NOW + timedelta(minutes=6))
    sent = []
    background.deliver(events, telegram=lambda chat, text, **kw: sent.append((chat, text, kw["buttons"])))
    assert sent[0][0] == 7 and "uống nước" in sent[0][1] and sent[0][2]
    items = schedules.Inbox().take()
    assert items[0]["title"] == "⏰ Nhắc việc" and "uống nước" in items[0]["text"]
    assert background.collect(NOW + timedelta(minutes=7)) == []

    def broken(_now):
        raise RuntimeError("x")
    reminders.remind_command("5 phút nữa ăn", ctx, NOW)
    monkeypatch.setattr(background, "SOURCES", [broken, background._reminders])
    assert len(background.collect(NOW + timedelta(minutes=6))) == 1


def test_telegram_http_payload_has_buttons_and_files(monkeypatch, tmp_path):
    monkeypatch.setenv("HUB_TELEGRAM_BOT_TOKEN", "t")
    monkeypatch.setenv("HUB_TELEGRAM_ALLOWED_USER_ID", "9")
    posts, files = [], []
    assert schedules.send_telegram(0, "xin chào", post=lambda u, p: posts.append(p), buttons=[[("Xong", "/remind xong")]],
                                   files=[tmp_path / "a.png"], send_file=lambda c, p, t: files.append((c, p.name)))
    assert json.loads(json.dumps(posts[0]))["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == "q|/remind xong"
    assert files == [(9, "a.png")]


def test_at_rule_in_schedule_store(tmp_path):
    store = schedules.ScheduleStore(tmp_path / "s.json")
    rule = {"kind": "at", "at": "2026-12-15T10:00:45"}
    item = store.add(rule, "/x", now=NOW)
    assert item.next_run == "2026-12-15T10:00:45" and "10:00" in item.when
    assert store.due(datetime(2026, 12, 15, 10, 0, 40)) == [] and len(store.due(datetime(2026, 12, 15, 10, 0, 46))) == 1
    with pytest.raises(ValueError):
        store.add(rule, "/x", now=datetime(2026, 12, 15, 11, 0))


def test_pause_uses_the_real_player_state(monkeypatch):
    monkeypatch.undo()
    if not pc.sys.platform.startswith("win"):
        pytest.skip("Windows")
    assert "Đã tạm dừng" in pc.pause_media(shell=lambda s: (0, "paused=1"), press=None)
    assert "Không có" in pc.pause_media(shell=lambda s: (0, "paused=0"), press=None)
    pressed = []
    pc.pause_media(shell=lambda s: (1, "lỗi"), press=lambda a, n: pressed.append(a) or "")
    assert pressed == ["play_pause"]
    calls = []

    class Done:
        returncode, stdout, stderr = 0, b"", b""
    assert "60 giây" in pc.shutdown(run=lambda argv, **_k: calls.append(argv) or Done())
    assert calls == [["shutdown", "/s", "/t", "60"]]
