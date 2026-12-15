"""/video: the bridge to an outside tool, with a tiny Python script as the tool."""
import os
import sys
import time
from datetime import datetime, timedelta

import pytest
from hub import background, quick, video

CTX = quick.Context("telegram", 7, 7)


@pytest.fixture
def tool(tmp_path, monkeypatch):
    script = tmp_path / "make video.py"

    def write(body, template='--topic "{input}" --out "{output}"'):
        script.write_text("import sys, os, time\nargs = dict(zip(sys.argv[1::2], sys.argv[2::2]))\n" + body, encoding="utf-8")
        monkeypatch.setenv("HUB_VIDEO_COMMAND", f'"{sys.executable}" "{script}" {template}')
    return write


def finished(tries=100):
    for _ in range(tries):
        if all(j["state"] != "running" for j in video._load()):
            return [e for e in background.collect() if "🎬" in e.title]
        time.sleep(0.1)
    raise AssertionError("the job did not end")


def test_not_set_up(monkeypatch):
    monkeypatch.delenv("HUB_VIDEO_COMMAND", raising=False)
    assert "HUB_VIDEO_COMMAND" in video.video_command("mèo con", CTX) and video.due() == []


def test_file_is_delivered_once_and_the_topic_is_one_argument(tool, monkeypatch):
    monkeypatch.setenv("GOOGLE_API_KEY", "bi-mat")
    tool("open(args['--out'], 'w', encoding='utf-8').write(args['--topic'] + '|' + os.environ.get('GOOGLE_API_KEY', 'khong co'))")
    topic = 'mèo con" --out "C:/x & del *'
    assert "Đang làm video" in video.video_command(topic, CTX)
    (event,) = finished()
    assert event.chat_id == 7 and "đã xong" in event.text
    assert event.text.files[0].read_text(encoding="utf-8") == f"{topic}|khong co"           # no hub keys for the tool
    assert finished() == []
    job = video._load()[0]
    assert video.video_command(f"gửi {job['id']}", CTX).files and job["id"] in video.video_command("", CTX)


def test_failure_shows_the_end_of_the_log(tool):
    tool("print('thiếu font chữ'); sys.exit(3)")
    video.video_command("mèo", CTX)
    (event,) = finished()
    assert "công cụ báo lỗi" in event.text and "thiếu font chữ" in event.text


def test_output_folder_of_the_tool(tool, tmp_path, monkeypatch):
    out = tmp_path / "kết quả"
    out.mkdir()
    old = out / "cu.mp4"
    old.write_bytes(b"old")
    os.utime(old, (time.time() - 9000,) * 2)
    monkeypatch.setenv("HUB_VIDEO_OUTPUT", str(out))
    tool(f"open(r'{out / 'moi.mp4'}', 'w').write('x')", template='--topic "{input}"')
    video.video_command("mèo", CTX)
    (event,) = finished()
    assert event.text.files[0].name == "moi.mp4"


def test_one_at_a_time_and_stop(tool):
    tool("time.sleep(60)")
    video.video_command("dài", CTX)
    assert "Đang làm một video khác" in video.video_command("nữa", CTX)
    assert "Đã dừng" in video.video_command("dừng", CTX)
    assert finished() == [] and video._load()[0]["state"] == "stopped"
    assert "Không có video" in video.video_command("dừng", CTX)


def test_broken_command_and_lost_job(monkeypatch):
    monkeypatch.setenv("HUB_VIDEO_COMMAND", '"Z:\\khong-co\\tool.exe" "{input}"')
    assert "Không chạy được" in video.video_command("mèo", CTX) and video._load() == []
    video._save([{"id": "abcdef", "topic": "x", "started": (datetime.now() - timedelta(hours=5)).isoformat(timespec="seconds"),
                  "state": "running", "output": "none.mp4", "chat_id": 1, "told": False, "owner": -1}])
    (_job, text), = video.due()
    assert "bị đóng giữa chừng" in text


def test_command_survives_the_env_file_and_doctor_checks_it(tmp_path, monkeypatch):
    from dotenv import dotenv_values
    from hub import doctor, settings_api
    command = f'"{sys.executable}" "D:\\tools\\new video.py" --topic "{{input}}" --out "{{output}}"'
    env = tmp_path / ".env"
    env.write_text("", encoding="utf-8")
    monkeypatch.setattr(settings_api, "env_path", lambda: env)
    monkeypatch.setenv("HUB_VIDEO_COMMAND", "")                                  # restored after the test
    settings_api.save_env({"HUB_VIDEO_COMMAND": command})
    assert dotenv_values(env)["HUB_VIDEO_COMMAND"] == command
    env.write_text(f"HUB_VIDEO_COMMAND='{command}'\n", encoding="utf-8")         # written by hand, as SETUP says
    assert dotenv_values(env)["HUB_VIDEO_COMMAND"] == command and "='\"D:" in video.SETUP
    assert ("✅", "/video: đã nối công cụ") in doctor.check_daily()
    monkeypatch.setenv("HUB_VIDEO_COMMAND", '"Z:\\khong-co.exe" x')
    assert any(level == doctor.FAIL and "không tìm thấy" in text for level, text in doctor.check_daily())


def test_doctor_never_shows_the_private_values(monkeypatch):
    from hub import doctor
    monkeypatch.setenv("HUB_MAIL_USER", "ai-do@example.com")
    monkeypatch.setenv("HUB_MAIL_PASSWORD", "mat-khau-app")
    monkeypatch.setenv("HUB_CALENDAR_ICS", "https://example.com/private-abc/basic.ics")
    shown = str(doctor.check_daily())
    assert "/mail: đã đặt" in shown and "/calendar: đã đặt" in shown
    assert not any(secret in shown for secret in ("ai-do", "mat-khau-app", "private-abc"))
    assert "HUB_CALENDAR_ICS" not in video._environment() and "HUB_MAIL_PASSWORD" not in video._environment()
