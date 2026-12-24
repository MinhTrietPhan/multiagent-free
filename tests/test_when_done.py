"""«khi nào xong thì báo tôi»: code waits (a window, a download, a price, a video), then tells or turns off, once."""
import json
from datetime import datetime, timedelta

import pytest

from hub import act, activity, facts, quick, routine, until
from hub.evals.fake_pc import FakePC

CTX = quick.Context("telegram", 1, 1)


@pytest.fixture
def pc(tmp_path, monkeypatch):
    for name in ("Desktop", "Downloads", "Documents"):
        (tmp_path / name).mkdir()
    fake = FakePC(windows=(("pmtstudio", "PMT Studio - Rendering 45%"), ("notepad", "ghi chu.txt - Notepad"))).install(tmp_path, put=monkeypatch.setattr)
    fake.home = tmp_path
    monkeypatch.setattr(until.time, "sleep", lambda _s: None)
    return fake


def say(text):
    return quick.natural(text, CTX)


def look(minutes=1):
    return until.due(datetime.now() + timedelta(minutes=minutes))


def retitle(pc, program, title):
    from dataclasses import replace
    pc.shown = [replace(w, title=title) if w.program == program else w for w in pc.shown]


# ------------------------------------------------------------------ a program
@pytest.mark.parametrize("text", ["khi nào pmt studio xong thì báo tôi", "pmt studio render xong thì báo tôi nhé", "báo tôi khi pmt studio làm video xong", "canh pmt studio giúp tôi, xong thì nhắn tôi", "PMT Studio chạy xong nhớ báo mình",
                                  "khi nào render xong thì báo tôi", "chừng nào pmt studio xong báo tôi với"])
def test_tells_when_a_program_is_done(pc, text):
    reply = say(text)
    assert "PMT Studio" in reply and "45%" in reply and [r["kind"] for r in until.load()] == ["window"]
    assert look() == [] and until.load()
    retitle(pc, "pmtstudio", "PMT Studio")
    look(2)
    news = look(3) or look(4)
    assert "PMT Studio" in news[0] and "xong" in news[0] and not until.load()


def test_it_is_the_one_just_talked_about(pc):
    retitle(pc, "pmtstudio", "PMT Studio")
    activity.record(CTX, "máy tính đang chạy pmt studio để render bạn thấy không", "✅ «pmt studio» đang ở trên màn hình")
    assert "PMT Studio" in say("khi nào xong thì báo tôi")
    pc._drop(next(w for w in pc.shown if w.program == "pmtstudio"))
    assert "đóng" in look()[0]


def test_nothing_to_go_by_asks_which_one(pc):
    retitle(pc, "pmtstudio", "PMT Studio")
    reply = say("khi nào xong thì báo tôi")
    assert reply.buttons and not until.load()
    command = next(d for row in reply.buttons for label, d in row if "PMT" in label)
    found, arg = quick.find(command)
    assert "PMT Studio" in found.run(arg, CTX) and until.load()


@pytest.mark.parametrize("text", ["pmt studio làm video xong chưa", "render xong chưa", "pmt studio xong chưa vậy"])
def test_is_it_done(pc, text):
    reply = say(text)
    assert "45%" in reply and "chưa" in reply.lower() and any("/canh" in d for row in reply.buttons for _l, d in row)


# ------------------------------------------------------------------ and then the computer
def test_shut_down_after_a_download_waits_for_it(pc):
    part = pc.home / "Downloads" / "phim.mkv.crdownload"
    part.write_bytes(b"x" * 100)
    reply = say("tắt máy sau khi tải xong")
    assert "phim.mkv" in reply and "shutdown" not in pc.did
    look()
    assert "shutdown" not in pc.did
    part.rename(pc.home / "Downloads" / "phim.mkv")
    news = look(2) or look(3)
    assert pc.did[-1] == "shutdown" and "phim.mkv" in news[0] and any("huy" in d for row in news[0].buttons for _l, d in row)


