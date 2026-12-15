"""/open, /youtube and "mở youtube …": open pages and play videos on the hub's computer, by code (0 requests)."""
import json
import sys

import pytest

from hub import opener, quick


@pytest.fixture(autouse=True)
def env(monkeypatch):
    for name in ("HUB_OPEN", "HUB_OPEN_SITES", "HUB_YOUTUBE_KIDS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(opener, "_display_problem", lambda: "" if opener.enabled() else "Mở trang đang tắt")
    monkeypatch.setattr(opener.webbrowser, "open", lambda *a, **k: pytest.fail("the real browser must not open"))


def results_page(*videos):
    items = [{"videoRenderer": {"videoId": vid, "title": {"runs": [{"text": title}]},
                                "ownerText": {"runs": [{"text": "Kênh A"}]}, "lengthText": {"simpleText": length}}}
             for vid, title, length in videos]
    data = {"contents": {"twoColumnSearchResultsRenderer": {"primaryContents": {"items": items}}}}
    return f"<script>var ytInitialData = {json.dumps(data)};</script>"


class Browser:
    def __init__(self):
        self.opened = []

    def __call__(self, url, new=0):
        self.opened.append(url)
        return True


@pytest.mark.parametrize("text, expected", [
    ("mở youtube", ("youtube", "")),
    ("Mở YouTube bài hát thiếu nhi giúp tôi", ("youtube", "bài hát thiếu nhi")),
    ("cho bé xem hoạt hình", ("youtube", "hoạt hình")),
    ("mở cho con xem phim hoạt hình Doraemon", ("youtube", "phim hoạt hình Doraemon")),
    ("bật nhạc thư giãn", ("youtube", "nhạc thư giãn")),
    ("phát bài hát Em yêu trường em trên youtube nhé", ("youtube", "bài hát Em yêu trường em")),
    ("mở gmail giúp tôi", ("site", "https://mail.google.com")),
    ("mở giúp tôi zalo", ("site", "https://chat.zalo.me")),
    ("Mở Facebook.", ("site", "https://www.facebook.com")),
])
def test_natural_sentences_that_open_something(text, expected):
    assert opener.parse_natural(text) == expected


@pytest.mark.parametrize("text", [
    "mở file src/app.py", "mở localhost:3000 xem lỗi", "mở youtube như thế nào", "bật wifi",
    "xem video này nói gì", "mở bài 2", "mở trang web của trường", "mở youtube?", "/youtube abc",
    "mở dự án agent-hub", "giải thích youtube là gì", "mở https://example.com",
])
def test_everything_else_stays_with_the_agents(text):
    assert opener.parse_natural(text) is None


def test_play_the_top_video():
    browser = Browser()
    page = results_page(("live0000000", "skip", ""), ("abcdefghijk", "Trời Nắng Trời Mưa", "3:12"))
    page = page.replace('"lengthText": {"simpleText": ""}', '"x": 1')           # a live stream has no length
    reply = opener.youtube_command("hoạt hình cho bé", opener=browser, fetch=lambda q: page)
    assert browser.opened == ["https://www.youtube.com/watch?v=abcdefghijk"]
    assert "▶️ Đang phát trên máy tính: «Trời Nắng Trời Mưa» (Kênh A · 3:12)" in reply


def test_no_result_opens_the_search_page():
    browser = Browser()
    reply = opener.youtube_command("xyz", opener=browser, fetch=lambda q: "<html>no data</html>")
    assert browser.opened == ["https://www.youtube.com/results?search_query=xyz"] and "chọn video" in reply

    def offline(q):
        raise OSError("no network")

    browser.opened.clear()
    assert "OSError" in opener.youtube_command("abc", opener=browser, fetch=offline)
    assert browser.opened[0].startswith("https://www.youtube.com/results")


def test_youtube_kids_for_children_when_enabled(monkeypatch):
    monkeypatch.setenv("HUB_YOUTUBE_KIDS", "1")
    browser = Browser()
    reply = opener.natural_reply("cho bé xem hoạt hình", opener=browser, fetch=lambda q: pytest.fail("no search"))
    assert browser.opened == ["https://www.youtubekids.com/search?q=ho%E1%BA%A1t+h%C3%ACnh"] and "YouTube Kids" in reply
    browser.opened.clear()
    opener.natural_reply("bật nhạc thư giãn", opener=browser, fetch=lambda q: results_page(("abcdefghijk", "t", "1:00")))
    assert browser.opened == ["https://www.youtube.com/watch?v=abcdefghijk"]           # not a child's request


def test_open_command_names_links_and_searches(monkeypatch):
    monkeypatch.setenv("HUB_OPEN_SITES", "Trường của bé=https://school.example.vn; bad=ftp://x")
    browser = Browser()
    assert "Đã mở YouTube" in opener.open_command("YouTube", opener=browser)
    opener.open_command("vnexpress.net/the-thao", opener=browser)
    opener.open_command("trường của bé", opener=browser)
    opener.open_command("thời tiết hôm nay", opener=browser)
    assert browser.opened == ["https://www.youtube.com", "https://vnexpress.net/the-thao", "https://school.example.vn",
                              "https://www.google.com/search?q=th%E1%BB%9Di+ti%E1%BA%BFt+h%C3%B4m+nay"]
    assert "Tên có sẵn" in opener.open_command("")
    assert opener.open_url("file:///C:/Windows", opener=browser) == "Chỉ mở được link http/https."


def test_switched_off(monkeypatch):
    monkeypatch.setenv("HUB_OPEN", "0")
    assert opener.natural_reply("mở youtube") is None
    assert "tắt" in opener.open_command("youtube")


def test_interfaces(monkeypatch, tmp_path):
    from hub.cli import help_text
    from hub.interfaces.vscode.commands import SERVER_COMMANDS, command_list
    assert "open" in SERVER_COMMANDS and "youtube" in [c["name"] for c in command_list()] and "/youtube" in help_text()

    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.graph import END, START, StateGraph

    from hub.interfaces.telegram.bot import TelegramHub, TelegramSessionStore
    from hub.interfaces.vscode.session import HubSession
    from hub.memory.store import MemoryStore
    from hub.state import HubState

    graph = StateGraph(HubState)
    graph.add_node("qa", lambda state: pytest.fail("the graph must not run"))
    graph.add_edge(START, "qa")
    graph.add_edge("qa", END)
    app = graph.compile(checkpointer=MemorySaver())
    browser = Browser()
    monkeypatch.setattr(opener.webbrowser, "open", browser)

    hub = TelegramHub(app, MemoryStore(tmp_path / "tg.sqlite3"), TelegramSessionStore(tmp_path))
    assert "Đã mở Gmail" in hub.run_message(1, 1, "mở gmail giúp tôi")
    events = []
    HubSession(app=app, store=MemoryStore(tmp_path / "vs.sqlite3")).send("c1", "mở zalo", events.append)
    assert events[-1]["type"] == "reply" and "Zalo" in events[-1]["text"]
    assert browser.opened == ["https://mail.google.com", "https://chat.zalo.me"]


@pytest.mark.parametrize("text, expected", [
    ("ở màn hình youtube hiện tại chuyển sang video tiếp theo", ("next", 1)),
    ("hiện tại đang bật youtube bạn chuyển sang video tiếp theo dùm tôi", ("next", 1)),
    ("next", ("next", 1)), ("qua bài khác", ("next", 1)), ("bỏ qua video này", ("next", 1)),
    ("video trước", ("prev", 1)), ("tạm dừng", ("play_pause", 1)), ("dừng video lại", ("play_pause", 1)),
    ("tiếp tục phát", ("play_pause", 1)), ("to tiếng lên", ("volume_up", 3)), ("vặn nhỏ lại", ("volume_down", 3)),
    ("tăng âm lượng 5 nấc", ("volume_up", 5)), ("tắt tiếng", ("mute", 1)),
])
def test_control_the_video_that_plays(text, expected):
    assert opener.parse_control(text) == expected


@pytest.mark.parametrize("text", [
    "tiếp tục", "giải thích bước tiếp theo", "làm cách khác đi", "sửa code bước tiếp theo", "cho tôi ý kiến khác",
    "từ giờ dừng gọi LLM khi không cần", "video tiếp theo là gì?", "mở youtube hoạt hình",
])
def test_other_sentences_are_not_media_keys(text):
    assert opener.parse_control(text) is None


def test_control_presses_the_key_and_beats_opening():
    pressed = []
    reply = opener.control_reply("chuyển sang video tiếp theo", press=lambda action, times: pressed.append(
        (action, times)) or "")
    assert reply == "⏭ Đã chuyển sang video tiếp theo." and pressed == [("next", 1)]
    assert opener.control_reply("tăng âm lượng", press=lambda a, t: "Điều khiển video đang phát mới hỗ trợ Windows") \
        .startswith("Điều khiển")


def test_media_key_on_windows(monkeypatch):
    if sys.platform != "win32":
        pytest.skip("Windows key events")
    sent = []
    import ctypes
    from types import SimpleNamespace
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(user32=SimpleNamespace(keybd_event=lambda *args: sent.append(args))))
    assert opener.press_media("volume_up", 2) == ""
    assert sent == [(0xAF, 0, 1, 0), (0xAF, 0, 3, 0)] * 2


