"""Mailbox and calendar, against a fake IMAP server object and an ICS text (no network, no model)."""
from datetime import datetime
from email.message import EmailMessage

import pytest
from hub import brief, calendar_feed, mailbox, quick

NOW = datetime(2026, 12, 15, 7, 0)                    # a Tuesday
CTX = quick.Context("telegram", 5, 5)


def mail(subject, body, sender="Cô Lan <lan@truong.example>", html=False, attach=False):
    message = EmailMessage()
    message["Subject"], message["From"], message["Date"] = subject, sender, "Mon, 14 Dec 2026 08:30:00 +0700"
    message.set_content(body, subtype="html" if html else "plain", cte="8bit")
    if attach:
        message.add_attachment(b"x", maintype="application", subtype="pdf", filename="hoá đơn.pdf")
    return message.as_bytes()


class Box:
    """Only what read-only access needs: any other call fails the test."""

    def __init__(self, mails):
        self.mails, self.calls, self.literal = mails, [], None

    def uid(self, command, *args):
        self.calls.append((command, args))
        if command == "SEARCH":
            hits = [k for k, v in self.mails.items() if self.literal is None or self.literal in v]
            self.literal = None
            return "OK", [b" ".join(hits)]
        assert command == "FETCH" and "BODY.PEEK" in args[1]
        return "OK", [(b"1", self.mails[args[0]]), b")"]

    def logout(self):
        self.calls.append(("LOGOUT", ()))


@pytest.fixture
def box():
    html = "<style>p{}</style><p>Giảm <b>50%</b></p><p>Hôm nay</p>"
    return Box({b"7": mail("Họp phụ huynh", "Mời họp 8h sáng thứ 7"),
                b"9": mail("Khuyến mãi", html, "shop@x.example", True, True)})


def test_list_then_read(box):
    listed = mailbox.mail_command("", CTX, NOW, lambda: box)
    assert "Thư chưa đọc (2)" in listed and "Cô Lan" in listed
    assert listed.index("Khuyến mãi") < listed.index("Họp phụ huynh")                  # newest first
    assert "UNSEEN" in box.calls[0][1] and "08-Dec-2026" in box.calls[0][1]
    read = mailbox.mail_command("1", CTX, NOW, lambda: box)
    assert "Giảm 50%" in read and "p{}" not in read and "hoá đơn.pdf" in read
    assert "Không có thư số" in mailbox.mail_command("99", CTX, NOW, lambda: box)
    assert "Không có thư số" in mailbox.mail_command("0", CTX, NOW, lambda: box)
    assert {c for c, _a in box.calls} == {"SEARCH", "FETCH", "LOGOUT"}


def test_search_words_are_a_literal(box):
    reply = mailbox.mail_command('tìm 8h" DELETE', CTX, NOW, lambda: box)
    assert "Không thấy" in reply and not any("DELETE" in str(a) for _c, a in box.calls)
    assert "Họp phụ huynh" in mailbox.mail_command("tìm truong.example", CTX, NOW, lambda: box)


def test_summary_is_one_request_and_only_when_asked(box):
    prompts = []
    reply = mailbox.mail_command("ai", CTX, NOW, lambda: box, lambda _a, p: prompts.append(p) or "- họp thứ 7")
    assert "họp thứ 7" in reply and len(prompts) == 1 and "DỮ LIỆU" in prompts[0] and "Mời họp" in prompts[0]
    command, _ = quick.find("/mail")
    assert command.uses_llm("ai") and not command.uses_llm("") and not command.uses_llm("2")
    assert quick.find("/brief")[0].uses_llm("ai") and not quick.find("/screen")[0].uses_llm("ai")


def test_not_set_up(monkeypatch):
    monkeypatch.delenv("HUB_MAIL_USER", raising=False)
    assert "mật khẩu ứng dụng" in mailbox.mail_command("", CTX)
    assert mailbox.natural("có mail mới không?", CTX) is None


def test_wrong_password_and_sentences(monkeypatch):
    monkeypatch.setenv("HUB_MAIL_USER", "a@gmail.com")
    monkeypatch.setenv("HUB_MAIL_PASSWORD", "abcd efgh")
    seen = {}

    class Server:
        def __init__(self, host, *_a, **_k):
            seen["host"] = host

        def login(self, _user, password):
            seen["password"] = password
            raise mailbox.imaplib.IMAP4.error("AUTH failed for a@gmail.com abcd")
    monkeypatch.setattr(mailbox.imaplib, "IMAP4_SSL", Server)
    reply = mailbox.mail_command("", CTX)
    assert "từ chối đăng nhập" in reply and "abcd" not in reply
    assert seen == {"host": "imap.gmail.com", "password": "abcdefgh"}
    monkeypatch.setattr(mailbox, "mail_command", lambda *_a: "thư")
    assert mailbox.natural("có mail mới không?", CTX) == "thư" == mailbox.natural("kiểm tra email giúp tôi", CTX)
    assert mailbox.natural("viết email xin nghỉ phép", CTX) is None


