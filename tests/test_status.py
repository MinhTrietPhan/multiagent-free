"""/status: what the computer is doing, against made-up windows and programs."""
import pytest
from hub import desktop, quick, status
from hub.windows import Window

CTX = quick.Context("telegram", 5, 5)
OPEN = [Window(1, "Dự án.pmt - PMT Studio", 7, "pmtstudio"), Window(2, "Zalo", 8, "zalo", minimized=True)]


def check(name, running=()):
    return status.status_command(name, CTX, listing=lambda: OPEN, running=lambda: list(running), measure=lambda: {"cpu": 12})


def test_one_program():
    assert check("pmt studio").startswith("✅") and "thu nhỏ" in check("zalo")
    assert "chạy ở nền" in check("obs", ["obs64"]) and check("photoshop").startswith("❌")
    assert "PMT Studio" in check("") and "CPU 12%" in check("")


@pytest.mark.parametrize("text, name", [("máy tính đang chạy pmt studio để render bạn thấy không", "pmt studio"), ("tình trạng máy", ""),
                                        ("máy còn bao nhiêu pin", ""), ("server đang chạy không", None), ("sửa lỗi ứng dụng", None)])
def test_sentences(monkeypatch, text, name):
    monkeypatch.setattr(status, "status_command", lambda arg, _ctx: f"<{arg}>")
    assert status.natural(text, CTX) == (None if name is None else f"<{name}>")


def test_looking_at_the_screen_only_when_asked():
    assert desktop.as_command("màn hình đang báo lỗi gì") == "/look màn hình đang báo lỗi gì"
    assert desktop.as_command("chụp màn hình") is None and desktop.as_command("làm màn hình đăng nhập") is None


def test_help_right_after_a_frozen_computer(monkeypatch):
    from hub import quick, status
    monkeypatch.setattr(status, "heaviest", lambda: [("chrome", 3.2), ("Code", 1.4)])
    monkeypatch.setattr(status, "numbers", lambda: {"cpu": 12, "ram": 48, "ram_total": 16.0})
    monkeypatch.setattr(status, "fixed_drives", lambda: [])
    ctx = quick.Context("telegram", 1, 1)
    assert status.natural("cứu", ctx) is None                       # nothing was said about the computer
    assert quick.natural("Máy tôi bị đơ rồi", ctx)
    reply = quick.natural("Cứu", ctx)
    assert "khởi động lại" in reply and reply.buttons[0][0][1] == "/kill chrome"
