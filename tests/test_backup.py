"""/backup: what is in a copy, what never is, and getting it back."""
import json
import re
import sqlite3
import tracemalloc
import zipfile
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from hub import backup, quick
from hub.memory.store import data_dir

NOW = datetime(2026, 12, 15, 9, 0)
CTX = quick.Context("telegram", 5, 5)
SRC = Path(backup.__file__).parent


def keep(root, text):
    """A line in a file of the user that a copy must hold."""
    root.mkdir(parents=True, exist_ok=True)
    with (root / "notes.jsonl").open("a", encoding="utf-8") as out:
        out.write(text + "\n")


@pytest.fixture
def data():
    root = data_dir()
    keep(root, "wifi ở sau tủ")
    (root / "skills" / "bao-gia").mkdir(parents=True)
    (root / "skills" / "bao-gia" / "SKILL.md").write_text("cách làm", encoding="utf-8")
    for secret in ("mcp.json", ".env", "player-profile/Cookies", "web-profile/Login Data", "egress.jsonl"):
        (root / secret).parent.mkdir(exist_ok=True)
        (root / secret).write_text("token", encoding="utf-8")
    with closing(sqlite3.connect(root / "hub.sqlite3")) as db:
        db.execute("create table t(x)")
        db.execute("insert into t values (1)")
        db.commit()
    return root


def rows(root):
    with closing(sqlite3.connect(root / "hub.sqlite3")) as db:
        return [r[0] for r in db.execute("select x from t")]


def test_copy_holds_the_data_and_no_secret(data):
    text = backup.backup_command("", CTX, NOW)
    path = backup.copies()[0]
    assert "Đã sao lưu" in text and str(path) in text
    assert set(zipfile.ZipFile(path).namelist()) == {"hub.sqlite3", "notes.jsonl", "skills/bao-gia/SKILL.md", "manifest.json"}
    assert not [p for p in path.parent.iterdir() if p.suffix != ".zip"]


def test_restore_asks_then_brings_back_and_can_be_undone(data):
    backup.backup_command("", CTX, NOW)
    keep(data, "ghi sau")
    open_elsewhere = sqlite3.connect(data / "hub.sqlite3")                          # the running bot
    open_elsewhere.execute("insert into t values (2)")
    open_elsewhere.commit()
    asked = backup.backup_command("khôi phục 1", CTX, NOW)
    assert "Khôi phục bản" in asked and rows(data) == [1, 2]                        # nothing happens before the yes
    command = asked.buttons[0][0][1]
    assert len(f"q|{command}".encode()) <= 64
    done = backup.backup_command(command.removeprefix("/backup "), CTX, NOW + timedelta(hours=1))
    assert "Đã khôi phục 3 file" in done and rows(data) == [1]
    assert open_elsewhere.execute("select count(*) from t").fetchone() == (1,)
    open_elsewhere.close()
    assert "ghi sau" not in (data / "notes.jsonl").read_text(encoding="utf-8")
    assert (data / "mcp.json").read_text() == "token"
    newest = backup.copies()[0]
    assert "truoc-khoi-phuc" in newest.name
    undo = backup.backup_command("khôi phục 1", CTX).buttons[0][0][1].removeprefix("/backup ")
    assert "Đã khôi phục" in backup.backup_command(undo, CTX, NOW + timedelta(hours=2)) and rows(data) == [1, 2]


@pytest.mark.parametrize("name", ["../evil.txt", "mcp.json", "C:/x.txt", "skills/../../evil.txt", "/etc/x"])
def test_strange_or_damaged_copies_change_nothing(data, name):
    path = backup.folder() / "agent-hub-20261201-000000.zip"
    with zipfile.ZipFile(path, "w") as out:
        out.writestr(name, "x")
        out.writestr("manifest.json", json.dumps({"files": {name: "0"}}))
    assert "file lạ" in backup.backup_command("dong-y 20261201-000000", CTX, NOW)
    with zipfile.ZipFile(path, "w") as out:
        out.writestr("notes.jsonl", "x")
        out.writestr("manifest.json", json.dumps({"files": {"notes.jsonl": "0"}}))
    assert "bị hỏng" in backup.backup_command("dong-y 20261201-000000", CTX, NOW)
    path.write_text("không phải zip", encoding="utf-8")
    assert "Không làm được" in backup.backup_command("khôi phục 1", CTX, NOW)
    assert "wifi" in (data / "notes.jsonl").read_text(encoding="utf-8") and len(backup.copies()) == 1