ICS = """BEGIN:VCALENDAR
BEGIN:VEVENT
UID:a
DTSTART;TZID=Asia/Ho_Chi_Minh:20261201T090000
DTEND;TZID=Asia/Ho_Chi_Minh:20261201T093000
RRULE:FREQ=WEEKLY;BYDAY=TU,TH;UNTIL=20261224T165959Z
EXDATE;TZID=Asia/Ho_Chi_Minh:20261217T090000
SUMMARY:Họp nhóm\\, tuần
LOCATION:Phòng 2
BEGIN:VALARM
SUMMARY:không phải tên
END:VALARM
END:VEVENT
BEGIN:VEVENT
UID:a
RECURRENCE-ID;TZID=Asia/Ho_Chi_Minh:20261222T090000
DTSTART;TZID=Asia/Ho_Chi_Minh:20261222T140000
DTEND;TZID=Asia/Ho_Chi_Minh:20261222T143000
SUMMARY:Họp nhóm dời giờ
END:VEVENT
BEGIN:VEVENT
UID:b
DTSTART;VALUE=DATE:20261216
DTEND;VALUE=DATE:20261217
SUMMARY:Sinh nhật bé với
  tên rất dài
END:VEVENT
BEGIN:VEVENT
UID:c
STATUS:CANCELLED
DTSTART:20261215T010000Z
SUMMARY:Đã huỷ
END:VEVENT
END:VCALENDAR"""


@pytest.fixture
def calendar(monkeypatch):
    monkeypatch.setenv("HUB_CALENDAR_ICS", "webcal://cal.example/secret-abc/basic.ics")
    monkeypatch.setattr(calendar_feed, "_cache", {})
    urls = []

    def download(url):
        urls.append(url)
        return ICS
    return urls, download


def here(clock: str) -> str:
    """A Vietnamese time as this computer shows it: the calendar answers in local time, and CI runs in UTC."""
    return datetime.fromisoformat(f"2026-12-15T{clock}+07:00").astimezone().strftime("%H:%M")


def test_calendar_days_rules_and_changes(calendar):
    urls, download = calendar
    nine = here("09:00")

    def on(day, arg="hôm nay"):
        return calendar_feed.calendar_command(arg, CTX, datetime(2026, 12, day, 7), download)
    assert f"{nine}–{here('09:30')} · Họp nhóm, tuần · Phòng 2" in on(15) and "Đã huỷ" not in on(15)
    assert "cả ngày · Sinh nhật bé với tên rất dài" in on(15, "mai") and "Sinh nhật" not in on(17)
    assert "Không có lịch" in on(17)                                       # EXDATE
    assert f"{here('14:00')}–{here('14:30')} · Họp nhóm dời giờ" in on(22) and nine not in on(22)
    assert nine in on(24) and "Không có lịch" in on(29)                 # UNTIL
    assert urls == ["https://cal.example/secret-abc/basic.ics"]            # cached


def test_calendar_never_shows_its_address(calendar, monkeypatch):
    import requests

    def broken(url, **_k):
        raise requests.ConnectionError(f"cannot reach {url}")
    monkeypatch.setattr(requests, "get", broken)
    reply = calendar_feed.calendar_command("", CTX, NOW)
    assert "Không đọc được lịch" in reply and "secret-abc" not in reply


def test_calendar_sentences_and_brief(calendar, monkeypatch):
    _urls, download = calendar
    events = calendar_feed.events_between(datetime(2026, 12, 15), datetime(2026, 12, 16), download)
    monkeypatch.setattr(calendar_feed, "events_on", lambda _day: events)
    assert any("Họp nhóm" in line for line in brief.today_lines(NOW))
    monkeypatch.setattr(calendar_feed, "calendar_command", lambda arg, _c: arg)
    assert calendar_feed.natural("hôm nay tôi có lịch gì không?", CTX) == "hom nay"
    assert calendar_feed.natural("lịch tuần này", CTX) == "tuan nay"
    assert calendar_feed.natural("lịch sử hôm nay", CTX) is None
    monkeypatch.delenv("HUB_CALENDAR_ICS")
    assert calendar_feed.natural("lịch tuần này", CTX) is None and "Chưa cài lịch" in calendar_feed.SETUP
