"""A sentence with several wishes: every one is done, or nothing here takes it (the chat agent then reads the whole)."""
from datetime import datetime

import pytest

from hub import quick, reminders, understand
from hub.evals.fake_pc import FakePC

CTX = quick.Context("telegram", 1, 1)


@pytest.fixture
def pc(monkeypatch, tmp_path):
    windows = (("winword", "bài.docx - Word"), ("zalo", "Zalo"), ("notepad", "ghi chú - Notepad"), ("chrome", "Agent Hub"))
    return FakePC(playing="nhạc nhẹ", windows=windows).install(tmp_path, monkeypatch.setattr)


def say(text, interface="telegram"):
    return quick.natural(text, quick.Context(interface, 1, 1))


@pytest.mark.parametrize("text, did", [
    ("tạm dừng nhạc, giảm độ sáng còn 30 với chụp màn hình gửi tôi", ["pause", "brightness 30", "screenshot"]),
    ("tắt mic rồi chuyển sang chế độ tối", ["mic mute on", "dark True"]),
    ("chụp màn hình rồi khoá máy", ["screenshot", "lock"]),
    ("khoá máy rồi chụp màn hình", ["screenshot", "lock"]),                 # nothing can be done after the lock
    ("khoá máy rồi tắt màn hình", ["lock"]),
    ("giảm độ sáng còn 40, âm lượng 20 và tắt bluetooth", ["brightness 40", "volume 20", "bluetooth off"]),
    ("đóng zalo với word đi", ["close zalo", "close winword"]),
    ("tắt bluetooth và mic", ["bluetooth off", "mic mute on"]),
    ("đóng zalo rồi tạm dừng nhạc", ["close zalo", "pause"]),
])
def test_every_part_is_done(pc, text, did):
    assert say(text)
    assert pc.did == did


def test_every_part_is_told(pc):
    reply = say("tạm dừng nhạc, giảm độ sáng còn 30 với chụp màn hình gửi tôi")
    assert "Đang dừng" in reply and "30%" in reply and "Màn hình lúc" in reply
    assert reply.files


@pytest.mark.parametrize("text", [
    "tạm dừng nhạc rồi viết cho tôi một bài thơ về mưa", "tắt nhạc và tóm tắt tin AI hôm nay", "tăng âm lượng rồi soạn mail xin nghỉ phép",
    "mở youtube rồi dịch câu này sang tiếng anh", "giảm độ sáng còn 30 rồi tính giúp tôi 15% của 200"])
def test_a_part_nobody_here_knows_leaves_the_whole_to_the_chat(pc, text):
    assert say(text) is None
    assert pc.did == []


@pytest.mark.parametrize("text", ["mở nhạc Sơn Tùng và Đen Vâu", "chia đôi zalo và word"])
def test_one_wish_with_and_in_it_stays_one(pc, text):
    assert say(text)
    assert not any("làm được" in d for d in pc.did) and len([d for d in pc.did if d.startswith("play")]) <= 1


# ------------------------------------------------------------------ closing everything
def test_close_all_but_one(pc):
    reply = say("đóng hết mấy cái đang mở trừ word")
    assert {w.program for w in pc.shown} == {"winword", "chrome"} and [w.title for w in pc.shown if w.program == "chrome"] == ["Agent Hub"]
    assert "zalo" in reply.lower() and "giữ" in reply.lower()


@pytest.mark.parametrize("text, left", [("tắt hết ứng dụng đi", {"Agent Hub"}), ("đóng tất cả cửa sổ trừ zalo với word", {"Agent Hub", "Zalo", "bài.docx - Word"})])
def test_close_all(pc, text, left):
    assert say(text)
    assert {w.title for w in pc.shown} == left


def test_close_all_but_a_name_that_is_not_open_asks(pc):
    reply = say("đóng hết trừ photoshop")
    assert "photoshop" in reply.lower() and not pc.did


@pytest.mark.parametrize("text", ["đóng hết issue cũ trên github", "tắt hết thông báo trừ tin nhắn", "đóng hết mấy cái đang mở chưa"])
def test_close_all_is_about_windows(pc, text):
    say(text)
    assert not any(d.startswith("close") for d in pc.did)


