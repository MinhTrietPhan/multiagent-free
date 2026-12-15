"""The YouTube window: one window for every video, replies that say what is really on the screen. A fake browser only."""
import json

import pytest
from hub import opener, pc, player, playing, quick, windows

CHAT = quick.Context("telegram", 5, 5)
IDS = ["aaaaaaaaaaa", "bbbbbbbbbbb", "ccccccccccc"]


def results(_query):
    items = [{"videoRenderer": {"videoId": i, "title": {"runs": [{"text": f"Video {n}"}]}, "ownerText": {"runs": [{"text": "Kênh"}]},
                                "lengthText": {"simpleText": "3:00"}}} for n, i in enumerate(IDS, 1)]
    return f"<script>var ytInitialData = {json.dumps({'contents': items})};</script>"


class Window:
    """The player module as the rest of the hub sees it."""

    def __init__(self):
        self.now, self.opened, self.windows, self.front = None, [], 0, True
        self.error = ""

    def page(self):
        return {"id": 1} if self.now else None

    def state(self):
        if self.now:
            self.now.in_front = self.front
        return self.now

    def open_page(self, url, full=False):
        self.windows += self.now is None
        self.opened.append(url)
        watch = "/watch" in url
        self.now = player.State(url=url, title="Video", paused=not watch or bool(self.error), time=1 if watch else 0, length=180 if watch else 0,
                                fullscreen=full and watch, video=watch, error=self.error)
        return self.state()

    def show(self):
        return self.front

    def fullscreen(self, on=True):
        self.now.fullscreen = on
        return True

    def control(self, action):
        if action in {"pause", "play"}:
            self.now.paused = action == "pause"
        elif action == "toggle":
            self.now.paused = not self.now.paused
        elif action == "mute":
            self.now.muted = not self.now.muted
        elif action == "up":
            self.now.volume = min(100, self.now.volume + 15)
        return self.state()

    def close(self):
        was, self.now = self.now, None
        return was is not None


@pytest.fixture
def tv(monkeypatch):
    fake = Window()
    monkeypatch.setenv("HUB_YOUTUBE_WINDOW", "1")
    monkeypatch.setattr(player, "available", lambda: True)
    monkeypatch.setattr(windows, "supported", lambda: True)
    monkeypatch.setattr(windows, "locked", lambda: False)
    monkeypatch.setattr(opener, "_display_problem", lambda: "")       # CI runs on a server without a screen
    monkeypatch.setattr(player, "_page", fake.page)
    for name in ("state", "open_page", "show", "fullscreen", "control", "close"):
        monkeypatch.setattr(player, name, getattr(fake, name))
    monkeypatch.setattr(opener, "press_media", lambda *_a: pytest.fail("a media key instead of the window"))
    return fake


def say(text):
    return opener.natural_reply(text, fetch=results, key="telegram:5")


def test_every_video_plays_in_the_same_window_full_screen(tv):
    reply = opener.natural_choice("tìm video hoạt hình", CHAT, fetch=results)
    assert "3 video" in reply and not tv.opened
    for number in ("chọn 2", "chọn 3", "chọn 3"):
        reply = opener.natural_choice(number, CHAT)
        assert "Đang phát toàn màn hình" in reply and reply.ok
    assert tv.windows == 1 and tv.opened[-1].endswith(IDS[2])
    assert ("📋 Chọn video khác", "/youtube khác") in reply.buttons[0]


@pytest.mark.parametrize("text", ["Màn hình chưa hiển thị video youtube hãy mở lại youtube full màn hình video", "full màn hình",
                                  "phóng to video", "Chưa thấy màn hình youtube", "đưa youtube lên màn hình", "mở lại youtube", "mở youtube lên"])
def test_asking_to_see_it_shows_what_plays_and_opens_nothing_new(tv, text):
    tv.open_page(f"https://www.youtube.com/watch?v={IDS[0]}")
    reply = say(text)
    assert "Đang phát" in reply and len(tv.opened) == 1
    assert tv.now.fullscreen is (playing.action_of(text) == "full")


def test_asking_to_see_it_after_the_window_was_closed_opens_the_last_video(tv):
    say("mở youtube Doraemon")
    tv.now = None
    assert "Đang phát toàn màn hình" in say("chưa thấy youtube đâu hết") and tv.opened[-1].endswith(IDS[0])


@pytest.mark.parametrize("text, full", [("mở youtube Doraemon full màn hình", True), ("bật nhạc thư giãn", False),
                                        ("bật nhạc thư giãn full màn hình", True), ("mở youtube Doraemon rồi chiếu lên màn hình hiện tại", True)])
def test_search_words_do_not_hold_the_screen_words(tv, monkeypatch, text, full):
    asked = []
    monkeypatch.setattr(opener, "search_youtube", lambda q, _f: asked.append(q) or [opener.Video(IDS[0], "Phim", "Kênh", "3:00")])
    say(text)
    assert tv.now.fullscreen is full and asked == ["nhạc thư giãn" if "nhạc" in text else "Doraemon"]


def test_open_youtube_on_the_screen_without_a_video(tv):
    assert "Đã mở YouTube trên màn hình" in say("mở youtube rồi chiếu lên màn hình hiện tại")
    assert tv.opened == [playing.HOME]
    reply = say("full màn hình")
    assert "chưa phát video nào" in reply and not reply.ok


