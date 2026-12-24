"""YouTube: to an exact time, over and over, speed, subtitles, and what plays after this video (0 requests)."""
import pytest

from hub import playing, quick, until
from hub.evals.fake_pc import FakePC


@pytest.fixture
def pc(tmp_path, monkeypatch):
    fake = FakePC(playing="Lạc Trôi").install(tmp_path, put=monkeypatch.setattr)
    monkeypatch.setattr(until.time, "sleep", lambda _s: None)
    return fake


def run(command, ctx):
    found, arg = quick.find(command)
    return found.run(arg, ctx)


def say(text):
    return quick.natural(text, quick.Context("telegram", 1, 1))


@pytest.mark.parametrize("text, at", [("tua tới phút 2", 120), ("tua đến phút thứ 3", 180), ("tua tới phút 2 giây 30", 150), ("tua đến 1:30", 90), ("tua về phút 1", 60), ("chuyển tới phút 5 đi", 300),
                                      ("cho video chạy từ phút 4", 240), ("nhảy tới phút 7 của video", 420), ("tua đến giây 45", 45)])
def test_to_an_exact_time(pc, text, at):
    reply = say(text)
    assert pc.did[-1] == "at" and pc.clock == at and playing._clock(at) in reply


@pytest.mark.parametrize("text, clock", [("tua tới 2 phút", 121), ("tua nhanh 30 giây", 31), ("tua lại 10 giây", 0), ("tua tới", 31)])
def test_so_much_further_stays_so_much_further(pc, text, clock):
    say(text)
    assert pc.clock == clock


def test_a_place_after_the_end(pc):
    assert "chỉ dài 10:00" in say("tua tới 1:02:03") and not pc.did


@pytest.mark.parametrize("text, speed", [("tốc độ 1.5", 150), ("tốc độ 1,25", 125), ("phát tốc độ 2x", 200), ("cho video chạy tốc độ x1.5", 150), ("phát nhanh 1.5 lần", 150), ("tốc độ bình thường", 100), ("chỉnh tốc độ video 0.75", 75),
                                         ("tốc độ 1.6", 150), ("tốc độ 5", 200), ("tua nhanh gấp đôi video", 200)])
def test_speed(pc, text, speed):
    reply = say(text)
    assert pc.did[-1] == f"speed {speed}" and "tốc độ" in reply.lower()


@pytest.mark.parametrize("text, did", [("bật phụ đề", "subs_on"), ("tắt phụ đề đi", "subs_off"), ("mở sub lên", "subs_on"), ("bật cc", "subs_on"), ("video có phụ đề không, bật lên giúp tôi", None)])
def test_subtitles(pc, text, did):
    reply = say(text)
    assert (pc.did[-1:] == [did] and "phụ đề" in reply) if did else not pc.did


@pytest.mark.parametrize("text", ["tốc độ mạng bao nhiêu", "tốc độ ánh sáng", "tốc độ 1.5 là gì", "phút 2 của video nói gì", "lặp lại câu vừa rồi", "bài này lặp lại điệp khúc mấy lần", "dịch phụ đề file này", "tải phụ đề video này",
                                  "đừng lặp lại bài này nữa rồi gửi email"])
def test_other_talk_is_left_alone(pc, text):
    before = list(pc.did)
    say(text)
    assert pc.did == before and not until.load()


# ------------------------------------------------------------------ over and over
@pytest.mark.parametrize("text", ["cho lặp lại bài này hoài", "lặp lại bài này", "phát lặp lại đi", "phát đi phát lại bài này", "loop bài này", "bật chế độ lặp lại"])
def test_over_and_over(pc, text):
    reply = say(text)
    assert "lặp lại" in reply and "Lạc Trôi" in reply and [r["kind"] for r in until.load()] == ["video"]
    pc.clock = 595.0
    look(100)
    assert pc.did[-1] == "restart" and until.load()                 # and again next time
    assert "thôi lặp" in say("thôi lặp lại nữa").lower() and not until.load()


def look(later):
    from datetime import datetime, timedelta
    return until.due(datetime.now() + timedelta(seconds=later))


def test_it_does_not_ask_the_computer_all_the_time(pc, monkeypatch):
    say("lặp lại bài này")
    asked = []
    monkeypatch.setattr(pc, "state", lambda real=pc.state: asked.append(1) or real())
    look(5)
    look(8)
    assert len(asked) <= 1


def test_another_video_ends_the_loop(pc):
    say("lặp lại bài này")
    say("mở bài Nơi này có anh")
    did = len(pc.did)
    pc.clock = 598.0
    look(100)
    assert not until.load() and len(pc.did) == did


# ------------------------------------------------------------------ and then
@pytest.mark.parametrize("text", ["xong bài này thì mở tiếp bài đi đu đưa đi", "hết bài này mở bài đi đu đưa đi", "bài tiếp theo mở bài đi đu đưa đi", "khi nào hết video này thì phát bài đi đu đưa đi", "thêm bài đi đu đưa đi vào danh sách chờ",
                                  "phát xong bài này thì mở bài đi đu đưa đi"])
def test_what_plays_next(pc, text):
    reply = say(text)
    assert not any(d.startswith("play") for d in pc.did) and "đi đu đưa đi" in reply and "Lạc Trôi" in reply
    look(100)
    assert not any(d.startswith("play") for d in pc.did)
    pc.clock = 595.0
    done = look(200)
    assert pc.did[-1].startswith("play") and "đi đu đưa đi" in pc.did[-1] and "đi đu đưa đi" in done[0] and not until.load()


def test_several_in_a_row_play_in_that_order(pc):
    say("hết bài này mở bài một con vịt")
    say("thêm bài hai con thằn lằn vào danh sách chờ")
    pc.clock = 595.0
    look(100)
    assert "một con vịt" in pc.did[-1] and len(until.load()) == 1
    pc.clock = 596.0
    look(200)
    assert "hai con thằn lằn" in pc.did[-1] and not until.load()


def test_youtube_went_on_by_itself(pc):
    """Autoplay was faster than the look: the wished video still comes."""
    say("hết bài này mở bài một con vịt")
    pc.clock = 580.0
    look(100)
    pc.control("next")
    look(130)
    assert "một con vịt" in pc.did[-1]


def test_nothing_plays(tmp_path, monkeypatch):
    pc = FakePC().install(tmp_path, put=monkeypatch.setattr)
    assert say("xong bài này thì mở tiếp bài đi đu đưa đi") and any(d.startswith("play") for d in pc.did)        # nothing to wait for: now
    pc.close()
    assert "lặp lại" not in (say("tốc độ 1.5") or "")


def test_a_paused_video_is_waited_for(pc):
    say("hết bài này mở bài một con vịt")
    pc.paused, pc.clock = True, 595.0
    look(100)
    assert until.load() and not any(d.startswith("play") for d in pc.did)


@pytest.mark.parametrize("arg, did", [("den 2:10", "at"), ("toc do 1.5", "speed 150"), ("phu de", "subs_on"), ("phu de tat", "subs_off")])
def test_the_command_for_the_chat_agent(pc, arg, did):
    run(f"/media {arg}", quick.Context("telegram", 1, 1))
    assert pc.did[-1] == did


def test_loop_and_queue_as_commands(pc):
    ctx = quick.Context("telegram", 1, 1)
    run("/media lap", ctx)
    assert until.load()
    run("/media thoi lap", ctx)
    assert not until.load()
    run("/media sau bài một con vịt", ctx)
    assert until.load()[0]["then"] == "bài một con vịt"
