"""Words into a new page of Notepad or Word, a new tab, any page full screen, and a chat model that repeats itself.
The four sentences at the top went wrong on a real evening. No real window is touched."""
import base64

import pytest
from hub import act, browser_tab, chrome, desktop, opener, pc, quick, windows, write_into
from hub.agents.pc import driver, policy
from hub.agents.pc.driver import PcError
from hub.supervisor import keyword_route
from hub.windows import Window
from test_act import CTX, ScriptedLLM, ask, done  # noqa: F401  (done: a fixture)


# --------------------------------------------------------------------------- what is meant
@pytest.fixture
def did(monkeypatch):
    out = []
    monkeypatch.setattr(write_into, "write", lambda app, text, full=False: out.append((app, text, full)) or "đã ghi")
    monkeypatch.setattr(browser_tab, "new", lambda text="", full=False: out.append(("tab", text, full)) or "đã mở")
    monkeypatch.setattr(browser_tab, "full", lambda page, on=True: out.append(("full" if on else "leave", page)) or "đã phóng")
    return out


@pytest.mark.parametrize("said, wanted", [
    ('Mở notepad lên rồi điền "xoá tải lại chưa"', ("notepad", "xoá tải lại chưa", False)),
    ("Mở tab mới rồi ghi 'xoá tải lại chưa' rồi mở full màn trang đó", ("tab", "xoá tải lại chưa", True)),
    ("Bật full màn netflix", ("full", "netflix")),
    ("mở netflix full màn hình", ("full", "netflix")), ("thoát full màn netflix", ("leave", "netflix")), ("bật full màn trang đó", ("full", "do")),
    ("mở notepad rồi ghi mua sữa", ("notepad", "mua sữa", False)), ('viết "a b" vào word', ("word", "a b", False)),
    ("mở word viết 'chào' rồi phóng to toàn màn hình", ("word", "chào", True)), ("mở tab mới", ("tab", "", False)),
])
def test_sentences_that_code_does_alone(did, said, wanted):
    assert write_into.natural(said, CTX) and did == [wanted]


def test_too_vague_to_write_asks_instead(did):
    reply = write_into.natural("Mở doc rồi viết đang làm gì đó", CTX)
    assert "Bạn muốn ghi chữ gì vào Word" in reply and reply.buttons[0][0][1] == "/viet word | đang làm gì đó" and not did


@pytest.mark.parametrize("said", ["mở word rồi viết một bài thơ về biển", "mở word rồi ghi danh sách việc cần làm", "mở notepad rồi điền mua sữa rồi lưu ra desktop"])
def test_what_has_to_be_composed_goes_to_the_chat_agent(did, said, monkeypatch):
    monkeypatch.setattr("hub.agents.pc.apps.known", lambda _name: True)
    assert write_into.natural(said, CTX) is None and not did
    assert keyword_route(said, ["qa", "code", "pc", "chat"]) == "chat"


@pytest.mark.parametrize("said", ["mở notepad", "full màn hình", "mở word full màn hình", "mở youtube full màn hình", "mở đọc file rồi viết lại", "đừng mở notepad rồi ghi gì cả", "bật full màn hình đi"])
def test_sentences_of_others(did, said):
    assert write_into.natural(said, CTX) is None and not did


def test_a_new_tab_right_after_notepad_is_one_of_notepad(did, monkeypatch):
    monkeypatch.setattr(write_into, "_last_app", lambda: "notepad")
    write_into.natural("mở tab mới rồi ghi 'a b' rồi mở full màn trang đó", CTX)
    quick.natural("mở tab mới trong chrome rồi ghi 'a b'", CTX)
    write_into.natural("mở tab mới", CTX)
    assert did == [("notepad", "a b", True), ("tab", "a b", False), ("tab", "", False)]


def test_doc_is_word_but_read_is_not():
    apps = [{"name": "Word 2016", "id": "w"}]
    assert desktop.match_apps("doc", apps) and not desktop.match_apps("đọc", apps)
    assert write_into.app_of("doc") == "word" and write_into.app_of("đọc") == ""


