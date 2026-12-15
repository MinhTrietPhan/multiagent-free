"""Watched pages and the morning brief, with fake pages, weather and feeds (no network, no model)."""
import json
from datetime import datetime, timedelta

import pytest
from hub import background, brief, ledger, quick, reminders, watch

NOW = datetime(2026, 12, 15, 7, 0)
CTX = quick.Context("telegram", 5, 5)
URL = "https://shop.example/dt"


def page(*lines, price=None, title="Cửa hàng"):
    return lambda _url: {"title": title, "lines": list(lines), "price": price}


def down(_url):
    raise RuntimeError("HTTP 500")


@pytest.mark.parametrize("text, expect", [
    (f"{URL} mỗi 2 tiếng", {"every": 120, "kind": "change", "ai": False}),
    (f"{URL} khi giá dưới 5tr", {"every": 60, "kind": "price", "value": 5_000_000}),
    (f"theo dõi {URL} báo tôi khi giảm giá mỗi ngày", {"every": 1440, "kind": "price", "value": 0}),
    (f'{URL} khi có chữ "tuyển sinh lớp 1" tóm tắt', {"kind": "contains", "value": "tuyển sinh lớp 1", "ai": True}),
    (f"{URL} mỗi 1 phút", {"every": 15}),
    ("shop.example.vn/a khi giá dưới 1.200.000đ", {"url": "https://shop.example.vn/a", "value": 1_200_000}),
])
def test_parse(text, expect):
    parsed = watch.parse(text)
    assert {k: parsed[k] for k in expect} == expect


def test_price_from_structured_data_then_text():
    ld = '<script type="application/ld+json">{"@type":"Product","offers":{"price":"4990000","priceCurrency":"VND"}}</script>'
    assert watch.page_price(ld, []) == 4_990_000
    assert watch.page_price('<meta property="product:price:amount" content="1,250,000">', []) == 1_250_000
    assert watch.page_price("", ["Bảo hành 12 tháng toàn quốc", "Giá bán: 21.990.000₫"]) == 21_990_000
    assert watch.page_price("", ["Không có giá ở đây cả"]) is None


def test_price_watch_tells_once_when_it_crosses(monkeypatch):
    reply = watch.watch_command(f"{URL} khi giá dưới 5tr", CTX, NOW, page(price=6_000_000))
    assert "Đang theo dõi" in reply and "6.000.000đ" in reply and reply.buttons
    later = NOW + timedelta(minutes=30)
    assert watch.due(later, page(price=4_000_000)) == []                         # not due yet
    later = NOW + timedelta(minutes=61)
    (row, text), = watch.due(later, page(price=4_900_000))
    assert "4.900.000đ" in text and "6.000.000đ" in text and row["chat_id"] == 5
    assert watch.due(later, page(price=1)) == []                                 # claimed
    assert watch.due(later + timedelta(minutes=61), page(price=4_900_000)) == []  # same price: silent
    assert watch.due(later + timedelta(minutes=122), page(price=None)) == []      # price missing: last one kept
    assert len(watch.due(later + timedelta(minutes=183), page(price=4_500_000))) == 1


def test_new_lines_only_and_numbers_do_not_count():
    watch.watch_command(URL, CTX, NOW, page("Tin cũ số một ở đây", "Có 120 lượt xem trang"))
    at = NOW + timedelta(hours=2)
    assert watch.due(at, page("Tin cũ số một ở đây", "Có 999 lượt xem trang")) == []
    (_row, text), = watch.due(at + timedelta(hours=2), page("Trường mở đăng ký lớp hè", "Tin cũ số một ở đây"))
    assert "Trường mở đăng ký lớp hè" in text and "Tin cũ" not in text


def test_phrase_summary_and_failures():
    watch.watch_command(f'{URL} khi có chữ "tuyển sinh"', CTX, NOW, page("Trang chủ của nhà trường"))
    row = watch.load()[0]
    assert "đã có chữ" in watch.check(row, page("Thông báo TUYỂN SINH năm 2027"))
    assert watch.check(row, page("Thông báo TUYỂN SINH năm 2027")) == ""
    watch.watch_command(f"{URL}/b tóm tắt", CTX, NOW, page("Dòng ban đầu của trang"))
    row = watch.load()[1]
    assert "gọn lại" in watch.check(row, page("Dòng mới xuất hiện hôm nay"), lambda *_a: "- gọn lại")
    assert "Dòng khác hẳn" in watch.check(row, page("Dòng khác hẳn trước đó"), lambda *_a: 1 / 0)      # no quota: plain
    texts = [watch.check(row, down) for _ in range(7)]
    assert [bool(t) for t in texts].index(True) == 4 and sum(map(bool, texts)) == 1


