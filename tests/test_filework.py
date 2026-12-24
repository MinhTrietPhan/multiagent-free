"""/file: real small files in a temporary home; the source is never touched."""
import shutil
import subprocess
import zipfile

import pytest

from hub import filework, quick

pypdf, Image = pytest.importorskip("pypdf"), pytest.importorskip("PIL.Image")


@pytest.fixture
def home(monkeypatch, tmp_path):
    places = {n: [tmp_path / n] for n in ("Desktop", "Downloads")}
    for paths in places.values():
        paths[0].mkdir()
    monkeypatch.setattr("hub.find_files.roots", lambda: places)
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    return tmp_path


CTX = quick.Context("telegram", 7, 7)


def pdf(path, pages):
    writer = pypdf.PdfWriter()
    for n in range(pages):
        writer.add_blank_page(100 + n, 200)
    with path.open("wb") as file:
        writer.write(file)
    return path


def say(text):
    return quick.natural(text, CTX)


def upload(name, make):
    from hub.memory.store import data_dir
    folder = data_dir() / "uploads" / "7"
    folder.mkdir(parents=True, exist_ok=True)
    make(folder / name)
    return folder / name


def test_joins_and_splits_pdf(home):
    down = home / "Downloads"
    a, b = pdf(down / "a.pdf", 2), pdf(down / "b.pdf", 3)
    before = a.read_bytes()
    reply = say("gộp a.pdf và b.pdf")
    assert "5 trang" in reply and len(pypdf.PdfReader(str(reply.files[0])).pages) == 5 and a.read_bytes() == before and b.exists()
    reply = say("tách trang 2-3 của b.pdf")
    assert [int(p.mediabox.width) for p in pypdf.PdfReader(str(reply.files[0])).pages] == [101, 102]
    assert "không có trang" in say("tách trang 9 của b.pdf")


def test_the_newest_pdfs_of_a_place(home):
    pdf(home / "Downloads" / "x.pdf", 1), pdf(home / "Downloads" / "y.pdf", 1)
    assert "2 trang" in say("gộp 2 file pdf trong downloads")
    assert "Nói rõ" in say("gộp các file pdf trong downloads")                       # three by now: which?
    assert "cần ít nhất 5" in say("gộp 5 file pdf trong downloads")


def test_pictures(home):
    source = home / "Desktop" / "bìa sách.png"
    Image.new("RGBA", (3000, 1500), (255, 0, 0, 0)).save(source)
    reply = say("đổi ảnh bìa sách sang jpg")
    with Image.open(reply.files[0]) as made:
        assert made.format == "JPEG" and made.getpixel((5, 5)) == (255, 255, 255)      # transparent becomes white
    assert say("đổi ảnh bìa sách.png thành pdf").files[0].read_bytes()[:4] == b"%PDF"
    assert source.exists()


def test_the_file_that_was_just_sent(home):
    import random
    noise = Image.frombytes("RGB", (900, 900), random.Random(1).randbytes(900 * 900 * 3)).resize((2600, 2600))
    upload("photo.jpg", lambda p: noise.save(p, quality=98))
    reply = say("giảm dung lượng ảnh này")
    with Image.open(reply.files[0]) as made:
        assert max(made.size) == 1920
    assert "gửi file vào đây" in say("cắt video này từ 0:01 đến 0:02")


def test_a_caption_is_work_or_a_question(home):
    path = upload("photo.png", lambda p: Image.new("RGB", (50, 50)).save(p))
    assert "photo.jpg" in filework.for_upload("đổi ảnh này sang jpg", path, CTX)
    assert filework.for_upload("đổi sang jpg giúp tôi", path, CTX) is not None
    for question in ("ảnh này có gì", "đây là cây gì?", "tách trang 1 của file này", ""):
        assert filework.for_upload(question, path, CTX) is None


def test_zip_there_and_back(home):
    folder = home / "Desktop" / "Báo cáo"
    (folder / "phụ lục").mkdir(parents=True)
    (folder / "một.txt").write_text("1", encoding="utf-8")
    (folder / "phụ lục" / "hai.txt").write_text("2", encoding="utf-8")
    (folder / ".env").write_text("KEY=x", encoding="utf-8")
    reply = say("nén thư mục báo cáo lại")
    assert "2 file" in reply and "bí mật" in reply
    (home / "Desktop" / "Báo cáo.zip").rename(home / "Downloads" / "tai lieu gui.zip")
    assert "Đã giải nén" in say("giải nén tai lieu gui.zip")
    assert (home / "Downloads" / "tai lieu gui" / "Báo cáo" / "phụ lục" / "hai.txt").read_text(encoding="utf-8") == "2"


