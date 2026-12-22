"""The morning brief, with fake weather and feeds (no network, no model)."""
import json
from datetime import datetime, timedelta

import pytest
from hub import brief, quick, reminders

NOW = datetime(2026, 12, 15, 7, 0)
CTX = quick.Context("telegram", 5, 5)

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
    text = brief.build(NOW, get=fake_get)
    assert "thứ 3, 15/12/2026" in text and "24–30°C" in text and "áo mưa" in text
    assert "09:00 ⏰" in text and "đón bé" in text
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
