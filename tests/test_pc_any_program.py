"""PC Agent in any program: finding its window, the rules that hold everywhere, and working by looking at a picture.
Nothing real is opened, photographed or clicked."""
import json

import pytest
from hub import desktop, questions, windows
from hub.agents.pc import apps, driver, policy, sight
from hub.agents.pc.driver import Driver, PcError
from hub.agents.pc.graph import PcStep, build_pc_graph
from hub.windows import Window
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command
from PIL import Image, ImageDraw

CALC = {"name": "Calculator", "id": "Microsoft.WindowsCalculator_8wekyb3d8bbwe!App"}
STORE = r"C:\Program Files\WindowsApps\Microsoft.WindowsCalculator_11.2_x64__8wekyb3d8bbwe\CalculatorApp.exe"
OBS = {"name": "OBS Studio", "id": r"D:\obs-studio\bin\64bit\obs64.exe"}


# --------------------------------------------------------------------------- whose window is it
@pytest.fixture
def desk(monkeypatch):
    shown, started = [Window(1, "Bài viết về OBS Studio và Calculator - Google Chrome", 8, "chrome")], []
    comes = {"Calculator": Window(5, "Máy tính", 11, "calculatorapp", path=STORE), "OBS Studio": Window(6, "OBS 32.1.2 - Profile: Untitled", 12, "obs64")}
    monkeypatch.setattr(windows, "supported", lambda: True)
    monkeypatch.setattr(windows, "open_windows", lambda: list(shown))
    monkeypatch.setattr(desktop, "installed_apps", lambda **_k: [CALC, OBS, {"name": "Solitaire & Casual Games", "id": "x"}, {"name": "Settings", "id":
                        "windows.immersivecontrolpanel_cw5n1h2txyewy!microsoft.windows.immersivecontrolpanel"}])

    def launch(app):
        started.append(app["name"])
        shown.append(comes[app["name"]])
        return ""
    monkeypatch.setattr(desktop, "launch", launch)
    return started


def test_a_title_in_another_language_or_with_a_version_is_still_that_program(desk):
    assert apps.reach("calculator")["handle"] == 5 and apps.reach("obs studio")["handle"] == 6
    assert apps.reach("calculator")["pid"] == 11 and desk == ["Calculator", "OBS Studio"]       # open now: not started twice


def test_names_with_signs_are_found(desk):
    assert apps.installed("Solitaire & Casual Games")["id"] == "x"


def test_windows_settings_are_for_the_user(desk):
    with pytest.raises(PcError, match="bạn tự chỉnh"):
        apps.reach("settings")
    assert policy.refuse("systemsettings") and not desk


class Slow:
    """A program that shows its logo, then its real window."""

    def __init__(self, *pages):
        self.pages = list(pages)

    def ask(self, **_request):
        page = self.pages.pop(0) if len(self.pages) > 1 else self.pages[0]
        return page if "error" in page else {"ok": True, "title": "x", "left": 0, "rows": page["rows"]}

    def close(self):
        pass


@pytest.fixture
def quiet(monkeypatch):
    monkeypatch.setattr(driver.cancel, "sleep", lambda _s: None)
    monkeypatch.setattr(windows, "unfold", lambda _h: True)
    monkeypatch.setattr(windows, "open_windows", lambda: [Window(1, "Excel", 7, "excel")])
    monkeypatch.setattr(windows, "blocked_by", lambda _h: 0)


def test_the_logo_of_a_starting_program_is_waited_for(quiet):
    logo, ready = {"rows": [{"t": "Đang mở"}]}, {"rows": [{"n": 1, "name": "Mới"}]}
    page = Driver(1, 7, worker=lambda: Slow(logo, logo, logo, {"ok": False, "error": "Unrecognized error."}, ready)).look()
    assert page["rows"] == ready["rows"]
    with pytest.raises(PcError):
        Driver(1, 7, worker=lambda: Slow({"ok": False, "error": "Unrecognized error."})).look()


def test_a_question_that_was_already_open_comes_first(quiet, monkeypatch):
    monkeypatch.setattr(windows, "blocked_by", lambda handle: 9 if handle == 1 else 0)
    hand = Driver(1, 7, worker=lambda: Slow({"rows": [{"n": 1, "name": "Yes"}]}))
    assert hand.look()["dialog"] and hand.handle == 9


# --------------------------------------------------------------------------- the rules hold in every program
@pytest.mark.parametrize("name, verdict", [
    ("Để app làm", policy.ASK), ("Dọn ổ đĩa", policy.ASK), ("Clean up", policy.ASK), ("Start Recording", policy.ASK), ("Start Streaming", policy.ASK),
    ("Render Animation", policy.ASK), ("Xuất video", policy.ASK), ("Bắt đầu ghi", policy.ASK), ("Upgrade", policy.ASK),
    ("Tạo video", policy.OK), ("Trang chủ", policy.OK), ("Bắt đầu", policy.OK), ("Xem 10 ý tưởng", policy.OK), ("Render", policy.OK), ("7", policy.OK)])
