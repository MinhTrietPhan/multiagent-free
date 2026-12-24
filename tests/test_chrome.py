"""YouTube in the user's own Chrome: the same tab for the next video, keys only into that tab. A fake screen only."""
import pytest
from hub import chrome, opener, playing, quick, windows
from hub.windows import Window

URL = "https://www.youtube.com/watch?v="
A, B = URL + "aaaaaaaaaaa", URL + "bbbbbbbbbbb"
TITLES = {A: "Video A", B: "Video B", "https://www.youtube.com": ""}


class Screen:
    """Chrome windows, the keyboard, and what plays."""

    def __init__(self):
        self.titles, self.front, self.full, self.playing = {7: "Thư - Gmail - Google Chrome"}, 7, False, False
        self.launched, self.typed, self.keys, self.locked, self.autoplay = [], "", [], False, True

    def list(self):
        return [Window(h, t, 1, "chrome") for h, t in sorted(self.titles.items(), key=lambda x: x[0] != self.front)]

    def load(self, handle, url):
        title = TITLES[url]
        self.titles[handle] = (f"{title} - " if title else "") + "YouTube - Google Chrome"
        self.playing, self.full = bool(title) and self.autoplay, False

    def launch(self, url):
        self.launched.append(url)
        self.load(7, url)

    def show(self, handle, maximize=False):
        if not self.locked:
            self.front = handle
        return not self.locked

    def press(self, handle, *keys):
        if self.locked or self.front != handle:
            return False
        self.keys.append("+".join(keys))
        if keys == ("enter",):
            self.load(handle, self.typed)
        elif keys == ("f",):
            self.full = not self.full
        elif keys == ("esc",):
            self.full = False
        elif keys == ("shift", "n"):
            self.titles[handle] = "Video kế - YouTube - Google Chrome"
        elif keys == ("k",):
            self.playing = True
        elif keys == ("ctrl", "w"):
            self.titles[handle] = "Thư - Gmail - Google Chrome"
        return True

    def write(self, handle, text):
        self.typed = text
        return self.front == handle and not self.locked

    def media(self, action="", seconds=0):
        self.playing = {"pause": False, "play": self.playing or self.autoplay, "toggle": not self.playing}.get(action, self.playing)
        title = chrome.page_title(self.list()[0]) or ""
        return {"title": title, "playing": self.playing, "time": 5, "length": 180} if self.playing or title else {}


@pytest.fixture
def screen(monkeypatch):
    fake = Screen()
    monkeypatch.setattr(chrome, "available", lambda: True)
    monkeypatch.setattr(chrome, "_launch", fake.launch)
    monkeypatch.setattr(chrome, "_media", fake.media)
    monkeypatch.setattr(chrome, "LOAD_SECONDS", 0.6)
    monkeypatch.setattr(chrome, "PLAY_SECONDS", 0.3)
    monkeypatch.setattr(opener, "_display_problem", lambda: "")
    for name, value in {"supported": lambda: True, "locked": lambda: fake.locked, "open_windows": fake.list, "front": lambda: fake.front, "show": fake.show,
                        "press": fake.press, "write": fake.write, "covers_screen": lambda _h: fake.full}.items():
        monkeypatch.setattr(windows, name, value)
    return fake


def test_titles():
    def title(text, program="chrome"):
        return chrome.page_title(Window(1, text, 1, program))
    assert title("YouTube - Google Chrome") == "YouTube" and title("(3) Bà ơi bà - YouTube - Google Chrome") == "Bà ơi bà"
    assert title("A - B - YouTube - Google Chrome – Triết") == "A - B"
    assert title("youtube - Tìm trên Google - Google Chrome") is None and title("YouTube - Wikipedia - Google Chrome") is None
    assert title("Bà ơi bà - YouTube", "msedge") is None


def test_opens_in_the_users_chrome_then_reuses_that_tab(screen):
    first = playing.open_video(A)
    assert screen.launched == [A] and "Đang phát toàn màn hình: «Video A»" in first and first.ok
    second = playing.open_video(B)
    assert screen.launched == [A] and screen.typed == B and "Đang phát toàn màn hình: «Video B»" in second
    assert "Video A" in playing.act("prev")


def test_the_same_video_is_only_shown(screen):
    playing.open_video(A)
    screen.front, screen.keys[:] = 0, []
    assert "Video A" in playing.open_video(A) and screen.front == 7
    assert screen.launched == [A] and screen.typed == "" and screen.full


def test_the_users_own_youtube_tab_is_never_replaced(screen):
    screen.load(7, B)
    playing.open_video(A)
    assert screen.launched == [A] and screen.typed == ""