def test_open_and_stop_in_one_sentence():
    pressed, browser = [], Browser()
    page = results_page(("abcdefghijk", "Bà ơi bà", "3:00"))
    reply = opener.natural_reply("mở video bà ơi bà trên youtube và tắt video hiện tại", opener=browser,
                                 fetch=lambda q: page, press=lambda a, n: pressed.append(a) or "")
    assert pressed == ["play_pause"] and browser.opened == ["https://www.youtube.com/watch?v=abcdefghijk"]
    assert reply.splitlines()[0] == "⏸ Đã tạm dừng video đang phát." and "«Bà ơi bà»" in reply
    assert opener.split_clauses("tắt video rồi mở youtube nhạc, sau đó tăng âm lượng") == [
        "tắt video", "mở youtube nhạc", "tăng âm lượng"]


def test_chuyen_tiep_is_next():
    assert opener.parse_control("chuyển tiếp") == ("next", 1)
    assert opener.parse_control("chuyển bài") == ("next", 1)


def test_bare_play_word_and_open_on_youtube():
    assert opener.parse_control("phát") == ("play_pause", 1) and opener.parse_control("dừng") == ("play_pause", 1)
    assert opener.parse_control("phát hiện lỗi") is None
    browser = Browser()
    queries = []
    reply = opener.open_command("let it go trên youtube", opener=browser, fetch=lambda q: queries.append(q) or
                                results_page(("abcdefghijk", "Let It Go", "3:44")))
    assert queries == ["let it go"] and browser.opened == ["https://www.youtube.com/watch?v=abcdefghijk"]
    assert "«Let It Go»" in reply