# --------------------------------------------------------------------------- Notepad and Word
class Notepad:
    """Shows a file of the user; Ctrl+N gives an empty page unless ``stuck``."""

    def __init__(self, stuck=False, loses=False):
        self.pages, self.stuck, self.loses, self.handle = ["ghi chú của tôi"], stuck, loses, 5

    def __call__(self, *_a):
        return self

    def look(self):
        return {"rows": [{"t": "x"}, {"n": 1, "role": "Document", "name": "Text editor", "value": self.pages[-1], "readonly": False}]}

    def act(self, _do, _element, text=""):
        self.pages[-1] = "" if self.loses else text

    def press(self, _handle, *keys):
        assert keys == ("ctrl", "n")
        if not self.stuck:
            self.pages.append("")
        return True

    def close(self):
        pass


@pytest.fixture
def notepad(monkeypatch):
    def use(**how):
        pad = Notepad(**how)
        monkeypatch.setattr(windows, "supported", lambda: True)
        monkeypatch.setattr(windows, "locked", lambda: False)
        monkeypatch.setattr(windows, "show", lambda _h, maximize=False: True)
        monkeypatch.setattr(windows, "press", pad.press)
        monkeypatch.setattr(write_into.time, "sleep", lambda _s: None)
        monkeypatch.setattr("hub.agents.pc.apps.reach", lambda _n: {"handle": 5, "pid": 1, "known": []})
        monkeypatch.setattr(driver, "Driver", pad)
        return pad
    return use


def test_notepad_gets_a_new_page_and_the_open_file_stays(notepad):
    pad = notepad()
    reply = write_into.command("notepad | dòng 1\\ndòng 2", CTX)
    assert reply.ok and pad.pages == ["ghi chú của tôi", "dòng 1\r\ndòng 2"] and "Chưa lưu" in reply


def test_no_empty_page_no_writing(notepad):
    pad = notepad(stuck=True)
    reply = write_into.write("notepad", "mới")
    assert not reply.ok and "đè lên file" in reply and pad.pages == ["ghi chú của tôi"]


def test_what_cannot_be_read_back_is_not_called_done(notepad):
    notepad(loses=True)
    assert not write_into.write("notepad", "mới").ok


def test_word_text_is_never_part_of_the_script(monkeypatch):
    scripts = []

    def powershell(script, timeout=0):
        scripts.append(script)
        return 0, "77 " + base64.b64encode("a'; exit\rb\r".encode()).decode()
    monkeypatch.setattr(pc, "powershell", powershell)
    assert write_into._word("a'; exit\nb") == 77 and "a'; exit" not in scripts[0] and "Documents.Add()" in scripts[0]
    monkeypatch.setattr(pc, "powershell", lambda *_a, **_k: (1, "RPC_E_CALL_REJECTED"))
    with pytest.raises(PcError, match="hộp thoại"):
        write_into._word("a")


def test_the_pc_agent_asks_before_it_replaces_a_text():
    page = {"role": "Document", "name": "Text editor", "value": "bài của tôi"}
    assert policy.judge("type", page, "x", {})[0] == policy.ASK and policy.judge("type", {**page, "value": ""}, "x", {})[0] == policy.OK


# --------------------------------------------------------------------------- the browser
class Browser:
    def __init__(self, monkeypatch, *titles):
        self.shown, self.full, self.keys, self.typed = [Window(n, t, n, "chrome") for n, t in enumerate(titles, 1)], False, [], []
        for name, value in {"supported": lambda: True, "locked": lambda: False, "open_windows": lambda: list(self.shown), "show": lambda _h, maximize=False: True,
                            "press": self.press, "write": lambda _h, text: self.typed.append(text) or True, "covers_screen": lambda _h: self.full}.items():
            monkeypatch.setattr(windows, name, value)
        monkeypatch.setattr(browser_tab.time, "sleep", lambda _s: None)

    def press(self, _handle, *keys):
        self.keys.append("+".join(keys))
        if keys == ("ctrl", "t"):
            self.shown[0] = Window(1, "New Tab - Google Chrome", 1, "chrome")
        if keys == ("f11",):
            self.full = not self.full
        return True


