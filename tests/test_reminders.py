"""Reminders and timers: plain sentences, the store, what happens when the time comes. Nothing touches the real PC."""
import json
from datetime import datetime, timedelta

import pytest

from hub import background, pc, quick, reminders, schedules
from hub.quick import Context
from hub.schedules import describe, next_run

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


# --------------------------------------------------------------------------- sentences that used to be misread
WED = datetime(2026, 12, 23, 15, 30)


@pytest.mark.parametrize("text, when, what", [
    ("nhắc tôi gọi khách sau 5h chiều", "2026-12-23T17:00", "gọi khách"), ("nhắc tôi gọi mẹ sau 9h tối", "2026-12-23T21:00", "gọi mẹ"),
    ("nhắc tôi trong 2 giờ chiều mai họp", "2026-12-24T14:00", "họp"),
    ("nhắc tôi sau 2 tiếng tắt bếp", "2026-12-23T17:30", "tắt bếp"), ("nhắc tôi sau 1h30 tắt bếp", "2026-12-23T17:00", "tắt bếp"),
    ("nhắc tôi thứ 2 tuần sau 9h họp", "2026-12-28T09:00", "họp"), ("thứ 2 tuần sau 9h họp nhắc tôi", "2026-12-28T09:00", "họp"),
    ("nhắc tôi 9h thứ sáu tuần sau họp", "2027-01-01T09:00", "họp"), ("tuần sau thứ 2 9h nhắc tôi họp", "2026-12-28T09:00", "họp"),
    ("thứ hai tuần sau 9 giờ sáng nhắc tôi họp", "2026-12-28T09:00", "họp"), ("nhac toi thu 2 tuan sau 9h hop", "2026-12-28T09:00", "hop"),
    ("nhắc tôi thứ 5 tuần tới lúc 14h họp", "2026-12-31T14:00", "họp"), ("nhắc tôi tuần sau 9h gọi mẹ", "2026-12-30T09:00", "gọi mẹ"),
    ("nhắc tôi thứ 7 này 9h họp", "2026-12-26T09:00", "họp"), ("nhắc tôi họp nhóm thứ 2 tuần sau lúc 9h", "2026-12-28T09:00", "họp nhóm"),
    ("nhắc tôi ngày 5 tháng 3 lúc 9h nộp thuế", "2027-03-05T09:00", "nộp thuế"), ("nhắc tôi 9h sáng ngày 25 tháng 12 đi chợ", "2026-12-25T09:00", "đi chợ"),
    ("nhắc tôi 20 tháng 1 lúc 9h đi chợ", "2027-01-20T09:00", "đi chợ"), ("nhắc tôi ngày 5 tháng sau 9h đóng tiền", "2027-01-05T09:00", "đóng tiền"),
    ("nhắc tôi ngày 5 tháng 3 năm 2028 9h khám", "2028-03-05T09:00", "khám"), ("nhắc tôi 24/12/26 9h gọi mẹ", "2026-12-24T09:00", "gọi mẹ"),
    ("nhắc tôi ngày mốt 9h họp", "2026-12-25T09:00", "họp"), ("mốt 9h nhắc tôi họp", "2026-12-25T09:00", "họp"),
    ("hai mươi phút nữa nhắc tôi tắt bếp", "2026-12-23T15:50", "tắt bếp"), ("nhắc tôi mười lăm phút nữa tắt bếp", "2026-12-23T15:45", "tắt bếp"),
    ("nhắc tôi sáu mươi phút nữa tắt bếp", "2026-12-23T16:30", "tắt bếp"), ("nhắc tôi sau mười phút tắt bếp", "2026-12-23T15:40", "tắt bếp"),
    ("nhac toi hai muoi lam phut nua tat bep", "2026-12-23T15:55", "tat bep"), ("nhắc tôi tám giờ tối gọi mẹ", "2026-12-23T20:00", "gọi mẹ"),
    ("1/2 tiếng nữa nhắc tôi tắt bếp", "2026-12-23T16:00", "tắt bếp"), ("nhắc tôi 5' nữa tắt bếp", "2026-12-23T15:35", "tắt bếp"),
    ("nhắc tôi 9 giờ kém 10 tối nay họp", "2026-12-23T20:50", "họp"), ("nhắc tôi nửa đêm uống thuốc", "2026-12-24T00:00", "uống thuốc"),
    ("nhắc tôi chiều nay gọi mẹ", "2026-12-23T17:00", "gọi mẹ"),
    ("nhắc tôi 12h đêm nay đi ngủ", "2026-12-24T00:00", "đi ngủ"), ("nhắc tôi 1h đêm nay xem bóng đá", "2026-12-24T01:00", "xem bóng đá"),
    ("nhắc tôi 11h đêm nay đi ngủ", "2026-12-23T23:00", "đi ngủ"),
    ("nhắc tôi gọi anh 30 phút nữa", "2026-12-23T16:00", "gọi anh"), ("nhắc tôi gọi anh Ba mười phút nữa", "2026-12-23T15:40", "gọi anh Ba"),
    ("nhắc tôi 9h mai gửi báo cáo tháng 3", "2026-12-24T09:00", "gửi báo cáo tháng 3"),
    ("nhắc tôi gửi báo cáo tháng 3 lúc 9h sáng mai", "2026-12-24T09:00", "gửi báo cáo tháng 3"),
    ("nhắc tôi 9h mai họp kế hoạch tuần sau", "2026-12-24T09:00", "họp kế hoạch tuần sau"),
    ("5h chiều đón con nhắc tôi", "2026-12-23T17:00", "đón con"), ("8h tối gọi mẹ nhắc tôi", "2026-12-23T20:00", "gọi mẹ"),
])
def test_the_time_that_was_said(text, when, what):
    kind, rule, value = reminders.parse(text, WED)
    assert (kind, rule["at"][:16], value) == ("remind", when, what)


