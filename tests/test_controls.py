"""The computer by a sentence (hub.controls): understood as a whole or not at all, and done to a pretend computer."""
import pytest

from hub import act, controls, quick, reminders
from hub.evals.fake_pc import FakePC


@pytest.fixture
def pc(monkeypatch, tmp_path):
    (tmp_path / "Downloads").mkdir()
    return FakePC(playing="nhạc nhẹ", windows=(("winword", "bài.docx - Word"), ("notepad", "ghi chú - Notepad"))).install(tmp_path, monkeypatch.setattr)


def say(text, interface="telegram", **extra):
    return quick.natural(text, quick.Context(interface, 1, 1, extra=extra))


@pytest.mark.parametrize("text,did", [
    ("tăng độ sáng màn hình", "brightness 80"), ("giảm độ sáng xuống 30%", "brightness 30"), ("độ sáng 45", "brightness 45"), ("giảm độ sáng 10%", "brightness 50"),
    ("màn hình chói quá", "brightness 40"), ("độ sáng tối đa đi", "brightness 100"), ("giảm độ sáng một chút", "brightness 50"),
    ("tắt mic", "mic mute on"), ("bật micro lên giúp tôi", "mic mute off"),
    ("giảm tiếng chrome", "sound chrome 75"), ("tắt tiếng chrome", "sound chrome 100 off"), ("tiếng chrome 30%", "sound chrome 30"), ("chỉnh âm lượng của chrome xuống 20", "sound chrome 20"),
    ("chuyển sang chế độ tối", "dark True"), ("bật bluetooth", "bluetooth on"), ("tắt bluetooth đi", "bluetooth off"),
    ("đừng cho máy ngủ", "awake 7200"), ("giữ máy thức trong 3 tiếng", "awake 10800"), ("mở cài đặt wifi", "settings network-wifi"),
    ("thu nhỏ hết cửa sổ", "desktop False"), ("mở lại hết cửa sổ lên", "desktop True"), ("quay màn hình 10 giây", "record 10"),
    ("nhấn phím enter", "press ['enter']"), ("nhấn ctrl+s", "press ['ctrl', 's']"), ("gõ vào máy: Chào bạn, hẹn 8h", "type Chào bạn, hẹn 8h"),
    ("copy vào máy: Mã đơn AB-12", "clip Mã đơn AB-12"), ("khởi động lại máy", "restart"), ("cho máy ngủ đông", "hibernate"),
])
def test_done(pc, text, did):
    assert say(text)
    assert pc.did == [did]


@pytest.mark.parametrize("text", [
    "giảm độ sáng của ảnh trong trang web", "đừng tắt mic", "tắt mic chưa", "đừng tắt bluetooth", "chế độ tối là gì", "copy file sang desktop", "phóng to chữ trên trang chủ",
    "tắt tiếng ồn trong video", "nhấn nút đăng nhập", "sao máy cứ khởi động lại hoài", "tăng tốc độ mạng lên 1Gbps cho công ty", "giảm giá chrome", "bật mic lên rồi hát"])
def test_not_ours(pc, text):
    assert controls.natural(text, quick.Context("telegram", 1, 1)) is None
    assert pc.did == []


def test_a_project_has_its_own_dark_mode(pc):
    assert controls.natural("chuyển sang giao diện tối", quick.Context("web", extra={"bound": "x"})) is None
    assert controls.natural("chuyển windows sang giao diện tối", quick.Context("web", extra={"bound": "x"})) and pc.did == ["dark True"]


def test_the_sound_of_one_program_is_not_the_video(pc, monkeypatch):
    assert "không phát tiếng" in say("tắt tiếng word") and pc.did == []
    monkeypatch.setattr("hub.desktop.installed_apps", lambda refresh=False: [{"name": "Zalo", "id": "z"}])
    assert "không mở" in say("tắt tiếng zalo") and pc.did == []
    say("tắt tiếng")
    assert pc.did == ["mute"]


def test_windows_are_placed(pc):
    shown = {w.program: w.handle for w in pc.shown}
    assert "Trái" in say("chia đôi màn hình word và notepad")
    assert [d for d in pc.did if d.startswith("place")] == [f"place {shown['notepad']} right", f"place {shown['winword']} left"]
    pc.did.clear()
    assert "màn hình kia" in say("đưa word sang màn hình kia") and pc.did == [f"place {shown['winword']} other"]
    assert controls.natural("phóng to ảnh", quick.Context("telegram", 1, 1)) is None


