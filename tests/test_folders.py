"""Everyday file work by a sentence, without a model: on files of a temporary home and a pretend recycle bin."""
import os
import time

import pytest

from hub import folders, quick
from hub.evals.fake_pc import FakePC


@pytest.fixture
def home(monkeypatch, tmp_path):
    for name in ("Desktop", "Downloads", "Documents"):
        (tmp_path / name).mkdir()
    FakePC().install(tmp_path, monkeypatch.setattr)
    return tmp_path


def put(path, text="x", age=100):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    os.utime(path, (time.time() - age,) * 2)
    return path


def say(text, interface="telegram", **extra):
    return quick.natural(text, quick.Context(interface, 1, 1, extra=extra))


def tap(reply, row=0, ctx=None):
    command, arg = quick.find(reply.buttons[row][0][1])
    return command.run(arg, ctx or quick.Context("telegram", 1, 1))


# ------------------------------------------------------------------ looking
@pytest.mark.parametrize("text", ["trong download có gì", "trong downloads có những file gì vậy", "xem các file trong thư mục tải về", "download có gì", "liệt kê file trong downloads"])
def test_what_is_in_a_folder(home, text):
    for n in ("a.jpg", "b.png", "c.pdf"):
        put(home / "Downloads" / n)
    (home / "Downloads" / "ảnh cũ").mkdir()
    reply = say(text)
    assert all(n in reply for n in ("a.jpg", "b.png", "c.pdf", "ảnh cũ", "4 mục"))


def test_secrets_are_not_listed(home):
    put(home / "Downloads" / "a.txt")
    put(home / "Downloads" / "id_rsa")
    assert "id_rsa" not in say("trong download có gì")


def test_a_folder_of_the_user_by_name(home):
    put(home / "Documents" / "Hợp đồng" / "nhà.pdf")
    assert "nhà.pdf" in say("trong thư mục hợp đồng có gì")


@pytest.mark.parametrize("text", ["trong ảnh có gì", "trong tủ lạnh có gì", "trong phim này có gì hay", "trong bài này có gì", "trong tài liệu này có gì"])
def test_not_a_folder(home, text):
    assert folders.natural(text, quick.Context("telegram", 1, 1)) is None


@pytest.mark.parametrize("text", ["file tải về gần nhất là gì", "file mới tải về là cái nào", "tôi vừa tải file gì"])
def test_the_newest_download(home, text):
    put(home / "Downloads" / "cu.pdf", age=500)
    put(home / "Downloads" / "moi.jpg", age=5)
    assert "moi.jpg" in say(text) and "cu.pdf" not in say(text)


# ------------------------------------------------------------------ making
@pytest.mark.parametrize("text, path", [
    ("tạo thư mục ảnh gia đình ngoài desktop", "Desktop/ảnh gia đình"), ("tạo cho tôi 1 folder tên là Bài tập trong documents", "Documents/Bài tập"),
    ("tạo folder ảnh ở đà lạt trên desktop đi", "Desktop/ảnh ở đà lạt"), ("ngoài desktop tạo thư mục Tết 2027", "Desktop/Tết 2027"), ("tạo thư mục du lịch", "Desktop/du lịch")])
def test_make_a_folder(home, text, path):
    reply = say(text)
    assert (home / path).is_dir() and (home / path).name in reply


def test_make_a_folder_that_is_there(home):
    (home / "Desktop" / "Tết").mkdir()
    assert "đã có" in say("tạo thư mục Tết ngoài desktop")


@pytest.mark.parametrize("text", ["tạo thư mục components cho dự án", "tạo thư mục là gì", "tạo thư mục ảnh ngoài desktop rồi chuyển hết ảnh trong download vào đó", "tạo thư mục theo tháng cho ảnh trong download",
                                  "cách tạo thư mục trên desktop", "đừng tạo thư mục mới"])
def test_not_ours(home, text):
    assert folders.natural(text, quick.Context("telegram", 1, 1)) is None
    assert not any((home / "Desktop").iterdir())


def test_in_a_project_a_folder_belongs_to_its_code(home):
    assert folders.natural("tạo thư mục components", quick.Context("telegram", 1, 1, extra={"bound": str(home)})) is None


# ------------------------------------------------------------------ "nó", "file đó"
def test_one_file_through_a_conversation(home):
    put(home / "Downloads" / "hop dong thue nha 2026.pdf")
    assert say("gửi tôi file hợp đồng thuê nhà").files
    reply = say("đổi tên nó thành hop-dong.pdf")
    assert (home / "Downloads" / "hop-dong.pdf").is_file() and "hop-dong.pdf" in reply
    reply = say("chuyển nó ra desktop")
    assert (home / "Desktop" / "hop-dong.pdf").is_file() and "Desktop" in reply
    assert [f.name for f in say("gửi luôn file đó cho tôi").files] == ["hop-dong.pdf"]
    tap(reply)                                                                                  # ↩
    assert (home / "Downloads" / "hop-dong.pdf").is_file()


