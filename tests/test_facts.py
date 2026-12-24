"""What code knows by itself: money, the lunar calendar, days until, the requests used today (0 requests to a model)."""
from datetime import date, datetime

import pytest

from hub import facts, quick
from hub.usage import UsageLedger

NOW = datetime(2026, 12, 24, 14, 0)
BANK = b"""<!--For reference only.--><ExrateList><DateTime>12/24/2026 2:13:24 PM</DateTime>
<Exrate CurrencyCode="USD" CurrencyName="US DOLLAR " Buy="25,860.00" Transfer="25,890.00" Sell="26,250.00" />
<Exrate CurrencyCode="EUR" CurrencyName="EURO" Buy="27,067.27" Transfer="27,340.68" Sell="28,494.76" /></ExrateList>"""
WORLD = b'{"result":"success","time_last_update_unix":1798070551,"rates":{"USD":1,"VND":26000,"SGD":1.3,"EUR":0.9}}'
COINS = b'{"bitcoin":{"usd":47699,"usd_24h_change":0.72,"vnd":1239735359}}'


@pytest.fixture(autouse=True)
def net(monkeypatch):
    asked = []

    def get(url, params=None):
        asked.append(url)
        return BANK if "vietcombank" in url else COINS if "coingecko" in url else WORLD
    monkeypatch.setattr(facts, "_get", get)
    return asked


def say(text, now=NOW):
    return facts.natural(text, quick.Context("telegram", 1, 1), now)


# ------------------------------------------------------------------ money
@pytest.mark.parametrize("text, has", [
    ("1 usd bằng bao nhiêu tiền việt", "26.250"), ("vậy 250 đô là nhiêu", "6.562.500"), ("250 đô la mỹ đổi ra tiền việt được bao nhiêu", "6.562.500"),
    ("$100 là bao nhiêu tiền việt", "2.625.000"), ("100 euro bằng bao nhiêu tiền việt", "2.849.476"), ("5 triệu đồng đổi được bao nhiêu đô", "190,48"),
    ("2tr5 đổi được bao nhiêu usd", "95,24"), ("10 đô sing bằng bao nhiêu tiền việt", "200.000"), ("tỷ giá đô hôm nay", "26.250"), ("tỷ giá usd", "25.860"), ("giá đô la hôm nay bao nhiêu", "26.250"),
    ("giá bitcoin hôm nay", "47.699"), ("bitcoin đang bao nhiêu", "47.699"), ("0.5 btc bằng bao nhiêu tiền việt", "619.867.680")])
def test_money(text, has):
    assert has in say(text)


@pytest.mark.parametrize("text", ["30 độ là bao nhiêu độ F", "5 đồ ăn bao nhiêu", "iphone 17 giá bao nhiêu đô", "có nên mua đô la không", "giá vàng hôm nay", "bitcoin là gì", "lịch sử tỷ giá usd năm 2010",
                                  "tính lãi 250 đô gửi ngân hàng 1 năm là bao nhiêu", "250 người là bao nhiêu"])
def test_not_money(text):
    assert say(text) is None


def test_the_bank_is_asked_once(net):
    say("1 usd bằng bao nhiêu tiền việt")
    say("vậy 250 đô là nhiêu")
    assert len(net) == 1


def test_no_network_leaves_it_to_the_agents(monkeypatch):
    def down(*_a):
        raise OSError("no net")
    monkeypatch.setattr(facts, "_get", down)
    assert say("1 usd bằng bao nhiêu tiền việt") is None


def test_the_other_source_when_the_bank_is_down(monkeypatch):
    def get(url, params=None):
        if "vietcombank" in url:
            raise OSError("down")
        return WORLD
    monkeypatch.setattr(facts, "_get", get)
    assert "6.500.000" in say("250 đô là bao nhiêu tiền việt")


# ------------------------------------------------------------------ the calendar
@pytest.mark.parametrize("solar, lunar", [
    ((2026, 12, 24), (16, 11, 2026, False)), ((2027, 2, 6), (1, 1, 2027, False)), ((2026, 2, 17), (1, 1, 2026, False)), ((2025, 1, 29), (1, 1, 2025, False)),
    ((2025, 7, 25), (1, 6, 2025, True)), ((2026, 9, 25), (15, 8, 2026, False)), ((2024, 2, 10), (1, 1, 2024, False)), ((2028, 1, 26), (1, 1, 2028, False)), ((2023, 3, 22), (1, 2, 2023, True))])
def test_lunar_dates(solar, lunar):
    assert facts.lunar(date(*solar)) == lunar
    assert facts.solar(*lunar) == date(*solar)


@pytest.mark.parametrize("text, has", [
    ("còn bao nhiêu ngày nữa tới tết nguyên đán", ("44 ngày", "06/02/2027")), ("mấy ngày nữa tới tết", ("44 ngày",)), ("còn bao lâu nữa là tết âm", ("44 ngày",)), ("còn mấy ngày nữa tới noel", ("1 ngày", "25/12")),
    ("còn bao nhiêu ngày nữa đến 30/4", ("127 ngày", "30/04/2027")), ("tết 2027 là ngày nào", ("06/02/2027", "Thứ 7")), ("trung thu năm sau là ngày mấy", ("15/09/2027",)),
    ("hôm nay thứ mấy âm lịch ngày mấy", ("Thứ 5", "24/12/2026", "16/11")), ("hôm nay là ngày bao nhiêu âm", ("16/11",)), ("âm lịch hôm nay", ("16/11", "Bính Ngọ")), ("ngày mai âm lịch là mấy", ("17/11",)),
    ("rằm tháng này là ngày nào", ("23/12",)), ("rằm tháng chạp là ngày nào dương", ("22/01/2027",)), ("mùng 10 tháng 3 âm lịch là ngày nào", ("16/04/2027",)), ("2/9/2027 là thứ mấy", ("Thứ 5",)),
    ("ngày 24/12/2026 là ngày mấy âm lịch", ("16/11",))])
