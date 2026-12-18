"""/alerts: what is announced, once, and when it stays quiet (no network, no model, no real battery)."""
import time
from datetime import datetime, timedelta

import pytest
from hub import alerts, background, calendar_feed, mailbox, quick
from test_mail_calendar import Box, mail

NOW = datetime(2026, 12, 15, 9, 0)
CTX = quick.Context("telegram", 5, 5)


def ics(start, title, extra=""):
    return f"BEGIN:VEVENT\nUID:{title}\nSUMMARY:{title}\nDTSTART{start}\n{extra}END:VEVENT\n"


@pytest.fixture
def calendar(monkeypatch):
    monkeypatch.setenv("HUB_CALENDAR_ICS", "https://x.example/secret.ics")
    texts = []
    monkeypatch.setattr(calendar_feed, "_texts", lambda download=None: ["\n".join(texts)])
    return texts


def only(kind):
    return {kind: alerts.LOOKS[kind]}


def test_event_is_announced_once_before_it_starts(calendar):
    calendar += [ics(":20261215T092500", "Họp phòng"), ics(":20261215T110000", "Ăn trưa"), ics(";VALUE=DATE:20261215", "Sinh nhật")]
    said = alerts.due(NOW, only("lich"))
    assert len(said) == 1 and "Còn 25 phút" in said[0] and "Họp phòng" in said[0]
    assert alerts.due(NOW + timedelta(minutes=2), only("lich")) == []
    assert "Ăn trưa" in alerts.due(NOW + timedelta(minutes=95), only("lich"))[0]


def test_event_is_announced_in_quiet_hours(calendar):
    calendar.append(ics(":20261215T062000", "Ra sân bay"))
    assert "Ra sân bay" in alerts.due(NOW.replace(hour=6), only("lich"))[0]


def test_only_mail_the_user_waits_for(monkeypatch):
    box = Box({b"7": mail("Cũ", "x")})
    monkeypatch.setattr(mailbox, "_connect", lambda: box)
    monkeypatch.setattr(mailbox, "configured", lambda: True)
    assert alerts.due(NOW, only("thu")) == [] and not box.calls                    # no word chosen: the mailbox is not opened
    alerts.alerts_command("thư cô lan, học phí", CTX)
    later = [NOW + timedelta(minutes=10 * i) for i in range(1, 6)]
    assert alerts.due(later[0], only("thu")) == []                                 # what was there before is not news
    box.mails |= {b"8": mail("Thực đơn", "x"), b"9": mail("Giảm giá", "x", "shop@x.example"),
                  b"10": mail("Nộp HỌC PHÍ tháng 12", "x", "ketoan@x.example")}
    said = alerts.due(later[1], only("thu"))
    assert len(said) == 1 and "Thực đơn" in said[0] and "HỌC PHÍ" in said[0] and "Giảm giá" not in said[0]
    assert alerts.due(later[2], only("thu")) == []


def test_mail_trouble_is_said_once(monkeypatch):
    def refuse():
        raise mailbox.MailError("từ chối đăng nhập")
    monkeypatch.setattr(mailbox, "_connect", refuse)
    monkeypatch.setattr(mailbox, "configured", lambda: True)
    alerts.alerts_command("thư cô Lan", CTX)
    assert "từ chối" in alerts.due(NOW, only("thu"))[0]
    assert alerts.due(NOW + timedelta(minutes=10), only("thu")) == []


def test_battery_once_until_charged():
    level = {"battery": 18, "charging": False}
    look = {"pin": lambda n, c, s: alerts._battery(n, c, s, lambda: level)}
    at = iter(NOW + timedelta(minutes=5 * i) for i in range(9))
    assert "18%" in alerts.due(next(at), look)[0]
    level["battery"] = 12
    assert alerts.due(next(at), look) == []
    level.update(battery=60, charging=True)
    assert alerts.due(next(at), look) == []
    level.update(battery=19, charging=False)
    assert "19%" in alerts.due(next(at), look)[0]
    level.update(battery=None)                                                     # a desktop computer
    assert alerts.due(next(at), look) == []


