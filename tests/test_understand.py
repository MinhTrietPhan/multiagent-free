"""hub.understand: numbers and short follow-ups, read from the sentence and from what was just done (0 requests)."""
from __future__ import annotations

import time

import pytest

from hub import act, activity, quick, understand
from hub.evals.fake_pc import FakePC


@pytest.fixture
def chat(tmp_path, monkeypatch):
    """say(sentence) on a made-up computer: (what was done, the reply)."""
    monkeypatch.setenv("HUB_DATA_DIR", str(tmp_path / "data"))

    def start(**kw):
        pc = FakePC(**kw)
        pc.install(tmp_path, monkeypatch.setattr)
        ctx = quick.Context("telegram", 7, 7, extra={})

        def say(text):
            before = len(pc.did)
            reply = quick.natural(text, ctx)
            return pc.did[before:], reply
        say.pc, say.ctx = pc, ctx
        return say
    return start


@pytest.mark.parametrize("text, wish", [
    ("vặn nhỏ xuống 20", ("set", 20)), ("cho âm lượng về 15 đi", ("set", 15)), ("tăng âm lượng tối đa", ("set", 100)),
    ("Tăng 100%", ("set", 100)), ("âm lượng 30%", ("set", 30)), ("giảm 10%", ("down", -10)), ("tăng thêm 10% nữa", ("up", -10)),
    ("tăng 2 nấc", ("up", 2)), ("tăng âm lượng", ("up", 0)), ("to quá", ("down", 0)), ("nhỏ quá không nghe gì", ("up", 0)),
    # not the volume, or not sure enough: the chat agent reads them
    ("nhỏ lại font chữ còn 12", None), ("giảm cân còn 60 ký", None), ("tăng 100% doanh thu", None), ("cái bàn to quá", None),
    ("bật cái gì cho bé xem đi", None), ("đừng tăng âm lượng", None), ("âm lượng đang bao nhiêu", None), ("tắt tiếng", None),
    ("giảm một nửa âm lượng", None), ("âm lượng 30?", None), ("30", None), ("nữa đi", None), ("tắt tiếng lúc 10 giờ", None)])
def test_the_volume_said_in_words(text, wish):
    assert understand.volume(text) == wish


def test_the_last_act_explains_a_short_sentence(chat):
    say = chat(playing="Phim A")
    assert say("âm lượng 50")[0] == ["volume 50"] and say("70 thôi")[0] == ["volume 70"]
    assert say("giảm âm lượng")[0] == ["down"] * 3 and say("nữa đi")[0] == ["down"] * 3
    assert say("tắt tiếng")[0] == ["mute"] and say("bật lại")[0] == ["mute"] and say("bật lại")[0] == []
    say("video tiếp theo")
    assert say("không phải cái này")[0] == ["next"] and say("quay lại cái cũ")[0] == ["prev"]


def test_an_old_act_or_another_subject_explains_nothing(chat):
    say = chat(playing="Phim A")
    say("âm lượng 50")
    activity.talked(say.ctx, time.time() + 1)                  # an agent answered something else in between
    assert say("70 thôi") == ([], None)
    assert chat(playing="Phim B")("cái khác đi")[0] == []


def test_not_closed_is_checked_and_never_closes_something_else(chat):
    say = chat(windows=(("chrome", "Tin - Google Chrome"), ("notepad", "ghi chu - Notepad")))
    assert say("đóng trình duyệt hiện tại")[0] == ["close chrome"]
    done, reply = say("chưa đóng mà")
    assert done == [] and "đã đóng rồi" in reply
    assert any("/close id:" in command for row in reply.buttons for _label, command in row)
    # the model may not do it either: the window in front now is another one
    assert act.problem("/close hiện tại", "tắt trình duyệt hiện tại\nchưa đóng mà", asked="tắt trình duyệt hiện tại\nchưa đóng mà")[1]
    assert act.problem("/close hiện tại", "x", asked="mở word\ntắt cái đang mở trên màn hình") == ("", False)


def test_still_running_is_looked_at_first(chat):
    say = chat(playing="Phim A")
    say("tạm dừng")
    done, reply = say("nó vẫn chạy")
    assert done == [] and "Đang dừng" in reply and "phím media" in reply


def test_a_wish_after_opening_a_video(chat):
    done, _reply = chat()("mở youtube nhạc thiếu nhi rồi âm lượng 40")
    assert done[0] == "volume 40" and done[1].startswith("play nhạc thiếu nhi")