def test_nothing_is_typed_when_chrome_is_not_in_front(screen):
    playing.open_video(A)
    screen.locked, screen.front, screen.keys[:] = True, 0, []
    reply = playing.open_video(B)
    assert screen.launched == [A, B] and screen.keys == [] and screen.typed == "" and "khoá màn hình" in reply and not reply.ok
    assert "không trả lời" in playing.safe(playing.act, "close")


def test_a_video_that_does_not_start_gets_the_play_key(screen):
    screen.autoplay = False
    assert "Đang phát" in playing.open_video(A, full=False) and "k" in screen.keys and not screen.full


def test_full_screen_waits_until_the_page_knows_its_keys(screen, monkeypatch):
    real, tries = screen.press, []

    def press(handle, *keys):
        if keys == ("f",) and len(tries) < 2:
            tries.append(1)
            return True
        return real(handle, *keys)
    monkeypatch.setattr(windows, "press", press)
    assert "toàn màn hình" in playing.open_video(A) and len(tries) == 2
    screen.full = False
    tries.clear()
    monkeypatch.setattr(chrome, "FULL_SECONDS", 0.1)
    assert not chrome.fullscreen(True)


def test_controls_and_close(screen):
    playing.open_video(A)
    assert "Đang dừng" in playing.act("pause") and "Đang phát" in playing.act("play")
    assert "Video kế" in playing.act("next")
    assert playing.act("volume_up") is None                      # the volume keys of the computer
    assert "toàn màn hình" not in playing.act("exit_full")
    assert playing.act("close") == "✖ Đã đóng YouTube." and not playing.is_open() and playing.act("close") is None


def test_open_youtube_by_sentence(screen):
    chat = quick.Context("telegram", 5, 5)
    assert quick.natural("mở chrome bật youtube", chat).startswith("🌐 Đã mở YouTube trên Chrome.")
    assert screen.launched == ["https://www.youtube.com"]


def test_search_results_are_not_a_video(screen):
    screen.titles[7] = "mèo - YouTube - Google Chrome"
    screen.playing = True
    assert not chrome._state(chrome.window(), {"title": "Bài khác", "playing": True}).video


def test_only_known_actions_reach_the_script():
    with pytest.raises(ValueError):
        chrome._media("'; Remove-Item x; '")


@pytest.mark.parametrize("text, left", [
    ("mở chrome bật youtube Đồ Rê Mí", "mở youtube Đồ Rê Mí"), ("mở youtube Đồ Rê Mí bằng chrome giúp tôi", "mở youtube Đồ Rê Mí giúp tôi"),
    ("mở chrome tìm video con mèo", "tìm video con mèo"),
    ("mở chrome", "mở chrome"), ("tắt chrome", "tắt chrome"), ("chrome bị lỗi youtube", "chrome bị lỗi youtube"), ("mở chrome tìm giá vàng", "mở chrome tìm giá vàng"),
    ("lỗi css trên chrome", "lỗi css trên chrome"), ("mở youtube trên chrome được không?", "mở youtube trên chrome được không?")])
def test_browser_words(text, left):
    assert opener.without_browser(text) == left


def test_the_named_profile_is_used(monkeypatch, tmp_path):
    folder = tmp_path / "Google" / "Chrome" / "User Data"
    folder.mkdir(parents=True)
    (folder / "Local State").write_text('{"profile": {"info_cache": {"Default": {"name": "Nhà"}, "Profile 17": {"name": "WORKING"}}}}', encoding="utf-8")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(chrome, "browser_path", lambda: "chrome.exe")
    started = []
    for name in ("working", "Profile 17", "không có", ""):
        monkeypatch.setenv("HUB_CHROME_PROFILE", name)
        chrome._launch(A, popen=lambda argv, **_k: started.append(argv[1:]))
    assert started == [["--profile-directory=Profile 17", A]] * 2 + [[A]] * 2


def test_speed_and_subtitles_are_youtubes_own_keys(screen, monkeypatch):
    from hub import tv_words
    playing.open_video(A)
    screen.keys[:] = []
    assert "1.5x" in tv_words.do("speed", 150)
    assert screen.keys == ["shift+,"] * 7 + ["shift+."] * 5
    screen.keys[:] = []
    assert "phụ đề" in tv_words.do("subs_on") and screen.keys == ["c"]
    asked = []
    monkeypatch.setattr(chrome, "_media", lambda action="", seconds=0: asked.append((action, seconds)) or screen.media(action, seconds))
    tv_words.do("at", 120)
    assert ("at", 120) in asked


def test_no_key_goes_to_another_window(screen):
    from hub import tv_words
    playing.open_video(A)
    screen.locked, screen.front, screen.keys[:] = True, 0, []
    assert "❌" in playing.safe(tv_words.do, "speed", 150) and not screen.keys