def test_weekly_copy(data, monkeypatch, tmp_path):
    assert backup.due(NOW) == [] and len(backup.copies()) == 1
    assert backup.due(NOW + timedelta(days=6)) == [] and len(backup.copies()) == 1
    assert backup.due(NOW + timedelta(days=7)) == [] and len(backup.copies()) == 2
    (tmp_path / "file").write_text("x")
    monkeypatch.setenv("HUB_BACKUP_DIR", str(tmp_path / "file"))                     # cannot be a folder
    later = NOW + timedelta(days=15)
    assert "Chưa sao lưu được" in backup.due(later)[0]
    assert backup.due(later + timedelta(hours=1)) == []
    assert backup.due(later + timedelta(days=1))
    monkeypatch.setenv("HUB_BACKUP_DIR", "off")
    assert backup.due(later + timedelta(days=9)) == [] and "đang tắt" in backup.backup_command("", CTX)


def test_nothing_to_copy_is_not_an_error():
    assert backup.due(NOW) == [] and backup.copies() == []
    assert "chưa có dữ liệu" in backup.backup_command("", CTX, NOW)


def test_place_is_another_drive_or_the_one_chosen(monkeypatch):
    monkeypatch.delenv("HUB_BACKUP_DIR")
    mine = data_dir().resolve().drive or "C:"
    monkeypatch.setattr("hub.status.fixed_drives", lambda: [(mine, 50.0, 100.0), ("Q:", 50.0, 100.0)])
    assert "vẫn nằm trong máy này" in backup.same_disk_note(backup.folder())
    if backup.os.name == "nt":
        assert str(backup.folder()) == "Q:\\AgentHubBackup"
    monkeypatch.setenv("HUB_BACKUP_DIR", str(data_dir() / "x"))
    keep(data_dir(), "a")
    assert "nằm trong chính thư mục" in backup.backup_command("", CTX, NOW)


def test_list_send_and_sentence(data):
    assert "Đã sao lưu" in quick.natural("sao lưu dữ liệu hub giúp tôi", CTX)
    assert backup.natural("sao lưu ảnh sang ổ D", CTX) is None
    assert "1. " in backup.backup_command("xem", CTX) and backup.backup_command("gửi", CTX).files == [backup.copies()[0]]


def test_every_data_file_is_kept_or_left_out_on_purpose():
    """A new store must be added to KEEP, or here when losing it does not matter."""
    left_out = {"activity.json", "alerts_state.json", "programs.json", "auto_pending.json", "backup_state.json", "cache.sqlite3", "checkpoints.sqlite3",
                "chrome_tab.json", "docs_index.sqlite3", "docs_last.json", "egress.jsonl", "find_last.json", "file_pending.json", "file_last.json", "folder_pending.json", "reminders_removed.json",
                "guard.json",         # the PIN: a copy could be sent to the chat, and an old one would bring back an old PIN
                "mcp-tools.json", "mcp.json", "mcp-logins.json",            # tokens
                "pc_eyes.json", "pc_last.json", "pc_watches.json", "player_last.json", "prices.json", "reminders_recent.json", "research_last.json", "saved_last.json", "schedule_inbox.json", "usage.sqlite3", "videos.json", "watches.json",
                    "ended.json", "script_state.json",          # how the last runs of programs and scripts ended
                    "web.json",           # the address of the chat window that is open now
                    "web_last.json",
                "youtube_lists.json",
                    "retention_last.json", "viral_last.json", "niche_channels.json"}
    named = set()
    for path in SRC.rglob("*.py"):
        named |= set(re.findall(r'data_dir\(\) / "([\w.-]+\.(?:jsonl?|sqlite3|csv|md))"', path.read_text(encoding="utf-8")))
    assert named - left_out - set(backup.KEEP) == set()


def test_a_large_history_is_copied_and_comes_back(data, monkeypatch):
    monkeypatch.setattr(backup, "MAX_FILE", 1000)                       # hub.sqlite3 is larger
    assert "Đã sao lưu" in backup.backup_command("", CTX, NOW)
    with closing(sqlite3.connect(data / "hub.sqlite3")) as db:
        db.execute("delete from t")
        db.commit()
    assert "Đã khôi phục" in backup.backup_command(f"dong-y {NOW:%Y%m%d-%H%M%S}", CTX, NOW + timedelta(hours=1)) and rows(data) == [1]


def test_a_copy_that_fails_leaves_nothing_behind(data, monkeypatch):
    def bad(*_a):
        raise backup.BackupError("hỏng")
    monkeypatch.setattr(backup, "_check", bad)
    assert "Không làm được" in backup.backup_command("", CTX, NOW)
    assert not list(backup.folder().iterdir())


def test_a_copy_is_checked_without_holding_it_in_memory(data, monkeypatch):
    with (data / "expenses.csv").open("wb") as out:
        for _ in range(48):
            out.write(b"0123456789abcdef" * 65536)
    tracemalloc.start()
    try:
        backup.create(NOW)
        backup.restore(backup.copies()[0], NOW + timedelta(hours=1))
        assert tracemalloc.get_traced_memory()[1] < 24 * 2**20
    finally:
        tracemalloc.stop()