# ------------------------------------------------------------------ what waits
NOW = datetime(2026, 12, 24, 10, 0)


def waiting():
    return [i.command for i in reminders.store().list()]


def test_calling_off_the_shutdown_finds_the_sleep_that_waits(pc):
    say("30 phút nữa tắt video rồi cho máy ngủ")
    reply = say("à thôi khỏi tắt máy")
    assert waiting() == ["do|pause"]
    assert "ngủ" in reply and "Đã huỷ" in reply and "tạm dừng" in reply.lower()


def test_calling_off_a_shutdown_with_nothing_waiting(pc):
    say("à thôi khỏi tắt máy")
    assert pc.did == ["cancel shutdown"]


@pytest.mark.parametrize("text", ["huỷ hết nhắc nhở đi", "xoá tất cả lời nhắc", "huỷ hết nhắc nhở với hẹn giờ"])
def test_cancel_all(pc, text):
    say("8h tối nay nhắc tôi uống thuốc")
    say("9h tối nay nhắc tôi đổ rác")
    if "hẹn giờ" in text:
        say("30 phút nữa tắt máy")
    reply = say(text)
    assert waiting() == [] and "uống thuốc" in reply and "đổ rác" in reply
    back = [c for row in reply.buttons for _l, c in row]
    command, arg = quick.find(back[0])
    command.run(arg, CTX)
    assert len(waiting()) >= 2                                               # one tap brings them back


def test_cancel_all_reminders_leaves_the_timers(pc):
    say("8h tối nay nhắc tôi uống thuốc")
    say("30 phút nữa tắt máy")
    assert "tắt máy" in say("huỷ hết nhắc nhở đi")
    assert waiting() == ["do|shutdown"]


@pytest.mark.parametrize("text, at, what", [
    ("nhắc tôi đi họp trước 30 phút, họp lúc 3h chiều mai", "2026-12-25T14:30:00", "họp"),
    ("nhắc tôi trước 30 phút khi họp lúc 15h", "2026-12-24T14:30:00", "họp (lúc 15:00, còn 30 phút)"),
    ("mai 9h họp nhóm, nhắc tôi trước 15 phút", "2026-12-25T08:45:00", "họp nhóm"),
    ("nhắc tôi trước 1 tiếng, 8h tối nay đi đám cưới", "2026-12-24T19:00:00", "đi đám cưới")])
def test_remind_before(text, at, what):
    kind, rule, said = reminders.parse(text, NOW)
    assert (kind, rule) == ("remind", {"kind": "at", "at": at}) and what in said


def test_remind_before_when_it_is_too_late():
    assert reminders.parse("10h15 sáng nay họp, nhắc tôi trước 30 phút", NOW) is None


def test_no_help_page_for_a_missing_time(pc):
    assert len(reminders.remind_command("uống thuốc", CTX)) < 160
    assert len(reminders.remind_command("", CTX)) < 160


@pytest.mark.parametrize("text", ["30 giây sau dịch câu này sang tiếng anh rồi gửi", "mở bài dịch câu này sang tiếng anh", "giảm độ sáng rồi mở youtube"])
def test_words_that_only_look_like_a_time(text):
    found = reminders.find_time(text, NOW)
    assert found is None or found[0]["at"].startswith("2026-12-24T10:00:30")


@pytest.mark.parametrize("text, at", [("8h sang mai nhắc tôi họp", "2026-12-25T08:00:00"), ("nhắc tôi sang mai gọi mẹ", "2026-12-25T08:00:00"), ("sáng mai nhắc tôi gọi mẹ", "2026-12-25T08:00:00")])
def test_a_morning_is_still_a_time(text, at):
    assert reminders.parse(text, NOW)[1]["at"] == at


@pytest.mark.parametrize("text, wish", [("Tăng thêm 10 điểm âm lượng", ("up", -10)), ("giảm âm lượng 20 điểm", ("down", -20)), ("âm lượng lên 60 điểm", ("set", 60))])
def test_volume_in_points(text, wish):
    assert understand.volume(text) == wish