@pytest.mark.parametrize("text, said", [
    ("nhắc tôi ngày một lần 8h uống thuốc", "mỗi ngày lúc 08:00"),
    ("mỗi 2 ngày nhắc tôi 8h tưới cây", "mỗi 2 ngày lúc 08:00"), ("nhắc tôi cách ngày uống thuốc lúc 8h", "mỗi 2 ngày lúc 08:00"),
    ("8h sáng và 8h tối mỗi ngày nhắc tôi uống thuốc", "mỗi ngày lúc 08:00, 20:00"),
    ("mỗi ngày sáng 8h tối 9h nhắc tôi uống thuốc", "mỗi ngày lúc 08:00, 21:00"),
    ("nhắc tôi uống thuốc lúc 8h, 10h sáng và 2h chiều mỗi ngày", "mỗi ngày lúc 08:00, 10:00, 14:00"),
    ("nhắc tôi thứ 2 đến thứ 6 7h dậy", "ngày thường (thứ 2–6) lúc 07:00"),
])
def test_what_repeats(text, said):
    _kind, rule, _what = reminders.parse(text, WED)
    assert describe(rule) == said


def test_every_other_day_keeps_its_rhythm_over_the_end_of_a_month():
    rule = reminders.parse("mỗi 2 ngày nhắc tôi 8h tưới cây", datetime(2026, 12, 28, 15, 30))[1]
    at, days = datetime(2026, 12, 28, 15, 30), []
    for _ in range(4):
        at = next_run(rule, at)
        days.append(f"{at:%d/%m %H}")
    assert days == ["29/12 08", "31/12 08", "02/01 08", "04/01 08"]


@pytest.mark.parametrize("text", [
    "hôm qua mẹ nhắc tôi 8h đi học", "mẹ nhắc tôi 8h phải về nhà", "sếp nhắc tôi nộp báo cáo trước 17h", "cô giáo nhắc con mang sách lúc 7h",
    "sao 8h không nhắc tôi", "bạn quên nhắc tôi lúc 8h rồi", "8h đừng nhắc tôi nữa", "bài hát nhắc anh nhớ em lúc 8h tối",
    "bạn nhắc tôi lúc 8h chưa", "hôm qua bạn nhắc tôi lúc 8h", "vợ tôi nhắc tôi 5h đón con",
    # a time the rules cannot read whole: the model asks or works it out, nothing is set for the wrong moment
    "nhắc tôi ngày 31 tháng 2 9h đi khám", "mỗi 2 tuần 9h nhắc tôi họp", "nhắc tôi năm sau 9h", "nhắc tôi 9h tối nay và 7h sáng mai uống thuốc",
    "nhắc tôi 4h chiều gọi mẹ và 5h đón con", "nhắc tôi trước 30 phút khi họp lúc 15h",
])
def test_no_reminder_is_made(text):
    assert reminders.parse(text, WED) is None