def test_the_window_in_front_of_somebody_who_types_there(pc):
    assert "nói tên ứng dụng" in say("phóng to cửa sổ này", "web") and pc.did == []
    assert controls.natural("nhấn phím enter", quick.Context("web")) is None
    assert "Telegram" in controls.key_command("enter", quick.Context("cli"))


def test_what_cannot_be_undone_asks_first(pc):
    reply = say("dọn thùng rác")
    assert "KHÔNG lấy lại" in reply and pc.did == []
    command = reply.buttons[0][0][1]
    assert quick.is_serious(command)
    found, arg = quick.find(command)
    assert "Đã dọn" in found.run(arg, quick.Context("telegram", 1, 1)) and pc.did == ["empty bin"]
    pc.did.clear()
    reply = say("tắt hẳn word đang bị treo")
    assert "CHƯA LƯU" in reply and pc.did == [] and quick.is_serious(reply.buttons[0][0][1])
    found, arg = quick.find(reply.buttons[0][0][1])
    assert "Đã tắt hẳn" in found.run(arg, quick.Context("telegram", 1, 1)) and pc.did == ["kill winword"]


def test_never_ends_windows_itself(pc):
    assert "không tắt" in controls.kill_command("explorer ngay", quick.Context("telegram", 1, 1)) and pc.did == []


def test_no_keys_into_a_terminal(pc):
    pc._open("windowsterminal", "PowerShell")
    ctx = quick.Context("telegram", 1, 1)
    assert "không gõ" in controls.key_command("gõ format c:", ctx) and "không gõ" in controls.key_command("enter", ctx)
    pc._open("notepad", "ghi chú")
    assert "không bấm" in controls.key_command("win+r", ctx) and "Không biết" in controls.key_command("abcxyz", ctx)
    assert pc.did == []


def test_reads(pc):
    assert "192.168.1.9" in say("máy đang nối wifi nào") and "93 Mbps" in say("kiểm tra tốc độ mạng")
    assert "chrome: 41%" in say("cái gì đang ăn cpu") and "xin chào" in say("clipboard đang có gì")
    assert pc.did == []


def test_private_in_a_group_and_off_switch(pc, monkeypatch):
    assert quick.natural("clipboard đang có gì", quick.Context("telegram", -5, 1)) is None
    monkeypatch.setenv("HUB_PC", "0")
    assert controls.natural("tắt mic", quick.Context("telegram", 1, 1)) is None and "đang tắt" in controls.set_command("mic tắt", None)


@pytest.mark.parametrize("arg", ["độ sáng 50", "mic tắt", "mic bật", "giao diện tối", "bluetooth tắt", "không ngủ 2h", "ngủ bình thường", "tiếng chrome 30", "cài đặt wifi", "giảm độ sáng"])
def test_what_the_help_shows_works(pc, arg):
    assert not controls.set_command(arg, quick.Context()).startswith("Dùng") and pc.did


def test_a_failure_is_said(pc, monkeypatch):
    def broken(*_a):
        raise controls.MachineError("màn hình không nhận lệnh")
    monkeypatch.setattr("hub.machine.set_brightness", broken)
    reply = say("độ sáng 40")
    assert "Chưa làm được" in reply and not reply.ok


def test_the_model_only_does_what_was_spoken_of(pc):
    assert act.problem("/set mic tắt", "giá vàng hôm nay") == ("cần bạn bấm xác nhận", True)
    assert act.problem("/set mic tắt", "tắt cái mic dùm") == ("", False)
    assert act.problem("/may khởi động lại", "máy chậm quá")[1] and act.problem("/may khởi động lại", "khởi động lại máy đi") == ("", False)
    assert act.problem("/clip", "copy cái đó", look=True)[0]                              # never read by the model


def test_restart_can_wait_and_be_cancelled(pc):
    assert reminders.parse("30 phút nữa khởi động lại máy")[::2] == ("do", "restart")
    assert say("khởi động lại máy").buttons[0][0] == ("Huỷ khởi động lại", "/remind huytatmay")


def test_nothing_real_is_reachable_from_tests():
    from hub import machine
    with pytest.raises(Exception, match="for real"):
        machine.act("anything")


def test_two_screens_keep_their_difference(pc, monkeypatch):
    asked = []
    monkeypatch.setattr("hub.machine.brightness", lambda: [80, 40])
    monkeypatch.setattr("hub.machine.set_brightness", lambda n, by=False: asked.append((n, by)))
    reply = say("giảm độ sáng")
    assert asked == [(-20, True)] and "80%, 40%" in reply and len(reply.buttons[0]) == 2
    say("độ sáng 50")
    assert asked[-1] == (50, False)
