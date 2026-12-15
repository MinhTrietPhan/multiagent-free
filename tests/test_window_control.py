"""Raising and closing windows, with a made-up desktop."""
import pytest
from hub import act, quick, window_control, windows
from hub.windows import Window

CTX = quick.Context("telegram", 5, 5)


@pytest.fixture
def desk(monkeypatch):
    shown = [Window(1, "Zalo", 1, "zalo"), Window(2, "Tin tức - Google Chrome", 2, "chrome"), Window(3, "Báo cáo - Word", 3, "winword"),
             Window(4, "Steam", 4, "steam"), Window(5, "Một trang về zalo - Edge", 5, "msedge")]
    stubborn = set()
    monkeypatch.setattr(window_control, "WAIT", 0.3)
    monkeypatch.setattr(windows, "supported", lambda: True)
    monkeypatch.setattr(windows, "locked", lambda: False)
    monkeypatch.setattr(windows, "open_windows", lambda: list(shown))
    monkeypatch.setattr(windows, "front", lambda: shown[0].handle)

    def show(handle):
        shown.sort(key=lambda w: w.handle != handle)
        return True

    def close(handle):
        shown[:] = [w for w in shown if w.handle != handle or handle in stubborn]
    monkeypatch.setattr(windows, "show", show)
    monkeypatch.setattr(windows, "close", close)
    show.shown, show.stubborn = shown, stubborn
    return show


@pytest.mark.parametrize("text, gone", [("Tắt trình duyệt hiện tại", 2), ("Tắt cái đang mở trên màn hình", 1), ("đóng word giúp tôi", 3),
                                        ("đóng cửa sổ hiện tại", 1), ("tắt zalo đi", 1), ("đóng google chrome", 2), ("thoát steam", 4)])
def test_closing(desk, text, gone):
    reply = window_control.natural(text, CTX)
    assert reply.startswith("✖ Đã đóng") and gone not in [w.handle for w in desk.shown] and len(desk.shown) == 4


@pytest.mark.parametrize("text", ["tắt màn hình", "tắt máy", "tắt tiếng", "tắt âm", "tắt video", "tắt team", "đóng issue 5", "tắt cái đó đi", "tắt thông báo",
                                  "tắt youtube", "thoát toàn màn hình", "đóng băng tin tức", "chuyển sang video tiếp theo", "chuyển sang tiếng Anh", "đóng hàm main"])
def test_other_sentences_close_nothing(desk, text):
    assert window_control.natural(text, CTX) is None and len(desk.shown) == 5


def test_show(desk):
    assert "đang ở trên màn hình" in window_control.natural("đưa word lên màn hình", CTX) and desk.shown[0].handle == 3
    assert "đang ở trên màn hình" in window_control.natural("chuyển sang steam", CTX) and desk.shown[0].handle == 4
    assert "/app obs" in window_control.show_command("obs", CTX)


def test_a_window_that_asks_to_save_is_not_called_closed(desk):
    desk.stubborn.add(3)
    reply = window_control.close_command("word", CTX)
    assert "vẫn còn" in reply and not reply.ok


def test_several_windows_are_a_choice_and_the_terminal_stays(desk):
    desk.shown.append(Window(9, "Mail - Google Chrome", 2, "chrome"))
    reply = window_control.close_command("chrome", CTX)
    assert [row[0][1] for row in reply.buttons] == ["/close id:2", "/close id:9"] and len(desk.shown) == 6
    assert "Đã đóng" in window_control.close_command("id:9", CTX)
    assert not window_control.close_command("hiện tại", quick.Context("cli")).ok and len(desk.shown) == 5


def test_chat_may_close_only_when_asked():
    assert act.problem("/close chrome", "máy chậm quá") == ("cần bạn bấm xác nhận", True)
    assert act.problem("/close chrome", "tắt nó đi") == ("", False)


@pytest.mark.parametrize("text, claim", [("Trình duyệt đã được đóng rồi nhé. Bạn có cần tôi hỗ trợ gì khác không?", True), ("Đã tắt YouTube cho bạn.", True),
                                         ("File đã được mở bằng `open()`.", False), ("Chrome là trình duyệt của Google.", False)])
def test_claims_without_a_subject(text, claim):
    assert act.claims(text) is claim