def test_the_newest_download_is_then_that_file(home):
    put(home / "Downloads" / "moi.jpg")
    say("file tải về gần nhất là gì")
    assert [f.name for f in say("gửi luôn file đó cho tôi").files] == ["moi.jpg"]


def test_a_new_folder_is_renamed_and_thrown_away(home):
    say("tạo thư mục game tetris ngoài desktop")
    say("sửa lại thành Game Xếp Hình")
    assert (home / "Desktop" / "Game Xếp Hình").is_dir() and not (home / "Desktop" / "game tetris").exists()
    reply = say("xóa folder mới tạo đi")
    assert (home / "Desktop" / "Game Xếp Hình").is_dir() and "thùng rác" in reply
    tap(reply)
    assert not (home / "Desktop" / "Game Xếp Hình").exists()


def test_it_means_nothing_after_something_else(home):
    put(home / "Downloads" / "a.pdf")
    say("gửi tôi file mới nhất trong downloads")
    say("mở nhạc chill")
    say("30 phút nữa tắt máy")
    assert folders.natural("xoá nó đi", quick.Context("telegram", 1, 1)) is None


def test_something_else_in_the_same_tick_of_the_clock(home, monkeypatch):
    """The clock of Windows moves every 16 ms: the file and what came after it can have the same time."""
    ctx, path = quick.Context("telegram", 1, 1), home / "Downloads" / "a.pdf"
    put(path)
    folders.remember(ctx, path, "sent")
    at = next(iter(folders._read_json(folders._last_path()).values()))["at"]
    monkeypatch.setattr(folders.activity, "recent", lambda _ctx: [{"at": at}])
    assert folders.last(ctx) is None


# ------------------------------------------------------------------ renaming, moving
def test_rename_keeps_the_ending_and_overwrites_nothing(home):
    put(home / "Desktop" / "bao cao.docx", "một")
    put(home / "Desktop" / "Báo cáo quý 4.docx", "hai")
    reply = say("đổi tên file bao cao.docx ngoài desktop thành Báo cáo quý 4")
    assert (home / "Desktop" / "Báo cáo quý 4 (2).docx").read_text(encoding="utf-8") == "một" and "(2)" in reply
    assert (home / "Desktop" / "Báo cáo quý 4.docx").read_text(encoding="utf-8") == "hai"


@pytest.mark.parametrize("new", ["../ra ngoài", "a/b", "con:1", "C:\\Windows\\x"])
def test_a_name_is_only_a_name(home, new):
    put(home / "Desktop" / "a.txt")
    say(f"đổi tên file a.txt thành {new}")
    assert [p.name for p in (home / "Desktop").iterdir()] == ["a.txt"]


def test_move_and_copy(home):
    put(home / "Downloads" / "a.pdf")
    say("tạo thư mục Giấy tờ trong documents")
    say("copy file a.pdf vào thư mục giấy tờ")
    assert (home / "Documents" / "Giấy tờ" / "a.pdf").is_file() and (home / "Downloads" / "a.pdf").is_file()


def test_several_fit_the_user_picks(home):
    put(home / "Downloads" / "hoá đơn 1.pdf", age=5)
    put(home / "Downloads" / "hoá đơn 2.pdf", age=50)
    reply = say("chuyển file hoá đơn ra desktop")
    assert not any((home / "Desktop").iterdir()) and len(reply.buttons) == 2
    tap(reply, 1)
    assert [p.name for p in (home / "Desktop").iterdir()] == ["hoá đơn 2.pdf"]


@pytest.mark.parametrize("text", ["chuyển nó sang tiếng anh", "đổi tên hàm load thành read", "đổi tên hàng loạt ảnh trong download thành ngày chụp", "chuyển sang chế độ tối", "bỏ qua bài này", "đưa zalo lên màn hình"])
def test_words_that_look_like_file_work(home, text):
    assert folders.natural(text, quick.Context("telegram", 1, 1)) is None


