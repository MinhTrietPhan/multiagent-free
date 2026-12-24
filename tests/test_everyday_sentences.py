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
    for path, label in {"hub.pc.do": "pc", "hub.pc.cancel_shutdown": "huỷ tắt máy", "hub.status.status_command": "status", "hub.status.one_number": "status", "hub.window_control.close_command": "close",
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
    ("gửi tôi file báo cáo mới nhất", "find"), ("chụp màn hình", "screen"),
    ("màn hình đang có gì", "/look"), ("xem giúp tôi màn hình đang báo lỗi gì", "/look"),
    ("máy còn pin không", "status"), ("pin còn bao nhiêu", "status"), ("đang mở những ứng dụng gì", "status"),
    ("máy có đang mở không", "status"), ("zalo có đang chạy không", "status zalo"),
    ("máy tính đang chạy pmt studio để render bạn thấy không", "status pmt studio"),
    ("giá vàng hôm nay", "→ research"), ("tin tức hôm nay", "→ research"),
])
def test_goes(text, goes):
    assert where(text).startswith(goes), where(text)


@pytest.mark.parametrize("text", ["kể chuyện cười", "tiếp tục", "chưa được", "vẫn không được", "sai rồi", "cảm ơn", "dịch sang tiếng anh: tôi đói",
                                  "bật cái gì cho bé xem đi", "đóng tất cả ứng dụng", "âm lượng là gì",
                                  "thời tiết là gì", "tắt cái đó đi"])
def test_left_to_chat(text):
    assert where(text) == "→ chat"


@pytest.mark.parametrize("text", [
    "đóng zalo chưa", "đóng zalo rồi", "đóng zalo hả", "dong zalo chua", "thoát zalo hay để vậy", "tắt chrome rồi mà", "đóng chrome chưa vậy",
    "đừng đóng zalo", "không đóng zalo", "đừng full màn hình", "dung full man hinh", "không cần toàn màn hình", "đừng dừng nhạc", "không tắt tiếng", "không tăng âm lượng",
    "không mở youtube nữa", "đừng phát nhạc", "bỏ qua lỗi này", "bỏ qua bước này đi", "chuyển tiếp email", "chuyển bài này sang tiếng Anh",
    "tăng tiếng anh", "giảm tiếng ồn", "tắt máy à", "tắt máy hả", "tắt máy chưa", "30 phút nữa tắt video thì sao",
    "mở youtube làm gì", "cho bé xem hoạt hình ít thôi",
])
def test_questions_statements_and_refusals_do_nothing(text):
    assert where(text).startswith("→"), where(text)


def test_talk_about_a_course_is_no_player_command():
    assert where("qua bài tiếp theo của khoá học python").startswith("→")


@pytest.mark.parametrize("text, goes", [
    ("đóng zalo", "close zalo"), ("đóng zalo đi ạ", "close zalo"), ("tắt máy ạ", "pc shutdown"), ("tắt máy a", "pc shutdown"),
    ("bỏ qua", "media next"), ("bỏ qua đi", "media next"), ("bỏ qua bài này", "media next"), ("chuyển tiếp", "media next"), ("next", "media next"),
    ("chuyển bài này đi", "media next"), ("dừng nhạc", "media pause"), ("dung nhac", "media pause"), ("tắt tiếng đi ạ", "media mute"),
    ("cho tắt tiếng đi", "media mute"), ("cho dừng nhạc đi", "media pause"), ("cho full màn hình đi", "window full"), ("dung phat nhac", "media pause"), ("dừng phát nhạc", "media pause"),
    ("thoát full màn hình", "window exit_full"), ("chưa thấy youtube hiện lên", "window show"), ("đừng tắt máy", "huỷ tắt máy"),
])
def test_the_commands_themselves_still_work(text, goes):
    assert where(text).startswith(goes), where(text)


@pytest.mark.parametrize("text, title", [
    ("mở bài Đừng làm trái tim anh đau", "Đừng làm trái tim anh đau"), ("mở nhạc đừng xa em nhé anh", "đừng xa em nhé anh"),
    ("phát bài hát Em đã yêu chưa", "Em đã yêu chưa"), ("bật nhạc Không cần thêm một ai nữa", "Không cần thêm một ai nữa"),
    ("mở youtube bài Chưa từng yêu ai", "Chưa từng yêu ai"),
])
def test_a_title_may_sound_like_a_refusal_or_a_question(text, title):
    said = where(text)
    assert said.startswith("youtube") and title in said


@pytest.mark.parametrize("text", ["mở youtube rồi", "mở nhạc chưa", "mở nhạc rồi mà", "phát nhạc chưa vậy", "đừng mở bài Em của ngày hôm qua"])
def test_but_the_act_itself_may_be_asked_about(text):
    assert where(text).startswith("→"), where(text)