def test_big_work_is_asked_about_everywhere(name, verdict):
    assert policy.judge("click", {"role": "Button", "name": name}, "", {})[0] == verdict


def test_the_model_can_add_a_question_but_not_take_one_away():
    button = {"role": "Button", "name": "Huấn luyện"}
    assert policy.judge("click", button, "", {})[0] == policy.OK and policy.judge("click", button, "", {}, big=True)[0] == policy.ASK
    assert policy.judge("click", {"role": "Button", "name": "Xoá"}, "", {}, big=False)[0] == policy.ASK
    assert policy.judge("click", {"role": "Button", "name": "Thanh toán"}, "", {}, big=True)[0] == policy.USER


# --------------------------------------------------------------------------- by looking
class Game:
    """Draws itself: two buttons, no readable ones. Pressing "Chơi" changes the picture."""

    def __init__(self, folder):
        self.folder, self.did, self.stage, self.readable, self.count, self.dead = folder, [], 0, False, 0, False

    def __call__(self, handle, pid, known):
        return self

    def look(self):
        rows = [{"n": 1, "role": "Button", "name": "Đóng", "value": "", "secret": False, "disabled": False, "off": False, "checked": False}] if self.readable else []
        return {"title": "Game", "rows": rows, "left": 0, "dialog": False}

    def see(self):
        self.count += 1
        path = self.folder / f"{self.count}.png"
        image = Image.new("RGB", (400, 300), "white")
        ImageDraw.Draw(image).rectangle((100 + 60 * self.stage, 90, 200 + 60 * self.stage, 150), fill="black")
        image.save(path)
        return str(path)

    picture = see

    def touch(self, do, box=None, text=""):
        self.did.append((do, box, text))
        self.stage += 0 if self.dead else 1

    def close(self):
        pass


class Model:
    def __init__(self, *replies):
        self.replies, self.seen, self.agents = list(replies), [], []

    def __call__(self, agent):
        self.agents.append(agent)
        return self

    def with_structured_output(self, schema):
        self.schema = schema
        return self

    def invoke(self, prompt):
        self.seen.append(prompt)
        return self.schema.model_validate(self.replies.pop(0))


def tap(name="Chơi", **more):
    return {"actions": [{"do": "click", "name": name, "box": [300, 250, 500, 500], **more}]}


@pytest.fixture
def play(tmp_path):
    def start(*replies, app="cờ vua", game=None):
        game, model = game or Game(tmp_path), Model(*replies)
        graph = build_pc_graph(model, lambda name: {"app": name, "handle": 1, "pid": 7, "known": [1]}, game, MemorySaver())
        config = {"configurable": {"thread_id": "t"}}

        def say(text):
            out = graph.invoke(Command(resume=text) if graph.get_state(config).next else {"messages": [HumanMessage(text)]}, config)
            waiting = out.get("__interrupt__")
            return waiting[0].value if waiting else out["messages"][-1].content
        say.model, say.game = model, game
        return say
    return start


def test_no_picture_leaves_before_the_user_agrees(play):
    say = play(tap(), {"finish": "Đã vào ván mới."})
    asked = say("/pc cờ vua: chơi ván mới")
    assert questions.classify(asked) == questions.WEB and "gửi lên Gemini" in asked and "cờ vua" in asked
    assert say.model.seen == [] and say.game.did == []
    assert "Đã vào ván mới." in say("y")
    assert say.model.agents == ["vision", "vision"] and say.game.did == [("click", [300, 250, 500, 500], "")]
    assert say.model.seen[0][0].content[1]["type"] == "image_url" and sight.allowed() == []
    assert "gửi lên Gemini" in say("/pc cờ vua: chơi nữa đi")                              # "y" was for that task only


def test_no_means_no_picture(play):
    say = play()
    say("/pc cờ vua: chơi ván mới")
    assert "không bấm gì thêm" in say("n") and say.model.seen == []


def test_always_is_kept_for_that_program_until_taken_back(play):
    say = play({"finish": "Xong."}, {"finish": "Xong tiếp."})
    say("/pc cờ vua: xem ai đang thắng")
    assert "Xong." in say("luôn") and "Xong tiếp." in say("/pc cờ vua: xem lại lần nữa")
    assert "gửi lên Gemini" in play(app="khác")("/pc zalo: xem ai nhắn")                     # another program: asked again
    assert "Đã bỏ 1" in say("/pc thôi nhìn") and sight.allowed() == []


def test_words_that_are_no_answer_do_not_send_the_picture(play):
    say = play()
    say("/pc cờ vua: chơi ván mới")
    assert "gửi lên Gemini" in say("là sao vậy") and say.model.seen == []


@pytest.mark.parametrize("step", [tap("Xoá ván đã lưu"), tap(""), tap("Huấn luyện", big=True), {"actions": [{"do": "press", "text": "Enter"}]}])
def test_serious_or_nameless_spots_are_asked_about(play, step):
    say = play(step, {"finish": "Xong."})
    say("/pc cờ vua: dọn giúp tôi")
    asked = say("y")
    assert questions.classify(asked) == questions.WEB and say.game.did == []
    assert "Đã làm theo lời bạn duyệt" in say("y") and len(say.game.did) == 1