def test_disk_once_until_space_is_back():
    drives = [["C:", 8.0, 280.0], ["D:", 90.0, 200.0], ["E:", 5.0, 16.0]]
    look = {"o dia": lambda n, c, s: alerts._disks(n, c, s, lambda: drives)}
    said = alerts.due(NOW, look)
    assert len(said) == 1 and "C:" in said[0]                                      # 5 of 16 GB free is not almost full
    assert alerts.due(NOW + timedelta(hours=1), look) == []
    drives[0][1] = 40.0
    alerts.due(NOW + timedelta(hours=2), look)
    drives[0][1] = 3.0
    assert alerts.due(NOW + timedelta(hours=3), look)


def test_quiet_hours_daily_limit_and_interval():
    calls = []
    look = {"pin": lambda *_a: (calls.append(1) or ["x"], {})}
    assert alerts.due(NOW.replace(hour=23), look) == [] and alerts.due(NOW.replace(hour=6), look) == [] and not calls
    assert alerts.due(NOW, look) == ["x"] and alerts.due(NOW + timedelta(seconds=30), look) == []
    for i in range(1, 40):
        alerts.due(NOW + timedelta(minutes=3 * i), look)
    assert len(calls) == alerts.MAX_PER_DAY
    assert alerts.due(NOW + timedelta(days=1), look) == ["x"]


def test_one_broken_look_does_not_stop_the_others():
    def broken(*_a):
        raise RuntimeError("boom")
    assert alerts.due(NOW, {"lich": broken, "pin": lambda *_a: (["còn lại"], {})}) == ["còn lại"]


def test_command_and_sentences():
    text = alerts.alerts_command("", CTX)
    assert "Giờ im lặng: 22h–7h" in text and text.buttons
    assert all(len(f"q|{command}".encode()) <= 64 for row in text.buttons for _label, command in row)
    assert "🔕 Pin" in alerts.alerts_command("tắt pin", CTX) and "✅ Pin" in alerts.alerts_command("bật pin", CTX)
    alerts.alerts_command("lịch 15", CTX)
    alerts.alerts_command("ổ đĩa 20", CTX)
    alerts.alerts_command("im 23h-6h", CTX)
    kept = alerts.settings()
    assert (kept["minutes"], kept["free_gb"], kept["quiet"]) == (15, 20, [23, 6])
    assert alerts.alerts_command("im tắt", CTX) and alerts.settings()["quiet"] == []
    assert alerts.alerts_command("linh tinh", CTX) == alerts.HELP
    assert "🔕 Pin" in quick.natural("tắt báo pin đi", CTX)
    quick.natural("báo tôi khi có thư từ cô Lan", CTX)
    assert "cô Lan" in quick.natural("báo cho tôi khi có mail về Học phí.", CTX)
    assert alerts.settings()["words"] == ["cô Lan", "Học phí"]
    assert alerts.natural("báo tôi khi có kết quả", CTX) is None
    group = quick.Context("telegram", -100, 5)
    assert "chat riêng" in next(c for c in quick.COMMANDS if c.name == "alerts").run("", group)


def test_slow_sources_do_not_hold_back_the_others(monkeypatch):
    def slow(_now):
        time.sleep(0.3)
        return [background.Event("t", "thư")]
    monkeypatch.setattr(background, "SOURCES", [lambda _now: [background.Event("t", "nhắc")]])
    monkeypatch.setattr(background, "SLOW", [slow])
    assert [e.text for e in background.collect(NOW)] == ["nhắc"]
    background._slow_thread.join(5)
    monkeypatch.setattr(background, "SLOW", [])
    assert [e.text for e in background.collect(NOW)] == ["nhắc", "thư"]
    assert [e.text for e in background.collect(NOW)] == ["nhắc"]