def test_a_cancelled_download_does_not_shut_down(pc):
    part = pc.home / "Downloads" / "phim.mkv.crdownload"
    part.write_bytes(b"x" * 100)
    say("tải xong thì tắt máy")
    part.unlink()
    news = look(2) or look(3)
    assert "shutdown" not in pc.did and "không" in news[0].lower()


@pytest.mark.parametrize("text", ["tắt máy sau khi tải xong", "tải xong thì cho máy ngủ", "khi nào copy xong thì tắt máy", "tắt máy khi nào làm xong hết việc"])
def test_nothing_to_wait_for_never_turns_the_computer_off(pc, text):
    retitle(pc, "pmtstudio", "PMT Studio")
    reply = say(text)
    assert reply and not pc.did and not any("/may" in d or "/timer" in d for row in getattr(reply, "buttons", []) for _l, d in row)


def test_the_model_cannot_turn_it_off_at_once_either(pc):
    why, askable = act.problem("/may tắt", "tắt máy sau khi backup lên cloud xong", False, "tắt máy sau khi backup lên cloud xong")
    assert why and not askable


def test_sleep_when_the_program_is_done(pc):
    say("pmt studio render xong thì cho máy ngủ")
    retitle(pc, "pmtstudio", "PMT Studio - Done")
    look(1)
    look(2)
    assert pc.did[-1] == "sleep"


def test_turn_off_after_the_film(tmp_path, monkeypatch):
    pc = FakePC(playing="Phim hay").install(tmp_path, put=monkeypatch.setattr)
    monkeypatch.setattr(until.time, "sleep", lambda _s: None)
    assert "Phim hay" in say("hết phim này thì tắt máy") and "shutdown" not in pc.did
    pc.clock = 595.0
    look(3)
    assert pc.did[-1] == "shutdown"


# ------------------------------------------------------------------ a price
@pytest.fixture
def price(monkeypatch):
    now = {"usd": 65000.0, "vnd": 1.7e9, "usd_24h_change": 1.0}
    monkeypatch.setattr(facts, "coin", lambda _name: dict(now))
    monkeypatch.setattr(facts, "rate", lambda _code: (25000.0, 26250.0, "Vietcombank"))
    return now


@pytest.mark.parametrize("text", ["theo dõi giá bitcoin, dưới 60k thì báo tôi", "khi nào bitcoin xuống dưới 60000 thì báo tôi", "báo tôi khi giá btc dưới 60.000 usd", "canh bitcoin giúp tôi, giảm xuống 60k thì nhắn tôi"])
def test_a_price(pc, price, text):
    reply = say(text)
    assert "60.000" in reply and "65.000" in reply and len(until.load()) == 1
    assert look(15) == []
    price["usd"] = 59000.0
    assert "59.000" in look(30)[0] and not until.load()


def test_a_price_that_is_already_there(pc, price):
    assert "đã" in say("theo dõi giá bitcoin, dưới 70k thì báo tôi") and not until.load()


def test_a_currency(pc, price):
    assert "27.000" in say("usd vượt 27000 thì báo tôi") and until.load()[0]["limit"] == 27000


# ------------------------------------------------------------------ the list
def test_the_list_and_giving_up(pc):
    say("khi nào pmt studio xong thì báo tôi")
    assert "PMT Studio" in say("đang canh gì vậy") and "PMT Studio" in say("có lịch gì đang chạy không")
    assert "thôi" in say("thôi khỏi canh nữa").lower() and not until.load()


@pytest.mark.parametrize("text", ["khi nào mẹ về thì báo tôi", "báo cáo xong chưa", "ăn cơm xong thì nhắc tôi uống thuốc", "học xong lớp 12 thì nên làm gì", "khi nào có kết quả thì báo tôi", "tôi làm xong rồi", "8h tối nhắc tôi khi xong việc",
                                  "code xong thì commit giúp tôi", "sửa lỗi xong thì chạy test"])
def test_other_sentences(pc, text):
    say(text)
    assert not until.load() and not pc.did


def test_a_group_may_not(pc):
    assert not quick.natural("tắt máy sau khi tải xong", quick.Context("telegram", -5, 1)) and not until.load()