def test_new_tab_types_and_leaves_enter_to_the_user(monkeypatch):
    browser = Browser(monkeypatch, "Thư - Google Chrome")
    reply = browser_tab.new("xoá tải lại chưa", True)
    assert reply.ok and browser.typed == ["xoá tải lại chưa"] and browser.keys == ["ctrl+t", "ctrl+l", "delete"]       # no F11: it hides the words
    assert reply.buttons == [[("🔎 Tìm chữ này", "/open xoá tải lại chưa")]]


def test_chrome_that_is_closed_starts_with_a_page_not_with_its_profile_question(monkeypatch):
    browser = Browser(monkeypatch, "Google Chrome")
    monkeypatch.setattr(chrome, "available", lambda: True)
    monkeypatch.setattr(chrome, "_launch", lambda url: browser.shown.append(Window(2, f"{url} - Google Chrome", 2, "chrome")))
    assert browser_tab.new("abc").ok and "ctrl+t" not in browser.keys


def test_full_screen_of_a_page_open_behind_or_not_open(monkeypatch):
    browser = Browser(monkeypatch, "Netflix - Google Chrome")
    assert browser_tab.full("netflix").ok and browser.full and browser_tab.full("netflix", on=False).ok and not browser.full
    browser = Browser(monkeypatch, "Thư - Google Chrome")
    monkeypatch.setattr(pc, "powershell", lambda *_a, **_k: (0, "tab 1"))                   # another tab of that window
    monkeypatch.setattr(opener, "open_in_front", lambda *_a: pytest.fail("it was open already"))
    assert browser_tab.full("netflix").ok and browser.full
    browser = Browser(monkeypatch, "Thư - Google Chrome")
    monkeypatch.setattr(pc, "powershell", lambda *_a, **_k: (0, ""))
    monkeypatch.setattr(opener, "open_in_front", lambda url, label: browser.shown.insert(0, Window(3, "Netflix - Google Chrome", 3, "chrome")) or quick.Reply("đã mở"))
    assert browser_tab.full("netflix").ok and browser.full
    assert not browser_tab.full("trang lạ").ok


def test_an_empty_tab_is_not_searched_for(did):
    assert opener.open_command("about:blank") == "đã mở" and did == [("tab", "", False)]


# --------------------------------------------------------------------------- a model that tries again
def test_what_worked_is_not_done_again_when_another_line_failed(done):  # noqa: F811
    again = "```do\n/hack ctrl+v\n/app chrome\n/open google\n```"
    message = ask(ScriptedLLM(again, again, "Phần còn lại tôi chưa làm được."), "ê làm cái đó giúp tôi với chrome nhé bạn")
    assert done.ran.count("/app chrome") == 1 and message.content.count("app chrome xong") == 1
    assert act.fresh(["/media next", "/media next", "/app a", "/app a"], []) == ["/media next", "/media next", "/app a"]
    log = [{"command": "/status", "ok": True}, {"command": "/app a", "ok": False}]
    assert act.fresh(["/status", "/app a"], log) == ["/app a"] and act.fresh(["/status"], log, look=True) == ["/status"]


def test_youtube_is_no_answer_to_another_page():
    for command in ("/youtube", "/open youtube", "/media show", "/media full"):
        assert "không nói tới YouTube" in act.problem(command, "Bật full màn netflix")[0], command
    assert act.problem("/youtube", "bật cái đó lên") == ("", False) and act.problem("/media full", "full màn video đi") == ("", False)
    assert act.problem("/tab full netflix", "Bật full màn netflix") == ("", False) and act.problem("/viet word | thơ", "mở word viết thơ") == ("", False)