def test_stop_after_a_clock_time():
    for text, at in (("tắt máy sau 23h", "2026-12-23T23:00"), ("tắt máy sau 11h đêm", "2026-12-23T23:00"), ("tắt máy sau 2h nữa", "2026-12-23T17:30")):
        kind, rule, what = reminders.parse(text, WED)
        assert (kind, rule["at"][:16], what) == ("do", at, "shutdown")


@pytest.mark.parametrize("text", ["nhắc tôi 9h sáng nay họp", "nhắc tôi trong 2 giờ chiều nay họp", "nhắc tôi hôm nay 14h họp"])
def test_a_moment_of_today_that_is_over_is_not_moved_to_tomorrow(text):
    said = reminders.natural(text, Context("telegram", 5, 5), WED)
    assert "đã qua" in said and not reminders.store().list()


def test_two_times_once_make_two_reminders():
    ctx = Context("telegram", 5, 5)
    said = reminders.natural("nhắc tôi uống thuốc lúc 18h và 21h", ctx, WED)
    assert "18:00 hôm nay" in said and "21:00 hôm nay" in said
    assert sorted(i.rule["at"][:16] for i in reminders.store().list()) == ["2026-12-23T18:00", "2026-12-23T21:00"]


def test_calling_off_a_reminder_with_its_time_never_makes_a_new_one():
    ctx = Context("telegram", 5, 5)
    now = datetime.now().replace(hour=15, minute=30) + timedelta(days=1)
    for text in ("nhắc tôi uống thuốc lúc 8h tối", "nhắc tôi uống sữa lúc 9h tối", "nhắc tôi uống thuốc lúc 10h tối"):
        reminders.natural(text, ctx, now)
    left = lambda: sorted(i.rule["at"][11:16] for i in reminders.store().list())  # noqa: E731
    assert "Đã huỷ" in reminders.natural("huỷ nhắc uống thuốc lúc 8h tối", ctx, now) and left() == ["21:00", "22:00"]
    assert "Đã huỷ" in reminders.natural("đừng nhắc tôi lúc 9h tối nữa", ctx, now) and left() == ["22:00"]
    for text in ("đừng nhắc tôi uống sữa lúc 6h tối", "không cần nhắc tôi lúc 7h", "huỷ nhắc họp lúc 8h tối"):
        said = reminders.natural(text, ctx, now)
        assert "Không thấy" in said and "uống thuốc" in said and left() == ["22:00"]


def test_a_reminder_missed_by_a_day_is_still_told(ctx):
    reminders.remind_command("30 phút nữa nộp hồ sơ", ctx, NOW)
    reminders.timer_command("30 phút tắt máy", ctx, NOW)
    done, back = [], NOW + timedelta(days=2)
    texts = [text for _i, text in reminders.due(back, do=done.append)]
    assert done == [] and len(texts) == 2
    [told] = [t for t in texts if "nộp hồ sơ" in t]
    assert "10:30 15/12" in told and told.buttons                                           # it can be put off like any other
    assert "tắt máy" in next(t for t in texts if t is not told)
    assert reminders.due(back + timedelta(minutes=1)) == []


def test_missed_repeating_reminders_do_not_pile_up(ctx):
    store = reminders.store()
    store.add("ngày 16 hằng tháng 9h", "remind|đóng tiền nhà", 7, 7, NOW)
    store.add("mỗi 30 phút", "remind|uống nước", 7, 7, NOW)
    texts = [text for _i, text in reminders.due(datetime(2026, 12, 18, 9, 10))]
    assert len(texts) == 1 and "đóng tiền nhà" in texts[0]
    assert len(store.list()) == 2


def test_damaged_reminders_are_kept_and_the_user_is_told():
    from hub.memory.store import data_dir
    (data_dir() / "reminders.json").write_text("[{", encoding="utf-8")
    events = background.collect(NOW)
    assert any("reminders.hong-" in e.text for e in events) and list(data_dir().glob("reminders.hong-*.json"))
    assert not any("hong" in e.text for e in background.collect(NOW))