def test_refusals_list_and_delete():
    assert "Không tìm thấy giá" in watch.watch_command(f"{URL} khi giá dưới 5tr", CTX, NOW, page("abc"))
    assert "Không đọc được" in watch.watch_command(URL, CTX, NOW, down) and watch.load() == []
    assert "Chưa theo dõi" in watch.watch_command("", CTX)
    with pytest.raises(RuntimeError):
        watch.read_page("http://192.168.1.1/admin")                # private addresses are never read
    watch.watch_command(URL, CTX, NOW, page("Một dòng trên trang"))
    watch_id = watch.load()[0]["id"]
    assert watch_id in watch.watch_command("", CTX) and "Đã bỏ" in watch.watch_command(f"xoá {watch_id}", CTX)


def test_natural_needs_a_link_and_the_ask(monkeypatch):
    monkeypatch.setattr(watch, "watch_command", lambda *_a: "xem")
    assert watch.natural(f"theo dõi {URL} báo tôi khi giá dưới 5tr", CTX) == "xem"
    assert watch.natural(f"tóm tắt {URL}", CTX) is None and watch.natural("theo dõi giá vàng giúp tôi", CTX) is None


def test_background_source(monkeypatch):
    monkeypatch.setattr(watch, "due", lambda now: [({"chat_id": 9}, "mới")])
    events = [e for e in background.collect(NOW) if e.chat_id == 9]
    assert events[0].text == "mới"


# --------------------------------------------------------------------------- brief
RSS = ("<rss><channel>" + "".join(f"<item><title>Tin số {w} trong ngày</title><link>https://n.example/{i}</link>"
       f"<description>mô tả</description></item>" for i, w in enumerate("một hai ba bốn năm sáu bảy".split())) + "</channel></rss>")


def fake_get(url, params=None):
    if "geocoding" in url:
        return json.dumps({"results": [{"name": "Đà Nẵng", "latitude": 16, "longitude": 108, "country_code": "VN"}]
                           if "nang" in brief.fold(params["name"]) else []}).encode()
    if "forecast" in url:
        days = [(NOW + timedelta(days=i)).date().isoformat() for i in range(params["forecast_days"])]
        return json.dumps({"current": {"temperature_2m": 27}, "daily": {
            "time": days, "weather_code": [61] * len(days), "temperature_2m_max": [30] * len(days),
            "temperature_2m_min": [24] * len(days), "precipitation_probability_max": [80] * len(days)}}).encode()
    if "tuoitre" in url:
        raise OSError("down")
    return RSS.encode()


def test_brief_puts_the_day_together():
    assert "/brief nơi" in brief.build(NOW, get=fake_get)                          # no place yet: says how
    assert "Không tìm thấy" in brief.brief_command("nơi Xyz", CTX, fake_get)
    assert "Đà Nẵng" in brief.brief_command("nơi tp. Đà Nẵng", CTX, fake_get)
    assert "AI, bóng đá" in brief.brief_command("chủ đề AI, bóng đá", CTX, fake_get)
    reminders.remind_command("hôm nay 9h đón bé", CTX, NOW)
    ledger.add(35_000, "cà phê", NOW - timedelta(days=1))
    text = brief.build(NOW, get=fake_get)
    assert "thứ 3, 15/12/2026" in text and "24–30°C" in text and "áo mưa" in text
    assert "09:00 ⏰" in text and "đón bé" in text and "35.000đ" in text
    assert text.count("Tin số một") == 1                                          # the same story once


def test_brief_ai_sends_headlines_only_and_survives_no_quota():
    reminders.remind_command("hôm nay 9h đón bé", CTX, NOW)
    prompts = []
    text = brief.build(NOW, ai=True, get=fake_get, ask=lambda _a, p: prompts.append(p) or "- gọn")
    assert "- gọn" in text and "đón bé" in text and "đón bé" not in prompts[0] and len(prompts) == 1
    assert "Tin số một" in brief.build(NOW, ai=True, get=fake_get, ask=lambda *_a: 1 / 0)


@pytest.mark.parametrize("text, ours", [
    ("thời tiết hôm nay", True), ("mai trời có mưa không?", True), ("thời tiết ở đà nẵng ngày mai thế nào", True),
    ("viết app thời tiết", False), ("thời tiết ảnh hưởng gì tới cà phê", False),
])
def test_weather_sentences(text, ours):
    if ours and "đà nẵng" not in text:
        assert brief.natural_weather(text, CTX, fake_get) is None                  # no place known yet
    brief.brief_command("nơi Đà Nẵng", CTX, fake_get)
    assert bool(brief.natural_weather(text, CTX, fake_get)) is ours


def test_brief_sentence_and_schedule(monkeypatch):
    monkeypatch.setattr(brief, "brief_command", lambda *_a: "bản tin")
    assert brief.natural("bản tin sáng", CTX) == "bản tin" and brief.natural("tóm tắt bản tin AI tuần này", CTX) is None
    from hub.schedules import split_when
    rule, command = split_when("mỗi sáng 7h /brief ai", NOW)
    assert command == "/brief ai" and quick.find(command)[0].name == "brief"
    group = quick.Context("schedule", -100, 5)
    assert "chat riêng" in quick.find("/brief")[0].run("", group)