def test_a_yes_does_not_hold_when_the_spot_changed(play):
    say = play(tap("Xoá ván"), {"finish": "Chưa xoá."})
    say("/pc cờ vua: xoá ván cũ")
    say("y")
    say.game.stage = 2                                                                  # something else is there now
    assert "Chưa xoá." in say("y") and say.game.did == [] and "CHƯA bấm" in say.model.seen[-1][0].content[0]["text"]


def test_paying_and_passwords_are_for_the_user(play):
    for step in (tap("Mua ngay"), {"actions": [{"do": "type", "name": "Mật khẩu", "text": "abc"}]}):
        say = play(step)
        say("/pc cờ vua: làm đi nhé")
        assert questions.classify(say("y")) == questions.WEB_HAND and say.game.did == []


def test_a_nameless_spot_says_where_it_is_and_a_busy_mouse_is_told(play):
    star = {"note": "Bấm ngôi sao để đánh dấu", "actions": [{"do": "click", "name": "", "box": [900, 900, 960, 960]}]}
    say = play(star)
    say("/pc cờ vua: bấm ngôi sao")
    asked = say("y")
    assert "góc dưới bên phải" in asked and "Bấm ngôi sao để đánh dấu" in asked

    def busy(*_a, **_k):
        raise driver.InUse("máy đang có người dùng chuột")
    say.game.touch = busy
    assert "Phải dừng giữa chừng: máy đang có người dùng chuột" in say("y")


def test_a_click_is_looked_at_before_the_next_one(play):
    two = {"actions": [*tap("Ô tên")["actions"], {"do": "type", "name": "Ô tên", "text": "An"}, *tap("Lưu tên")["actions"], *tap("Chơi")["actions"]]}
    say = play(two, {"finish": "Xong."})
    say("/pc cờ vua: đặt tên là An")
    say("y")
    assert [d[0] for d in say.game.did] == ["click", "type", "click"]


def test_a_dead_button_and_a_bad_box_do_not_loop(play, tmp_path):
    game = Game(tmp_path)
    game.dead = True
    say = play(tap(), tap(), tap(), tap(), game=game)
    say("/pc cờ vua: chơi ván mới")
    assert "không đổi nên tôi dừng" in say("y") and len(game.did) == 3 and "hình không đổi" in say.model.seen[-1][0].content[0]["text"]
    say = play({"actions": [{"do": "click", "name": "Chơi", "box": [5, 5]}]}, {"finish": "Không thấy."})
    say("/pc cờ vua: chơi ván mới")
    assert "Không thấy." in say("y") and say.game.did == []


def test_pictures_stop_as_soon_as_the_window_can_be_read(play):
    say = play(tap("No"), {"finish": "Đã xong ở màn chính."})
    touch = say.game.touch
    say.game.touch = lambda *a, **k: (touch(*a, **k), setattr(say.game, "readable", True))
    say("/pc excel: xem có gì")
    assert "Đã xong ở màn chính." in say("y")
    assert say.model.agents == ["vision", "pc"] and isinstance(say.model.seen[1], str)          # the second look sent no picture


def test_a_readable_program_can_ask_to_look(play, tmp_path):
    game = Game(tmp_path)
    game.readable = True
    say = play({"look": True}, tap(), {"finish": "Đã đi một nước."}, game=game)
    assert "gửi lên Gemini" in say("/pc cờ vua: đi một nước") and "Đã đi một nước." in say("y")
    assert PcStep().look is False


# --------------------------------------------------------------------------- the mouse
def test_the_mouse_waits_for_the_person_and_for_the_right_window(quiet, monkeypatch):
    hand, did = Driver(1, 7), []
    for name, value in {"locked": False, "front": 1, "person_active": False, "mark_input": None}.items():
        monkeypatch.setattr(windows, name, lambda *_a, value=value: value)
    monkeypatch.setattr(windows, "click", lambda handle, x, y, twice=False: did.append((handle, x, y, twice)) or True)
    hand.touch("double", [200, 400, 400, 600])
    assert did == [(1, 0.5, 0.3, True)]
    monkeypatch.setattr(windows, "click", lambda *_a, **_k: False)
    with pytest.raises(PcError, match="che"):
        hand.touch("click", [200, 400, 400, 600])
    with pytest.raises(PcError, match="không nhấn được"):
        hand.touch("press", text="Alt+F4")
    monkeypatch.setattr(windows, "locked", lambda: True)
    with pytest.raises(PcError, match="khoá màn hình"):
        hand.touch("click", [200, 400, 400, 600])
    monkeypatch.setattr(windows, "person_active", lambda: True)
    with pytest.raises(driver.InUse, match="không giành"):
        hand.touch("click", [200, 400, 400, 600])


def test_damaged_permissions_mean_no_permission(tmp_path):
    sight.allow("Cờ Vua")
    assert sight.may_look({"app": "cờ vua"}) and json.loads(sight._path().read_text(encoding="utf-8")) == ["co vua"]
    sight._path().write_text("{hỏng", encoding="utf-8")
    assert not sight.may_look({"app": "cờ vua"})
