"""Where everyday sentences go, with every act replaced by its name. conftest stops anything that would touch the computer."""
import pytest
from hub import quick, supervisor, windows
from hub.registry import AGENTS
from hub.windows import Window

CTX = quick.Context("telegram", 5, 5)
APPS = [{"name": n, "id": n} for n in ("Word", "Zalo", "Google Chrome", "Calculator")]


@pytest.fixture(autouse=True)
def names(monkeypatch):
    shown = [Window(1, "Zalo", 1, "zalo"), Window(2, "Tin - Google Chrome", 2, "chrome")]
    for name, value in {"supported": True, "locked": False, "front": 1, "open_windows": shown}.items():
        monkeypatch.setattr(windows, name, lambda value=value: value)
    monkeypatch.setattr("hub.chrome.available", lambda: True)
    monkeypatch.setattr("hub.desktop.installed_apps", lambda **_k: APPS)
    monkeypatch.setenv("HUB_PLACE", "Hà Nội")

    def stub(path, label):
        def named(*args, **_kw):
            said = [str(a) for a in args if isinstance(a, (str, int))]
            return " ".join([label, *said]).strip()
        monkeypatch.setattr(path, named)
    for path, label in {"hub.pc.do": "pc", "hub.pc.cancel_shutdown": "huỷ tắt máy", "hub.status.status_command": "status", "hub.window_control.close_command": "close",
                        "hub.window_control.show_command": "show", "hub.desktop.app_command": "app", "hub.desktop.open_folder": "folder",
                        "hub.desktop.screen_command": "screen", "hub.opener.play_youtube": "youtube", "hub.opener.open_in_front": "site",
                        "hub.opener.media": "media", "hub.playing.act": "window", "hub.find_files.find_command": "find",
                        "hub.brief.weather_command": "weather"}.items():
        stub(path, label)
    monkeypatch.setattr("hub.desktop.open_folder", lambda name, *_a: f"folder {name}" if "thu muc" in name or "explorer" in name else None)


def where(text):
    """The quick command that answers, "/command" it is turned into, or "→ agent" for the models."""
    return quick.natural(text, CTX) or quick.as_command(text, CTX) or f"→ {supervisor.keyword_route(text, [a.name for a in AGENTS]) or 'chat'}"


@pytest.mark.parametrize("text, goes", [
    ("mở youtube lên cho tôi", "youtube"),
    ("mở youtube hoạt hình rồi chiếu lên màn hình", "youtube hoạt hình"),
    ("mo youtube hoat hinh roi chieu len man hinh", "youtube hoat hinh"),
    ("mở youtube chiếu phim doraemon", "youtube"),
    ("phát nhạc không lời", "youtube nhạc không lời"),
    ("mở chrome bật youtube", "youtube"), ("mở chrome rồi mở youtube", "youtube"), ("Mở chrome, vào youtube", "youtube"), ("mở youtube trên chrome", "youtube"),
    ("bật chrome lên rồi bật youtube bài hẹn lần sau", "youtube bài hẹn lần sau"), ("mở phim dragon ball trên chrome", "youtube phim dragon ball"),
    ("mở chrome mở facebook", "site"), ("đóng youtube trên chrome", "window close"), ("vào youtube", "youtube"),
    ("mở chrome", "app"), ("mở trình duyệt chrome", "app"), ("mở zalo", "app"), ("mở facebook", "site"),
    ("mở file explorer", "folder"), ("mở thư mục downloads", "folder"),
    ("tắt chrome", "close chrome"), ("tắt trình duyệt hiện tại", "close"), ("tắt cái đang mở trên màn hình", "close hiện tại"),
    ("tua tới 2 phút", "window forward"), ("full màn hình", "window full"),
    ("tăng âm lượng", "media volume_up"), ("to lên", "media volume_up"), ("tắt tiếng", "media mute"),
    ("video tiếp theo", "media next"), ("bài kế", "media next"), ("kế tiếp", "media next"), ("tạm dừng", "media pause"),
    ("khoá máy", "pc lock"), ("tắt màn hình", "pc lock"), ("tắt máy", "pc shutdown"), ("cho máy ngủ", "pc sleep"), ("huỷ tắt máy", "huỷ tắt máy"),
    ("tắt máy sau 30 phút", "⏳"), ("nhắc tôi 5 giờ chiều đón con", "⏰"), ("đặt báo thức 6h sáng mai", "⏰"),
    ("bây giờ mấy giờ", "🕐"), ("hôm nay thứ mấy", "🕐"),
    ("thời tiết đà lạt", "weather da lat"), ("thời tiết ở huế ngày mai", "weather hue"),
    ("ăn sáng 35k", "💸"), ("gửi tôi file báo cáo mới nhất", "find"), ("chụp màn hình", "screen"),
    ("màn hình đang có gì", "/look"), ("xem giúp tôi màn hình đang báo lỗi gì", "/look"),
    ("máy còn pin không", "status"), ("pin còn bao nhiêu", "status"), ("đang mở những ứng dụng gì", "status"),
    ("máy có đang mở không", "status"), ("zalo có đang chạy không", "status zalo"),
    ("máy tính đang chạy pmt studio để render bạn thấy không", "status pmt studio"),
    ("giá vàng hôm nay", "→ research"), ("tin tức hôm nay", "→ research"),
])
def test_goes(text, goes):
    assert where(text).startswith(goes), where(text)


@pytest.mark.parametrize("text", ["kể chuyện cười", "tiếp tục", "chưa được", "vẫn không được", "sai rồi", "cảm ơn", "dịch sang tiếng anh: tôi đói",
                                  "bật cái gì cho bé xem đi", "đóng tất cả ứng dụng", "khởi động lại máy", "âm lượng là gì",
                                  "thời tiết là gì", "tắt cái đó đi"])
def test_left_to_chat(text):
    assert where(text) == "→ chat"