# ------------------------------------------------------------------ every morning
def jobs():
    from hub.schedules import ScheduleStore
    return [(i.when, i.command) for i in ScheduleStore().list()]


@pytest.mark.parametrize("text, commands", [
    ("mỗi sáng 7h gửi tôi tin công nghệ với thời tiết", ["/research tin công nghệ hôm nay", "/weather"]), ("7h sáng mỗi ngày gửi tôi thời tiết cần thơ", ["/weather cần thơ"]), ("mỗi ngày 8h tối tóm tắt tin AI cho tôi", ["/research tin AI hôm nay"]),
    ("hằng ngày lúc 6h30 báo tôi tỷ giá usd và giá bitcoin", ["/fact tỷ giá usd", "/fact giá bitcoin"]), ("thứ 2 hàng tuần 9h gửi tôi tin bóng đá", ["/research tin bóng đá hôm nay"])])
def test_every_morning_is_a_schedule(pc, text, commands):
    reply = say(text)
    assert sorted(c for _w, c in jobs()) == sorted(commands) and not pc.did and "Lần tới" in reply
    undo = reply.buttons[0][0][1]
    found, arg = quick.find(undo)
    found.run(arg, CTX)
    assert not jobs()


@pytest.mark.parametrize("text", ["mỗi sáng 7h nhắc tôi uống thuốc", "mỗi ngày nên uống bao nhiêu nước", "tin công nghệ hôm nay", "7h gửi tôi tin công nghệ", "mỗi sáng tôi chạy bộ 7h", "mỗi ngày 7h tắt máy"])
def test_not_a_schedule_of_the_hub(pc, text):
    say(text)
    assert not jobs()


def test_the_list_of_what_runs_by_itself(pc):
    assert "Chưa có" in say("có lịch gì đang chạy không")
    say("mỗi sáng 7h gửi tôi tin công nghệ")
    say("8h tối nhắc tôi uống thuốc")
    reply = say("xem lịch đang chạy")
    assert "tin công nghệ" in reply and "uống thuốc" in reply
    assert "tin công nghệ" in say("bỏ lịch tin công nghệ") and not jobs()


def test_the_file_is_plain(pc):
    say("khi nào pmt studio xong thì báo tôi")
    assert json.loads(until._path().read_text(encoding="utf-8"))[0]["then"] == ""
    assert routine.natural("", CTX) is None


# ------------------------------------------------------------------ a message in Zalo is the program's work
@pytest.mark.parametrize("text, app", [("gửi tin nhắn zalo cho mẹ nói tối con về trễ", "zalo"), ("nhắn cho Lan trên zalo là mai nghỉ học", "zalo"), ("nhắn zalo cho sếp xin nghỉ", "zalo"), ("viết tin nhắn chúc mừng sinh nhật cho mẹ", None),
                                       ("gửi file zalo.exe là gì", None), ("zalo là gì", None)])
def test_a_message_goes_to_the_program(pc, monkeypatch, text, app):
    from hub.agents.pc import apps
    from hub.supervisor import keyword_route
    monkeypatch.setattr(apps, "known", lambda name: name.casefold() == "zalo")
    found = apps.split(text)
    assert (found[0] if found else None) == app and (keyword_route(text, ["chat", "pc", "task", "research"]) == "pc") is bool(app)


@pytest.mark.parametrize("text", ["tắt nhạc rồi khoá máy", "tắt nhạc rồi cho máy ngủ", "tắt chrome xong rồi khoá máy", "đóng chrome rồi tắt máy"])
def test_two_orders_are_not_something_to_wait_for(pc, text):
    from hub import quick, when_done
    assert when_done.natural(text, quick.Context("telegram", 51, 51)) is None


def test_how_to_answer_from_now_on_is_kept(tmp_path):
    from hub import quick
    from hub.memory.store import MemoryStore
    store = MemoryStore()
    ctx = quick.Context("telegram", 52, 52, store=store)
    assert "Đã nhớ" in quick.natural("từ giờ trả lời ngắn thôi", ctx) and "ngắn thôi" in store.read_user_memory()
    assert quick.natural("từ giờ trả lời tin nhắn của khách thế nào", ctx) is None
