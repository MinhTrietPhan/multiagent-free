"""Screenshot, apps and files: all against fakes; nothing is opened, no real folder is read."""
import os
import time

import pytest
from hub import desktop, find_files, pc, quick

APPS = [{"name": "Word 2016", "id": "W"}, {"name": "WordPad", "id": "P"}, {"name": "Zalo", "id": "Z"},
        {"name": "Uninstall Zalo", "id": "U"}, {"name": "Calculator", "id": "C"}, {"name": "Google Chrome", "id": "G"},
        {"name": "Git Bash", "id": "B"}, {"name": "Git GUI", "id": "I"}]
TELEGRAM = quick.Context("telegram", 5, 5)
GROUP = quick.Context("telegram", -100, 5)


class Shot:
    def save(self, target, format):
        target.write_bytes(b"png")


def test_screenshot_is_a_file_and_old_ones_go():
    reply = desktop.screen_command("", TELEGRAM, grab=Shot)
    assert reply.files[0].is_file() and reply.buttons
    folder = reply.files[0].parent
    for i in range(15):
        (folder / f"man-hinh-20200101-0000{i:02d}.png").write_bytes(b"x")
    desktop.take_screenshot(Shot)
    assert len(list(folder.glob("*.png"))) == desktop.KEEP_SHOTS

    def locked():
        raise OSError("screen grab failed")
    assert "Không chụp được" in desktop.screen_command("", TELEGRAM, grab=locked)


@pytest.mark.parametrize("text, ours", [
    ("chụp màn hình", True), ("chụp màn hình máy tính giúp tôi", True), ("cho tôi xem màn hình", True),
    ("gửi cho tôi ảnh màn hình hiện tại", True), ("bé đang xem gì?", True),
    ("chụp màn hình trang vnexpress.net", False), ("sửa lỗi màn hình", False), ("màn hình game bị đen", False),
])
def test_screen_sentences(monkeypatch, text, ours):
    monkeypatch.setattr(desktop, "screen_command", lambda *_a: "chụp")
    assert (desktop.natural_screen(text, TELEGRAM) == "chụp") is ours


def test_private_things_are_refused_in_a_group(monkeypatch):
    for name in ("/screen", "/find cccd"):
        command, arg = quick.find(name)
        assert "chat riêng" in command.run(arg, GROUP)
    monkeypatch.setattr(desktop, "screen_command", lambda *_a: "chụp")
    monkeypatch.setattr(desktop, "installed_apps", lambda **_k: [])
    assert quick.natural("chụp màn hình", TELEGRAM) == "chụp" and quick.natural("chụp màn hình", GROUP) is None


def test_app_matching_and_launch():
    started = []
    start = lambda app: started.append(app["id"]) or ""  # noqa: E731
    assert "Word 2016" in desktop.app_command("word", TELEGRAM, APPS, start)
    assert "Calculator" in desktop.app_command("máy tính bỏ túi", TELEGRAM, APPS, start)
    assert started == ["W", "C"]
    assert "Không thấy" in desktop.app_command("photoshop", TELEGRAM, APPS, start)
    assert desktop.match_apps("zalo", APPS)[0][1]["id"] == "Z" and len(desktop.match_apps("zalo", APPS)) == 1
    argv = []
    monkey = lambda a, **_k: argv.append(a)  # noqa: E731
    assert desktop.launch({"id": "X & calc"}, popen=monkey) == "" and isinstance(argv[0], list)


@pytest.mark.parametrize("text, app", [
    ("mở word", "W"), ("mở giúp tôi zalo", "Z"), ("mở ứng dụng zalo nhé", "Z"), ("bật chrome", "G"),
    ("mở gmail", None), ("mở youtube", None), ("mở file word", None), ("mở bài hát let it go", None),
    ("mở word thế nào", None), ("mở project git bash", None), ("bật đèn", None),
])
def test_app_sentences(text, app):
    started = []
    reply = desktop.natural_app(text, TELEGRAM, APPS, lambda a: started.append(a["id"]) or "")
    assert (started == [app] and "Đã mở" in reply) if app else (reply is None and not started)


def test_pc_switch(monkeypatch):
    monkeypatch.setenv("HUB_PC", "0")
    assert "HUB_PC=0" in desktop.app_command("word", TELEGRAM, APPS) and "HUB_PC=0" in desktop.screen_command("", TELEGRAM)
    assert desktop.natural_app("mở word", TELEGRAM, APPS) is None
    assert "HUB_PC=0" in desktop.media_command("next", TELEGRAM)


def test_media_buttons(monkeypatch):
    from hub import opener
    pressed = []
    monkeypatch.setattr(opener, "press_media", lambda a, n: pressed.append((a, n)) or "")
    monkeypatch.setattr(pc, "do", lambda a: pressed.append(a) or "ok")
    assert desktop.media_command("pause", TELEGRAM) and desktop.media_command("up", TELEGRAM)
    desktop.media_command("lock", TELEGRAM)
    assert pressed == [("play_pause", 1), ("volume_up", 3), "lock"] and "Dùng" in desktop.media_command("x", TELEGRAM)