def test_a_zip_cannot_write_outside(home):
    with zipfile.ZipFile(home / "Downloads" / "ac y.zip", "w") as archive:
        archive.writestr("../../thoat.txt", "x")
    say("giải nén ac y.zip")
    assert not (home / "thoat.txt").exists() and not (home.parent / "thoat.txt").exists()


def test_several_fit_the_user_picks(home):
    for name in ("hoá đơn 1.png", "hoá đơn 2.png"):
        Image.new("RGB", (9, 9)).save(home / "Desktop" / name)
    reply = say("đổi ảnh hoá đơn sang jpg")
    assert "chọn một" in reply and len(reply.buttons) == 2
    found, arg = quick.find(reply.buttons[1][0][1])
    done = found.run(arg, CTX)
    assert "Đã đổi" in done and done.files[0].suffix == ".jpg"
    assert "đã cũ" in filework.file_command("lam 1 abcdef", CTX)


def test_nothing_is_overwritten(home):
    source = home / "Desktop" / "x bia.png"
    Image.new("RGB", (9, 9)).save(source)
    (home / "Desktop" / "x bia.jpg").write_text("của tôi", encoding="utf-8")
    assert say("đổi ảnh x bia.png sang jpg").files[0].name == "x bia (2).jpg"
    assert (home / "Desktop" / "x bia.jpg").read_text(encoding="utf-8") == "của tôi"


def test_what_is_heavy(home):
    (home / "Downloads" / "phim").mkdir()
    (home / "Downloads" / "phim" / "to.bin").write_bytes(b"0" * 3_000_000)
    (home / "Downloads" / "nho.bin").write_bytes(b"0" * 10)
    reply = say("file nào nặng nhất trong downloads")
    assert "2.9 MB · phim" in reply and reply.index("to.bin") < reply.index("nho.bin")


def test_opens_a_document_never_a_program(home, monkeypatch):
    opened = []
    monkeypatch.setattr("os.startfile", opened.append, raising=False)
    pdf(home / "Downloads" / "hợp đồng.pdf", 1)
    (home / "Downloads" / "hợp đồng.exe").write_bytes(b"MZ")
    assert "Đã gọi mở" in say("mở file hợp đồng") and opened == [str(home / "Downloads" / "hợp đồng.pdf")]


@pytest.mark.parametrize("text", ["nén lại đi", "đổi màu nút sang xanh", "đổi ảnh đại diện trong trang chủ sang png", "tách hàm này ra file riêng", "cắt video dài quá thì sao",
                                  "đừng nén thư mục báo cáo", "gộp hai nhánh git lại", "giảm giá ảnh cưới"])
def test_left_to_the_agents(home, text):
    assert filework.natural(text, CTX) is None


@pytest.mark.parametrize("text,seconds", [("cắt video buổi học từ 1:00 đến 2:30", (60, 150)), ("cắt video buổi học từ phút 1 đến phút 2", (60, 120)),
                                          ("cắt video buổi học từ giây 5 đến giây 20", (5, 20)), ("cắt video buổi học từ 1:02:03 đến 1:02:10", (3723, 3730))])
def test_times(text, seconds):
    op, parts = filework.read(text)
    assert op == "cat" and parts["what"] == "buoi hoc" and (filework._moment(parts, "a"), filework._moment(parts, "b")) == seconds


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="no ffmpeg")
def test_cuts_a_video_and_takes_its_sound(home):
    source = home / "Desktop" / "buổi học.mp4"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=duration=4:size=160x120:rate=10", "-f", "lavfi", "-i", "sine=duration=4", "-pix_fmt", "yuv420p", str(source)],
                   check=True, timeout=60, stdin=subprocess.DEVNULL)
    made = say("cắt video buổi học.mp4 từ giây 1 đến giây 3").files[0]
    length = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(made)], capture_output=True, text=True, timeout=60).stdout
    assert 1.8 < float(length) < 2.3
    made.unlink()
    assert say("tách nhạc từ video buổi học.mp4").files[0].suffix == ".mp3"
