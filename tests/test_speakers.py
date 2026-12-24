"""/loa: which speakers there are, moving the sound to one of them, and the sentences for it."""
import sys

import pytest

from hub import act, quick, speakers
from hub.evals.fake_pc import RealComputer
from hub.quick import Context
from hub.speakers import Speaker, natural, speaker_command

ALL = [Speaker("aaaa1111-x", "MAIN", "Realtek(R) Audio"), Speaker("bbbb2222-x", "Màn Hình Lớn", "NVIDIA High Definition Audio"),
       Speaker("cccc3333-x", "Voicemeeter In 1", "VB-Audio Voicemeeter VAIO"), Speaker("dddd4444-x", "Voicemeeter In 2", "VB-Audio Voicemeeter VAIO"),
       Speaker("eeee5555-x", "Headphones", "soundcore Q20i", False), Speaker("ffff6666-x", "Main", "Old card", False)]
PHONE = Context("telegram", 7, 7)


@pytest.fixture
def box(monkeypatch):
    now = {"id": "bbbb2222-x", "works": True, "set": []}

    def choose(speaker_id):
        now["set"].append(speaker_id)
        if now["works"]:
            now["id"] = speaker_id
    monkeypatch.setattr(speakers, "supported", lambda: True)
    monkeypatch.setattr(speakers, "listing", lambda: list(ALL))
    monkeypatch.setattr(speakers, "current", lambda: now["id"])
    monkeypatch.setattr(speakers, "_choose", choose)
    return now


@pytest.mark.parametrize("text, wanted", [
    ("Chuyển loa sang main dùm tôi", "aaaa1111-x"), ("đổi loa qua main đi", "aaaa1111-x"), ("chuyển sang loa MAIN", "aaaa1111-x"),
    ("cho âm thanh ra loa main nhé", "aaaa1111-x"), ("chuyen loa sang voicemeeter in 2", "dddd4444-x"), ("dùng loa realtek", "aaaa1111-x"),
    ("phát qua loa voicemeeter in 1", "cccc3333-x"), ("chuyển đầu ra âm thanh sang main", "aaaa1111-x"),
])
def test_a_sentence_moves_the_sound(box, text, wanted):
    reply = quick.natural(text, PHONE)
    assert box["set"] == [wanted] and "Đã chuyển" in reply and reply.ok
    assert reply.buttons[0][0] == ("↩ Màn Hình Lớn", "/loa id:bbbb2222")
    speaker_command("id:bbbb2222", PHONE)                              # the way back
    assert box["id"] == "bbbb2222-x"


@pytest.mark.parametrize("text", [
    "loa to lên", "bật loa", "tắt loa", "âm lượng 40%", "chuyển âm thanh sang tiếng anh", "chuyển sang bài khác", "loa nào nghe nhạc hay nhất",
    "nên mua loa nào", "chuyển loa sang main lúc 8h", "chuyển loa sang main rồi mở nhạc", "đừng chuyển loa sang main", "viết code chuyển loa sang main",
    "chuyển nhánh sang main", "dùng loa bluetooth nào tốt", "chuyển loa sang main được không vậy, có hại gì không",
])
def test_other_sentences_do_not(box, text):
    assert natural(text, PHONE) is None and box["set"] == []


def test_what_there_is(box):
    for text in ("có những loa nào", "đang dùng loa nào", "máy đang phát ra loa nào"):
        said = natural(text, PHONE)
        assert "🔊 **Màn Hình Lớn**" in said and "MAIN" in said and "Q20i" not in said and box["set"] == []
    assert ("MAIN", "/loa id:aaaa1111") in [b for row in said.buttons for b in row] and "Màn Hình Lớn" not in str(said.buttons)


def test_a_name_that_is_not_clear_is_asked(box):
    said = speaker_command("voicemeeter", PHONE)
    assert box["set"] == [] and [b[1] for row in said.buttons for b in row] == ["/loa id:cccc3333", "/loa id:dddd4444"]
    assert "chưa kết nối" in speaker_command("tai nghe", PHONE) and "Không có loa" in natural("chuyển loa sang sony", PHONE)
    assert "đang là" in speaker_command("màn hình lớn", PHONE) and box["set"] == []


def test_it_is_only_said_when_it_happened(box):
    box["works"] = False
    said = speaker_command("main", PHONE)
    assert not said.ok and "Đã chuyển" not in said


def test_the_model_can_do_it_when_the_user_talks_about_it(box):
    (done,) = act.run(["/loa main"], "cho nhạc phát ở loa main giúp mình với, loa kia rè quá", ctx=PHONE)
    assert done.ok and box["id"] == "aaaa1111-x"
    (no,) = act.run(["/loa voicemeeter in 1"], "tin tức hôm nay", ctx=PHONE)
    assert not no.ran and box["id"] == "aaaa1111-x"


def test_switched_off_and_other_systems(box, monkeypatch):
    monkeypatch.setenv("HUB_PC", "0")
    assert "đang tắt" in speaker_command("main", PHONE) and box["set"] == []
    monkeypatch.delenv("HUB_PC")
    monkeypatch.setattr(speakers, "supported", lambda: False)
    assert "chưa hỗ trợ" in speaker_command("", PHONE)


def test_the_real_speaker_of_this_computer_is_out_of_reach():
    with pytest.raises(RealComputer):
        speakers._choose("x")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows")
def test_reading_the_real_list_works():
    found = speakers.listing()
    assert all(s.id and s.name for s in found) and isinstance(speakers.current(), str)