# --------------------------------------------------------------------------- choosing a video
FIVE = results_page(*((f"abcdefghij{i}", f"Phim {i}", f"{i}:00") for i in range(1, 6)))
CTX = quick.Context("telegram", 5, 5)


@pytest.mark.parametrize("text, query", [
    ("tìm video hoạt hình", "hoạt hình"), ("Tìm cho tôi video nấu phở", "nấu phở"),
    ("chọn video nhạc thư giãn giúp tôi", "nhạc thư giãn"), ("tìm 5 video về khủng long", "khủng long"),
    ("mở youtube rồi cho tôi chọn video hoạt hình", "hoạt hình"), ("mở youtube chọn video Doraemon tập 1", "Doraemon tập 1"),
    ("tìm video Doraemon trên youtube", "Doraemon"), ("tìm Doraemon trên youtube", "Doraemon"),
    ("tìm video trong downloads", None), ("tìm video bé An đã quay hôm qua", None), ("gửi tôi video mới nhất", None),
    ("tìm lỗi video trong src/app.py", None), ("tìm hàm load_config", None), ("mở youtube hoạt hình", None),
])
def test_sentences_that_ask_for_a_list(text, query):
    assert opener._list_request(text) == query


def test_list_then_pick_by_button_or_number():
    browser = Browser()
    reply = opener.natural_choice("tìm video hoạt hình", CTX, browser, lambda q: FIVE)
    assert browser.opened == [] and "2. Phim 2 (Kênh A · 2:00)" in reply and len(reply.buttons) == 5
    assert all(len(f"q|{command}".encode()) <= 64 and quick.find(command) for row in reply.buttons for _l, command in row)
    opened = opener.youtube_command(reply.buttons[2][0][1].removeprefix("/youtube "), opener=browser, key=opener.chat_key(CTX))
    assert browser.opened == ["https://www.youtube.com/watch?v=abcdefghij3"] and "«Phim 3»" in opened
    assert "5. Phim 5" in quick.find(opened.buttons[0][0][1])[0].run("khác", CTX)            # choose again
    assert "Phim 2" in opener.natural_choice("chọn 2", CTX, browser) and browser.opened[-1].endswith("abcdefghij2")
    assert opener.natural_choice("chọn 2", quick.Context("telegram", 6, 6), browser) is None   # another chat has no list
    assert opener.natural_choice("chọn 9", CTX, browser) is None and len(browser.opened) == 2


def test_playing_the_top_video_offers_the_others():
    browser = Browser()
    reply = opener.natural_reply("mở youtube hoạt hình", opener=browser, fetch=lambda q: FIVE, key=opener.chat_key(CTX))
    assert "«Phim 1»" in reply and reply.buttons[0][0][1] == "/youtube khác"
    assert "3. Phim 3" in opener.youtube_command("khác", key=opener.chat_key(CTX))


def test_old_list_kids_mode_and_failures(monkeypatch):
    browser = Browser()
    opener.youtube_command("tìm hoạt hình", opener=browser, fetch=lambda q: FIVE, key="k")
    monkeypatch.setattr(opener, "PICK_SECONDS", -1)
    assert "đã cũ" in opener.youtube_command("khác", key="k") and browser.opened == []
    opener.youtube_command("id:abcdefghij4", opener=browser, key="k")                       # an old button still works
    assert browser.opened == ["https://www.youtube.com/watch?v=abcdefghij4"]
    monkeypatch.setenv("HUB_YOUTUBE_KIDS", "1")
    opener.youtube_command("tìm hoạt hình cho bé", opener=browser, fetch=lambda q: pytest.fail("stays in YouTube Kids"))
    assert "youtubekids.com" in browser.opened[-1]
    assert "Chưa tìm được" in opener.list_youtube("x", fetch=lambda q: 1 / 0)