@pytest.fixture
def places(tmp_path):
    downloads, documents = tmp_path / "Downloads", tmp_path / "Documents"
    (documents / "nha" / "node_modules").mkdir(parents=True)
    downloads.mkdir()
    for i, path in enumerate([downloads / "Hợp_đồng thuê nhà.pdf", documents / "nha" / "hop-dong-cu.docx",
                              documents / ".env", documents / "nha" / "node_modules" / "hợp đồng.pdf",
                              downloads / "ảnh bé.jpg"]):
        path.write_bytes(b"x" * 2000)
        os.utime(path, (time.time() - 1000 + i, time.time() - 1000 + i))
    return {"Downloads": [downloads], "Documents": [documents]}


def test_find_lists_then_sends_by_button(places):
    reply = find_files.find_command("hợp đồng", TELEGRAM, places)
    assert "2 file khớp" in reply and "node_modules" not in reply and len(reply.buttons) == 2
    assert all(len(("q|" + c).encode()) <= 64 for row in reply.buttons for _l, c in row)
    command, arg = quick.find(reply.buttons[0][0][1])
    sent = command.run(arg, TELEGRAM)
    assert sent.files[0].name == "hop-dong-cu.docx"
    assert "đã cũ" in find_files.find_command("gui 1 aaaaaa", TELEGRAM, places)


def test_find_sends_one_clear_match_and_newest(places):
    sent = find_files.find_command("gửi tôi file hợp đồng trong Downloads", TELEGRAM, places, send=True)
    assert sent.files[0].name == "Hợp_đồng thuê nhà.pdf"
    newest = find_files.find_command("gửi tôi file mới nhất trong Downloads", TELEGRAM, places, send=True)
    assert newest.files[0].name == "ảnh bé.jpg"
    assert "Không thấy" in find_files.find_command("xyz", TELEGRAM, places)
    assert "Dùng" in find_files.find_command("", TELEGRAM, places)


def test_secret_files_are_never_listed_or_sent(places):
    assert "Không thấy" in find_files.find_command(".env", TELEGRAM, places)
    assert "Từ chối" in find_files._send(places["Documents"][0] / ".env", TELEGRAM)


def test_big_files_are_refused_for_telegram_only(places, monkeypatch):
    monkeypatch.setattr(find_files, "MAX_SEND", 100)
    path = places["Downloads"][0] / "ảnh bé.jpg"
    assert "quá giới hạn" in find_files._send(path, TELEGRAM)
    assert find_files._send(path, quick.Context("cli")).files == [path]


@pytest.mark.parametrize("text, ours", [
    ("gửi tôi file hợp đồng trong Downloads", True), ("tìm file hợp đồng trong downloads", True),
    ("gửi cho mình file hợp đồng", True), ("tìm file config trong project", False), ("tìm file main.py", False),
    ("gửi tôi danh sách việc hôm nay", False), ("tìm file nào xử lý đăng nhập?", False), ("gửi file", False),
])
def test_find_sentences(monkeypatch, text, ours):
    monkeypatch.setattr(find_files, "find_command", lambda *_a, **_k: "tìm")
    assert (find_files.natural(text, TELEGRAM) == "tìm") is ours


@pytest.mark.parametrize("event, args", [
    ("subprocess.Popen", ("rundll32.exe", ["rundll32.exe", "user32.dll,LockWorkStation"])),
    ("subprocess.Popen", ("shutdown", ["shutdown", "/s", "/t", "60"])),
    ("subprocess.Popen", (None, '"C:\\Windows\\explorer.exe" shell:AppsFolder\\Zalo')),
    ("subprocess.Popen", ("powershell.exe", ["powershell.exe", "-Command", pc._PAUSE])),
    ("webbrowser.open", ("https://example.com",)), ("ctypes.dlsym", (None, "keybd_event")),
])
def test_the_suite_cannot_touch_this_computer(event, args):
    """Only made-up events here: if the guard broke, calling the real thing would lock or switch off the computer."""
    from hub.evals.fake_pc import leave_the_computer_alone
    with pytest.raises(RuntimeError, match="for real"):
        leave_the_computer_alone(event, args)
    leave_the_computer_alone("subprocess.Popen", ("git", ["git", "status"]))


def test_usual_folders_open_and_others_do_not(tmp_path, monkeypatch):
    monkeypatch.setattr(desktop.Path, "home", lambda: tmp_path)
    (tmp_path / "Downloads").mkdir()
    opened = []
    assert "Downloads" in desktop.open_folder("thư mục tải về", opened.append) and opened == [str(tmp_path / "Downloads")]
    assert desktop.open_folder("thư mục bí mật", opened.append) is None and desktop.open_folder("word", opened.append) is None