# ------------------------------------------------------------------ throwing away
def test_throw_away_by_kind_asks_first(home):
    for n in ("f.zip", "g.zip", "a.jpg"):
        put(home / "Downloads" / n)
    put(home / "Downloads" / "sâu" / "h.zip")
    reply = say("xoá hết file zip trong download")
    assert "f.zip" in reply and "g.zip" in reply and "h.zip" not in reply and (home / "Downloads" / "f.zip").exists()
    done = tap(reply)
    assert sorted(p.name for p in (home / "Downloads").iterdir()) == ["a.jpg", "sâu"] and "2" in done
    assert "cũ" in tap(reply)                                                                   # a second tap does nothing


def test_throw_away_a_folder(home):
    put(home / "Desktop" / "trang-html" / "index.html")
    reply = say("xóa folder trang-html ngoài desktop đi")
    assert "trang-html" in reply and "1 file" in reply
    tap(reply)
    assert not (home / "Desktop" / "trang-html").exists()


@pytest.mark.parametrize("text", ["xoá thư mục desktop", "xoá hết file trong máy", "xoá folder documents đi", "xoá file .env trong download"])
def test_never_a_whole_place_or_a_secret(home, text):
    put(home / "Desktop" / "a.txt")
    put(home / "Downloads" / ".env")
    reply = say(text)
    assert not (reply and [c for row in reply.buttons for _l, c in row if c.startswith("/folder ok")])


def test_a_group_never_sees_files(home):
    put(home / "Downloads" / "a.pdf")
    assert quick.natural("trong download có gì", quick.Context("telegram", -5, 1, extra={"group": True})) is None or "a.pdf" not in str(
        quick.natural("trong download có gì", quick.Context("telegram", -5, 1, extra={"group": True})))


# ------------------------------------------------------------------ reading
@pytest.mark.parametrize("text", ["đọc file loi chuc ngoài desktop", "xem nội dung file loi chuc.txt", "file loi chuc ngoài desktop viết gì"])
def test_read_a_small_text(home, text):
    put(home / "Desktop" / "loi chuc.txt", "Chuc mung nam moi")
    assert "Chuc mung nam moi" in say(text)


def test_read_a_long_text_shows_the_beginning(home):
    put(home / "Desktop" / "dai.txt", "dòng chữ\n" * 2000)
    reply = say("đọc file dai.txt")
    assert len(reply) < 2500 and "còn" in reply


def test_find_takes_a_full_path(home):
    path = put(home / "Downloads" / "hop dong.pdf")
    command, arg = quick.find(f"/find {path}")
    assert [f.name for f in command.run(arg, quick.Context("telegram", 1, 1)).files] == ["hop dong.pdf"]
    put(home / "Downloads" / ".env")
    command, arg = quick.find(f"/find {home / 'Downloads' / '.env'}")
    assert not getattr(command.run(arg, quick.Context("telegram", 1, 1)), "files", [])


def test_a_script_that_makes_folders_says_so():
    from hub.agents.task.checks import effects
    assert effects("import os\nos.makedirs('x', exist_ok=True)")


# ------------------------------------------------------------------ the words in a small note
def test_changes_a_note_after_a_yes_and_gives_it_back(home):
    from hub import quick
    ctx = quick.Context("telegram", 41, 41)
    note = home / "Desktop" / "loi chuc.txt"
    note.write_text("Chuc mung nam moi", encoding="utf-8")
    assert "Chuc mung" in quick.natural("đọc file loi chuc ngoài desktop", ctx)
    asked = quick.natural("sửa lại thành chúc mừng năm mới 2027 có dấu", ctx)
    assert "Chúc mừng năm mới 2027" in asked and "có dấu" not in asked and note.read_text(encoding="utf-8") == "Chuc mung nam moi"
    def press(reply):
        command = reply.buttons[0][0][1]
        found, arg = quick.find(command)
        return found.run(arg, ctx)
    done = press(asked)
    assert note.read_text(encoding="utf-8") == "Chúc mừng năm mới 2027" and note.exists()
    press(done)
    assert note.read_text(encoding="utf-8") == "Chuc mung nam moi"
    press(quick.natural("thêm dòng an khang thịnh vượng vào file đó", ctx))
    assert note.read_text(encoding="utf-8") == "Chuc mung nam moi\nAn khang thịnh vượng\n"


def test_a_note_changed_meanwhile_is_left_alone(home):
    from hub import folders, quick
    ctx = quick.Context("telegram", 42, 42)
    note = home / "Desktop" / "a.txt"
    note.write_text("một", encoding="utf-8")
    quick.natural("đọc file a.txt ngoài desktop", ctx)
    command = quick.natural("sửa nội dung thành hai", ctx).buttons[0][0][1]
    note.write_text("ba", encoding="utf-8")
    assert not folders.folder_command(command.removeprefix("/folder "), ctx).ok and note.read_text(encoding="utf-8") == "ba"