def test_calendar(text, has):
    reply = say(text)
    assert reply and all(h in reply for h in has), reply


@pytest.mark.parametrize("text", ["tết này đi đâu chơi", "còn mấy ngày nữa tới sinh nhật mẹ", "tết nguyên đán có nguồn gốc từ đâu", "nhắc tôi 3 ngày nữa đóng tiền điện", "còn bao nhiêu ngày nữa thì xong dự án",
                                  "viết bài văn về tết trung thu", "hôm nay ăn gì", "30/4 nên đi đâu"])
def test_not_the_calendar(text):
    assert say(text) is None


# ------------------------------------------------------------------ requests
@pytest.mark.parametrize("text", ["Tổng tất cả request trong 1 ngày của bạn là bao nhiêu", "hôm nay dùng hết bao nhiêu request rồi", "còn bao nhiêu lượt gọi hôm nay", "hub dùng bao nhiêu request rồi", "còn bao nhiêu quota"])
def test_requests_of_today(monkeypatch, text):
    monkeypatch.setenv("HUB_LIMITS", "gemini-flash:15rpm,500rpd")
    ledger = UsageLedger()
    for _ in range(3):
        ledger.record("chat", "gemini-flash", 10, 5)
    ledger.record("chat", "groq:llama", 10, 5)
    reply = say(text)
    assert "4 request" in reply and "3/500" in reply and "497" in reply


def test_how_much_so_far_right_after_talking_about_requests():
    ctx = quick.Context("telegram", 1, 1)
    assert facts.natural("hôm nay dùng hết bao nhiêu rồi", ctx, NOW) is None
    from hub import activity
    activity.record(ctx, "tổng request", facts.natural("tổng request hôm nay", ctx, NOW))
    assert "request" in facts.natural("hôm nay dùng hết bao nhiêu rồi", ctx, NOW)


# ------------------------------------------------------------------ the hub itself
@pytest.mark.parametrize("text", ["bạn làm được gì", "bạn làm được những gì vậy?", "bạn có thể làm gì", "hub làm được gì"])
def test_what_can_you_do_is_short(text):
    reply = say(text)
    assert 150 < len(reply) < 800


@pytest.mark.parametrize("text", ["cho tôi xem ảnh kiến trúc agent của bạn", "kiến trúc của agent hub", "sơ đồ các agent của bạn"])
def test_its_own_architecture(text):
    reply = say(text)
    assert "code" in reply and "research" in reply and "Gemini" in reply


@pytest.mark.parametrize("text", ["bạn làm được gì với file excel này", "kiến trúc transformer là gì", "vẽ sơ đồ kiến trúc dự án của tôi", "bạn làm được gì cho dự án này"])
def test_other_questions_go_on(text):
    assert say(text) is None


def test_it_reaches_the_user():
    assert "26.250" in quick.natural("1 usd bằng bao nhiêu tiền việt", quick.Context("telegram", 1, 1))


# ------------------------------------------------------------------ plain arithmetic, and going on from the result
@pytest.mark.parametrize("text, answer", [
    ("15% của 2 triệu 350 là bao nhiêu", "352.500"), ("15% cua 2tr350 la bao nhieu", "352.500"), ("350k giảm 20% còn bao nhiêu", "280.000"), ("lương 10 triệu", None),
    ("12 x 15 bằng mấy", "180"), ("1200*3+50 = ?", "3.650"), ("tính giúp tôi (2+3)*4", "20"), ("10 chia 4 bằng bao nhiêu", "2,5"), ("1tr5 cộng 500k là bao nhiêu", "2.000.000"),
    ("5 chia 0 bằng mấy", "Không chia được"), ("24/12", None), ("24/12 là thứ mấy", "Thứ"), ("3-4 người đi thì thuê xe gì", None), ("mở video 2", None), ("2 bài này bài nào hay", None),
    ("số điện thoại 0901-234-567 của ai", None), ("tăng 10% âm lượng", None), ("chia cho 3 người thì mỗi người nhiêu", None)])
def test_sums(text, answer):
    from hub import facts, quick
    done = facts.natural(text, quick.Context("telegram", 31, 31))
    assert (done is None) if answer is None else answer in done, done


def test_going_on_from_the_last_result():
    from hub import facts, quick
    ctx = quick.Context("telegram", 32, 32)
    assert "352.500" in quick.natural("15% của 2 triệu 350 là bao nhiêu", ctx)
    assert "117.500" in quick.natural("chia cho 3 người thì mỗi người nhiêu", ctx)
    assert "127.500" in quick.natural("cộng thêm 10k", ctx)
    assert not facts.fact_command("thơ về mùa thu", ctx).ok