def test_the_reply_does_not_claim_what_nobody_can_see(tv, monkeypatch):
    tv.front = False
    reply = say("mở youtube Doraemon")
    assert "chưa lên trước được" in reply and not reply.ok
    monkeypatch.setattr(windows, "locked", lambda: True)
    assert "khoá màn hình" in say("đưa youtube lên màn hình")
    tv.error = "Video không có sẵn"
    reply = say("mở youtube Doraemon")
    assert "không phát được" in reply and not reply.ok


def test_pause_is_exact_and_next_takes_the_list(tv):
    opener.list_youtube("hoạt hình", "telegram:5", fetch=results)
    opener.pick_youtube("1", "telegram:5")
    assert "Đang dừng" in say("tạm dừng") and "Đang dừng" in say("dừng video")          # twice: still paused
    assert "Đang phát" in say("tiếp tục phát")
    say("video tiếp theo")
    assert tv.opened[-1].endswith(IDS[1]) and tv.now.fullscreen
    assert "115" not in say("to tiếng lên") and tv.now.volume == 100
    assert "tắt tiếng" in say("tắt tiếng")
    assert quick.find("/media toggle")[0].run("toggle", CHAT).startswith("⏸")


def test_close_and_after_that_the_media_keys(tv, monkeypatch):
    tv.open_page(f"https://www.youtube.com/watch?v={IDS[0]}")
    assert "Đã đóng" in say("đóng youtube") and tv.now is None
    pressed = []
    monkeypatch.setattr(opener, "press_media", lambda action, times: pressed.append(action) or "")
    say("video tiếp theo")
    say("tắt youtube")
    assert pressed == ["next", "play_pause"]
    reply = opener.media("full")
    assert "Đang phát" in reply or "YouTube" in reply


def test_new_video_and_stop_the_old_one_is_one_step(tv):
    tv.open_page(f"https://www.youtube.com/watch?v={IDS[1]}")
    assert "Đang phát" in say("mở youtube Doraemon và tắt video hiện tại") and not tv.now.paused


def test_a_browser_that_fails_is_told(tv, monkeypatch):
    def broken(*_a, **_k):
        raise player.PlayerError("hỏng")
    monkeypatch.setattr(player, "open_page", broken)
    reply = say("mở youtube Doraemon")
    assert "không trả lời" in reply and "hỏng" in reply and not reply.ok


@pytest.mark.parametrize("text", ["khoá màn hình", "chụp màn hình", "sửa lỗi màn hình đen", "không thấy file video đâu", "viết code phóng to ảnh",
                                  "mở word full màn hình", "xem từ đầu đến cuối bài này", "mở youtube bài full house", "thêm nút full màn hình vào dự án"])
def test_other_sentences_are_not_about_the_window(text):
    assert playing.action_of(text) is None


def test_media_without_any_window_says_so():
    reply = opener.media("full")
    assert "Chưa thấy YouTube" in reply and not reply.ok


# --------------------------------------------------------------------------- the module itself
def test_the_window_gets_its_own_profile_and_no_secrets(monkeypatch):
    started = []
    monkeypatch.setenv("GOOGLE_API_KEY", "khong-dua-ra")
    monkeypatch.setattr(player, "browser_path", lambda: "chrome.exe")
    player._launch("https://www.youtube.com", popen=lambda argv, **kw: started.append((argv, kw)))
    argv, kw = started[0]
    assert f"--user-data-dir={player.profile()}" in argv and argv[-1] == "--app=https://www.youtube.com"
    assert "--remote-debugging-port=0" in argv and "GOOGLE_API_KEY" not in kw["env"]


def test_closed_window_is_none_and_the_switch_turns_it_off(monkeypatch):
    assert player._page() is None and player.state() is None and player.control("pause") is None and not player.close()
    assert not player.enabled()                                  # the user's own Chrome is the default
    monkeypatch.setenv("HUB_YOUTUBE_WINDOW", "1")
    assert player.enabled()


def test_wait_new_prefers_the_window_that_just_opened():
    old, new = windows.Window(1, "Chrome cũ", 1, "chrome"), windows.Window(2, "Tab mới", 1, "chrome")
    assert windows.wait_new({1}, lambda w: w.program == "chrome", 1, lambda: [old, new]) is new
    assert windows.wait_new({1}, lambda w: w.program == "chrome", 0.4, lambda: [old]) is old
    assert windows.wait_new(set(), lambda w: w.program == "word", 0.1, lambda: [old]) is None


def test_timer_still_pauses_with_the_system(monkeypatch):
    assert "tạm dừng" in pc.pause_media(shell=lambda _s: (0, "paused=1")).lower() or pc.os.name != "nt"


def test_childrens_songs_are_watched_and_go_on_means_the_paused_video(tv):
    assert playing.calm("nhạc thư giãn") and not playing.calm("Nhạc Thiếu Nhi Hoạt Hình Vui Nhộn")
    ask = lambda text: quick.natural(text, CHAT)                  # noqa: E731
    tv.open_page(f"https://www.youtube.com/watch?v={IDS[0]}")
    ask("tạm dừng")
    assert "Đang phát" in ask("tiếp tục")
    assert ask("tiếp tục") is None                               # nothing is paused: an agent is meant


def test_how_far_to_go(tv, monkeypatch):
    far = []
    monkeypatch.setattr(player, "control", lambda action, seconds=0: far.append((action, seconds)) or tv.state())
    tv.open_page(f"https://www.youtube.com/watch?v={IDS[0]}")
    say("tua tới 2 phút 30 giây")
    say("tua lại")
    assert far == [("forward", 150), ("back", 0)]
