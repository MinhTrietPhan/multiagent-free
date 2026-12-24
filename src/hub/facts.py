"""Questions code answers by itself, at once (0 requests).

    1 usd bằng bao nhiêu tiền việt · vậy 250 đô là nhiêu · giá bitcoin          Vietcombank, open.er-api.com, CoinGecko (no key)
    hôm nay âm lịch ngày mấy · còn bao nhiêu ngày nữa tới tết · 2/9 là thứ mấy   the calendar, computed here
    hôm nay dùng hết bao nhiêu request rồi                                       the ledger of hub.usage
    bạn làm được gì · kiến trúc agent của bạn                                    the hub about itself

A sentence is taken only when the whole of it is such a question. When a source does not answer, nothing is said here and
the question goes on to the agents.
"""
from __future__ import annotations

import ast
import json
import math
import operator
import re
import time
import unicodedata
from datetime import date, datetime, timedelta

from . import activity
from .faults import swallowed
from .memory.store import data_dir
from .schedules import DAY_NAMES, fold

BANK = "https://portal.vietcombank.com.vn/Usercontrols/TVPortal.TyGia/pXML.aspx"
WORLD = "https://open.er-api.com/v6/latest/USD"
COINS = "https://api.coingecko.com/api/v3/simple/price"
KEEP = 600                                             # seconds a price is good for (the bank asks for 5 minutes between two calls)


def _get(url: str, params: dict | None = None) -> bytes:
    from .agents.research.collectors.search import _http_get
    return _http_get(url, params, timeout=10)


def _kept(name: str, fetch):
    """The value of ``fetch()``, asked again after KEEP seconds."""
    path = data_dir() / "prices.json"
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
        if time.time() - saved[name]["at"] < KEEP:
            return saved[name]["value"]
    except (OSError, ValueError, KeyError, TypeError):
        saved = {}
    value = fetch()
    saved = {**(saved if isinstance(saved, dict) else {}), name: {"at": time.time(), "value": value}}
    path.write_text(json.dumps(saved), encoding="utf-8")
    return value


# --------------------------------------------------------------------------- money
_CURRENCIES = {"USD": r"usd|đô(?: la)?(?: mỹ)?|do la(?: my)?|dollar|đô|\$", "EUR": r"eur|euro|€", "JPY": r"jpy|yên(?: nhật)?|yen(?: nhat)?", "CNY": r"cny|nhân dân tệ|nhan dan te|tệ(?: trung quốc)?|rmb", "KRW": r"krw|won(?: hàn)?",
               "GBP": r"gbp|bảng(?: anh)?|bang anh", "THB": r"thb|baht|bạt(?: thái)?", "AUD": r"aud|đô(?: la)? úc|do uc", "SGD": r"sgd|đô(?: la)? sing(?:apore)?|do sing", "CAD": r"cad|đô(?: la)? canada", "TWD": r"twd|đài tệ|đô(?: la)? đài(?: loan)?",
               "HKD": r"hkd|đô(?: la)? (?:hồng kông|hong kong)"}
_COINS = {"bitcoin": r"bitcoin|btc", "ethereum": r"ethereum|eth|ether", "binancecoin": r"bnb", "solana": r"solana|sol", "ripple": r"xrp", "dogecoin": r"dogecoin|doge"}
_MONEY = "|".join(f"(?P<{code}>{names})" for code, names in sorted(_CURRENCIES.items(), key=lambda kv: kv[0] == "USD"))       # "đô úc" before "đô"
_COIN = "|".join(f"(?P<{coin}>{names})" for coin, names in _COINS.items())
_AMOUNT = r"(?P<n>\d[\d.,]*(?: ?(?:k|nghìn|ngàn|nghin|ngan|triệu|trieu|tr|củ|tỷ|tỉ|ty|ti)(?: ?\d+)?(?: (?:rưỡi|ruoi))?)*)"
_HOW = r"(?:bao nhiêu|bao nhieu|nhiêu|nhieu|nhiu|mấy|may)"
_VND = r"(?:tiền việt(?: nam)?|tien viet(?: nam)?|việt nam đồng|viet nam dong|vnđ|vnd|đồng|dong)"
_START = r"(?:(?:vậy|vay|thế|the|còn|con|thì|thi|cho (?:tôi|mình) hỏi|cho hỏi|hỏi|ủa|ok)[ ,]+)*"
_END = r"(?: (?:vậy|vay|thế|the|nhỉ|nhi|ạ|a|hôm nay|hom nay|bây giờ|bay gio|hiện tại|hien tai|lúc này|rồi|roi|đi|nha|nhé|bạn))*"
_IS = r"(?: (?:là|la|bằng|bang|đổi|doi|ra|sang|được|duoc|thì|thi|tương đương|quy|quy đổi|khoảng|giá|gia|tầm|=))*"
_TO_VND = re.compile(rf"{_START}(?:(?:đổi|doi|quy đổi) )?(?:{_AMOUNT} ?(?:{_MONEY})|\$(?P<n2>\d[\d.,]*)){_IS}(?: {_VND})?{_IS} {_HOW}(?: {_VND})?{_END}")
_COIN_VND = re.compile(rf"{_START}{_AMOUNT} ?(?:{_COIN}){_IS} {_HOW}(?: {_VND})?{_END}")
_FROM_VND = re.compile(rf"{_START}(?:(?:đổi|doi) )?{_AMOUNT}(?: ?{_VND})?{_IS} {_HOW} (?:{_MONEY}){_END}")
_RATE = re.compile(rf"{_START}(?:(?:xem|tra|cho (?:tôi|mình)) )?(?:tỷ giá|tỉ giá|ty gia|ti gia|giá|gia)(?: (?:tiền|đồng|ngoại tệ))? (?:{_MONEY})(?: (?:đang|là|hiện))*{_END}(?: {_HOW})?{_END}")
_COIN_RATE = re.compile(rf"{_START}(?:(?:xem|tra|cho (?:tôi|mình)) )?(?:(?:giá|gia) )?(?:đồng )?(?:{_COIN})(?: (?:đang|là|hiện|giá))*(?:{_END})(?: (?P<how>{_HOW}))?{_END}")
_SCALE = {"k": 1e3, "nghin": 1e3, "ngan": 1e3, "trieu": 1e6, "tr": 1e6, "cu": 1e6, "ty": 1e9, "ti": 1e9}


def amount(text: str) -> float | None:
    """"2 triệu 350" → 2350000, "1tr5" → 1500000, "1.500.000", "0,5"."""
    folded, total, last = fold(text).strip(" .,"), 0.0, 0.0
    for number, unit, half in re.findall(r"(\d[\d.,]*) ?(k|nghin|ngan|trieu|tr|cu|ty|ti)?( ruoi)?", folded):
        number = number.strip(".,")
        plain = re.sub(r"[.,]", "", number) if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", number) else number.replace(",", ".")
        try:
            value = float(plain)
        except ValueError:
            return None
        if unit:
            last = _SCALE[unit]
            total += value * last + (last / 2 if half else 0)
        elif last:                                                    # "2 triệu 350", "1tr5": a part of the unit before
            total += value * last / 10 ** len(plain)
        else:
            total += value
    return total or None


def _vn(number: float, digits: int = 0) -> str:
    return f"{number:,.{digits}f}".translate(str.maketrans(",.", ".,"))


def _rates() -> dict:
    """{"at", "bank": {code: [buy, sell]}, "world": {code: VND}}"""
    out: dict = {"bank": {}, "world": {}}
    try:
        xml = _get(BANK, {"b": 10}).decode("utf-8", "replace")
        for code, row in re.findall(r'CurrencyCode="(\w{3})"([^>]*)', xml):
            price = {k: float(v.replace(",", "")) for k, v in re.findall(r'(Buy|Transfer|Sell)="([\d,.]+)"', row)}
            if "Sell" in price:
                out["bank"][code] = [price.get("Buy") or price.get("Transfer") or 0, price["Sell"]]
    except Exception:                                                 # the other source knows too
        swallowed()
        out["bank"] = {}
    if len(out["bank"]) < 2:
        rates = json.loads(_get(WORLD))["rates"]
        out["world"] = {code: rates["VND"] / rate for code, rate in rates.items() if rate}
    return out


def rate(code: str) -> tuple[float, float, str]:
    """(buy, sell, where from) of one unit in VND."""
    rates = _kept("rates", _rates)
    if code in rates["bank"]:
        return (*rates["bank"][code], "Vietcombank")
    if code not in rates["world"]:
        world = _kept("world", lambda: json.loads(_get(WORLD))["rates"])
        return (world["VND"] / world[code],) * 2 + ("tỷ giá trung bình thế giới",)
    return rates["world"][code], rates["world"][code], "tỷ giá trung bình thế giới"


def coin(name: str) -> dict:
    """{"usd", "vnd", "usd_24h_change"} of one coin"""
    return _kept(f"coin {name}", lambda: json.loads(_get(COINS, {"ids": name, "vs_currencies": "usd,vnd", "include_24hr_change": "true"}))[name])


def _picked(found: re.Match, names) -> str:
    return next((name for name in names if found.groupdict().get(name)), "")


def _money(text: str) -> str | None:
    if (found := _COIN_VND.fullmatch(text)) and (n := amount(found["n"])):
        name = _picked(found, _COINS)
        price = coin(name)
        return f"🪙 {_vn(n, 0 if n == int(n) else 4).rstrip('0').rstrip(',') if n != int(n) else _vn(n)} {name.capitalize()} ≈ {_vn(n * price['vnd'])} ₫ ({_vn(n * price['usd'])} USD, theo CoinGecko)."
    if (found := _COIN_RATE.fullmatch(text)) and (found["how"] or re.search(r"\b(?:giá|gia)\b", text)):
        name = _picked(found, _COINS)
        price = coin(name)
        change = price.get("usd_24h_change") or 0
        return f"🪙 {name.capitalize()}: {_vn(price['usd'], 0 if price['usd'] > 100 else 2)} USD (≈ {_vn(price['vnd'])} ₫), 24 giờ qua {'tăng' if change >= 0 else 'giảm'} {_vn(abs(change), 1)}%. Theo CoinGecko."
    if found := _TO_VND.fullmatch(text):
        n, code = amount(found["n"] or found["n2"]), _picked(found, _CURRENCIES) or "USD"
        if not n:
            return None
        buy, sell, source = rate(code)
        note = f"{source}: bán ra {_vn(sell)}, mua vào {_vn(buy)}" if buy != sell else f"{source}: {_vn(sell)}"
        return f"💵 {_vn(n) if n == int(n) else _vn(n, 2)} {code} ≈ **{_vn(n * sell)} ₫** ({note})." + (f" Bán lại cho ngân hàng được {_vn(n * buy)} ₫." if buy != sell and n > 1 else "")
    if (found := _FROM_VND.fullmatch(text)) and (n := amount(found["n"])) and n >= 1000:
        code = _picked(found, _CURRENCIES)
        _buy, sell, source = rate(code)
        return f"💵 {_vn(n)} ₫ ≈ **{_vn(n / sell, 2)} {code}** ({source}: bán ra {_vn(sell)})."
    if found := _RATE.fullmatch(text):
        code = _picked(found, _CURRENCIES)
        buy, sell, source = rate(code)
        return f"💵 1 {code}: mua vào {_vn(buy)} ₫, bán ra **{_vn(sell)} ₫** ({source})." if buy != sell else f"💵 1 {code} ≈ **{_vn(sell)} ₫** ({source})."
    return None


# --------------------------------------------------------------------------- the Vietnamese lunar calendar (Hồ Ngọc Đức's method, GMT+7)
_ZONE = 7 / 24


def _new_moon(k: int) -> int:
    """The day number (in Vietnam) of the k-th new moon after 1/1/1900."""
    t, rad = k / 1236.85, math.pi / 180
    day = 2415020.75933 + 29.53058868 * k + 0.0001178 * t**2 - 0.000000155 * t**3 + 0.00033 * math.sin((166.56 + 132.87 * t - 0.009173 * t**2) * rad)
    m = (359.2242 + 29.10535608 * k - 0.0000333 * t**2 - 0.00000347 * t**3) * rad
    n = (306.0253 + 385.81691806 * k + 0.0107306 * t**2 + 0.00001236 * t**3) * rad
    f = (21.2964 + 390.67050646 * k - 0.0016528 * t**2 - 0.00000239 * t**3) * rad
    sin = math.sin
    more = ((0.1734 - 0.000393 * t) * sin(m) + 0.0021 * sin(2 * m) - 0.4068 * sin(n) + 0.0161 * sin(2 * n) - 0.0004 * sin(3 * n) + 0.0104 * sin(2 * f) - 0.0051 * sin(m + n)
            - 0.0074 * sin(m - n) + 0.0004 * sin(2 * f + m) - 0.0004 * sin(2 * f - m) - 0.0006 * sin(2 * f + n) + 0.0010 * sin(2 * f - n) + 0.0005 * sin(2 * n + m))
    return int(day + more - (-0.000278 + 0.000265 * t + 0.000262 * t**2) + 0.5 + _ZONE)


def _sun(day: int) -> int:
    """Which twelfth of its circle the sun is in at the start of this day (0 = the spring equinox)."""
    t, rad = (day - 0.5 - _ZONE - 2451545.0) / 36525, math.pi / 180
    m = (357.52910 + 35999.05030 * t - 0.0001559 * t**2 - 0.00000048 * t**3) * rad
    where = 280.46645 + 36000.76983 * t + 0.0003032 * t**2 + (1.914600 - 0.004817 * t - 0.000014 * t**2) * math.sin(m) + (0.019993 - 0.000101 * t) * math.sin(2 * m) + 0.000290 * math.sin(3 * m)
    return int(where % 360 / 30)


_DAY_ZERO = 1721425                                    # date.toordinal() + this = the Julian day number


def _month_11(year: int) -> int:
    """The first day of the 11th lunar month, the one that holds the winter solstice."""
    k = int((date(year, 12, 31).toordinal() + _DAY_ZERO - 2415021) / 29.530588853)
    first = _new_moon(k)
    return _new_moon(k - 1) if _sun(first) >= 9 else first


def _leap(month_11: int) -> int:
    """How many months after the 11th the leap month comes."""
    k, i = int((month_11 - 2415021.076998695) / 29.530588853 + 0.5), 1
    before, now = -1, _sun(_new_moon(k + 1))
    while now != before and i < 14:
        i += 1
        before, now = now, _sun(_new_moon(k + i))
    return i - 1


def lunar(day: date) -> tuple[int, int, int, bool]:
    """(day, month, year, leap month) in the lunar calendar."""
    number = day.toordinal() + _DAY_ZERO
    k = int((number - 2415021.076998695) / 29.530588853)
    first = _new_moon(k + 1)
    first = first if first <= number else _new_moon(k)
    a, b = _month_11(day.year), _month_11(day.year)
    if a >= first:
        year, a = day.year, _month_11(day.year - 1)
    else:
        year, b = day.year + 1, _month_11(day.year + 1)
    gone, leap = (first - a) // 29, False
    month = gone + 11
    if b - a > 365:
        at = _leap(a)
        if gone >= at:
            month, leap = gone + 10, gone == at
    month -= 12 if month > 12 else 0
    return number - first + 1, month, year - (1 if month >= 11 and gone < 4 else 0), leap


def solar(day: int, month: int, year: int, leap: bool = False) -> date | None:
    """The date of a lunar day; None when there is none."""
    begin = date(year, 1, 15)
    for step in range(0, 400):
        at = begin + timedelta(days=step)
        if lunar(at) == (day, month, year, leap):
            return at
    return None


_CAN, _CHI = ("Giáp", "Ất", "Bính", "Đinh", "Mậu", "Kỷ", "Canh", "Tân", "Nhâm", "Quý"), ("Tý", "Sửu", "Dần", "Mão", "Thìn", "Tỵ", "Ngọ", "Mùi", "Thân", "Dậu", "Tuất", "Hợi")


def _lunar_text(day: date) -> str:
    d, m, y, leap = lunar(day)
    return f"{d}/{m}{' nhuận' if leap else ''} âm lịch, năm {_CAN[(y + 6) % 10]} {_CHI[(y + 8) % 12]}"


_FEASTS: list[tuple[str, str, tuple[int, int], bool]] = [              # words, name, (day, month), lunar
    (r"(?:mung 1 |mong 1 )?tet(?: (?:nguyen dan|am(?: lich)?|ta|co truyen))?|tet nguyen dan|nam moi am(?: lich)?", "Tết Nguyên đán", (1, 1), True),
    (r"tet (?:duong(?: lich)?|tay)|nam moi(?: duong(?: lich)?)?", "Tết Dương lịch", (1, 1), False),
    (r"(?:tet |ram )?trung thu", "Trung thu", (15, 8), True), (r"(?:le )?(?:giang sinh|noel|christmas)", "Giáng sinh", (25, 12), False),
    (r"(?:le |ngay )?gio to(?: hung vuong)?", "Giỗ Tổ Hùng Vương", (10, 3), True), (r"(?:le |ngay )?(?:tinh nhan|valentine)", "Valentine", (14, 2), False),
    (r"(?:le )?quoc khanh", "Quốc khánh", (2, 9), False), (r"tet doan ngo", "Tết Đoan ngọ", (5, 5), True), (r"(?:le )?vu lan", "Vu lan", (15, 7), True), (r"halloween", "Halloween", (31, 10), False),
    (r"(?:ngay )?(?:ong )?cong ong tao|(?:dua |cung )?ong tao", "Ông Công ông Táo", (23, 12), True)]
_FEAST = "|".join(f"(?P<f{n}>{words})" for n, (words, *_r) in enumerate(_FEASTS))
_DATE = r"(?:ngay )?(?P<d>\d{1,2})(?:/| thang )(?P<m>\d{1,2})(?:(?:/| nam )(?P<y>\d{4}))?"
_YEAR = r"(?: (?:nam )?(?P<year>\d{4}|nay|sau|toi))?"
_BEFORE = r"(?:(?:vay|the|oi|u|ok|cho (?:toi|minh) hoi|cho hoi|tinh(?: giup(?: toi)?)?|bay gio|tinh tu hom nay)[ ,]+)*"
_AFTER = r"(?: (?:vay|the|nhi|a|roi|ban|nua|day|khong|ha|he))*"
_UNTIL = re.compile(rf"{_BEFORE}(?:(?:con|hon)(?: lai)?(?: khoang)? (?:bao nhieu|may|bao)(?: (?:ngay|lau))(?: nua)?|(?:bao nhieu|may) ngay nua|bao lau nua|bao gio|khi nao)(?: (?:la|thi|moi|se))*(?: (?:toi|den))?(?: (?:ngay|dip|le))? "
                    rf"(?:{_FEAST}|{_DATE}){_YEAR}(?P<am> am(?: lich)?)?{_AFTER}")
_WHEN = re.compile(rf"{_BEFORE}(?:{_FEAST}|{_DATE}){_YEAR}(?P<am> am(?: lich)?)?(?: (?:la|roi|vao|trung|nham|rot))*(?: (?:ngay|thu|hom))? ?(?:ngay )?(?:nao|may|bao nhieu|gi)(?: (?:duong|am)(?: lich)?)?{_AFTER}")
_TODAY = re.compile(rf"{_BEFORE}(?:xem )?(?P<day>hom nay|nay|ngay mai|mai|ngay kia|hom qua|am lich|lich am)(?: (?:la|thi))?(?: (?:thu may|ngay may|ngay bao nhieu|may|bao nhieu|ngay|thu))*(?:[ ,]*(?:va |ngay )*(?P<am>am(?: lich)?|lich am))?"
                    rf"(?: (?:la|hom nay|ngay mai|ngay|thu|may|bao nhieu|gi|nao))*{_AFTER}")
_LUNAR_DAY = re.compile(rf"{_BEFORE}(?:ngay )?(?:(?P<full>ram)|(?:mung|mong|ngay)? ?(?P<d>\d{{1,2}}|mot))(?: (?:thang )(?P<m>\d{{1,2}}|gieng|chap|nay|sau))?(?: am(?: lich)?)?{_YEAR}(?: am(?: lich)?)?(?: (?:la|vao|roi))*(?: (?:ngay|thu|hom))? (?:nao|may|bao nhieu|gi)(?: duong(?: lich)?)?{_AFTER}")


def _day_text(day: date) -> str:
    return f"{DAY_NAMES[day.weekday()][:1].upper()}{DAY_NAMES[day.weekday()][1:]}, {day:%d/%m/%Y}"


def _feast_day(day: int, month: int, is_lunar: bool, year: str, today: date) -> date | None:
    """This feast in the year that was said, else the next one."""
    first = {"nay": today.year, "sau": today.year + 1, "toi": today.year + 1}.get(year) or (int(year) if year else 0)
    for y in [first] if first else [today.year - 1, today.year, today.year + 1]:
        try:
            at = solar(day, month, y) if is_lunar else date(y, month, day)
        except ValueError:
            continue
        if at and (first or at >= today):
            return at
    return None


def _calendar(folded: str, now: datetime) -> str | None:
    today = now.date()
    found, until = _UNTIL.fullmatch(folded), True
    if not found:
        found, until = _WHEN.fullmatch(folded), False
    if found:
        n = next((n for n in range(len(_FEASTS)) if found[f"f{n}"]), None)
        if n is not None:
            _words, name, (day, month), is_lunar = _FEASTS[n]
        else:
            day, month, is_lunar, name = int(found["d"]), int(found["m"]), bool(found["am"]) and until, ""
            if not until and re.search(r"\bam(?: lich)?\b", folded) and not found["am"]:              # "24/12/2026 là ngày mấy âm lịch"
                at = _feast_day(day, month, False, found["y"] or found["year"] or str(today.year), today)
                return f"📅 {_day_text(at)} là {_lunar_text(at)}." if at else None
            is_lunar = is_lunar or bool(found["am"])
        at = _feast_day(day, month, is_lunar, found["y"] or found["year"] or "", today)
        if at is None:
            return None
        said = f"{name} là " if name else f"{day}/{month} âm lịch là " if is_lunar else ""
        if not until:
            left = (at - today).days
            return f"📅 {said}{_day_text(at)}{f' (còn {left} ngày)' if left > 0 else ' (hôm nay)' if not left else ''}."
        left = (at - today).days
        return f"📅 Hôm nay là {name or f'{at:%d/%m}'}." if not left else f"📅 Còn **{left} ngày**. {said}{_day_text(at)}." if left > 0 else f"📅 {said}{_day_text(at)}, đã qua {-left} ngày."
    if (found := _TODAY.fullmatch(folded)) and re.search(r"\bam\b", folded):
        day = today + timedelta(days={"ngay mai": 1, "mai": 1, "ngay kia": 2, "hom qua": -1}.get(found["day"], 1 if "ngay mai" in folded else 0))
        return f"📅 {_day_text(day)}, tức {_lunar_text(day)}."
    if (found := _LUNAR_DAY.fullmatch(folded)) and (found["full"] or re.search(r"\bam\b|\b(?:mung|mong|gieng|chap)\b", folded)):
        day = 15 if found["full"] else 1 if found["d"] == "mot" else int(found["d"])
        _d, month, year, _leap_now = lunar(today)
        said = found["m"] or ("nay" if found["full"] else "")
        if said in {"nay", "sau"}:
            start = today - timedelta(days=_d - 1)
            at = next((start + timedelta(days=n) for n in range(32 if said == "sau" else 0, 63) if lunar(start + timedelta(days=n))[0] == day), None)
        else:
            number = {"gieng": 1, "chap": 12, "": month}.get(said) or int(said)
            at = _feast_day(day, number, True, found["year"] or "", today) if 1 <= number <= 12 else None
        return f"📅 {'Rằm' if found['full'] else f'Ngày {day} âm'} là {_day_text(at)}." if at else None
    return None


# --------------------------------------------------------------------------- the hub itself
_REQUESTS = re.compile(r"(?=.*\b(?:request|requests|quota|luot (?:goi|dung|hoi)|token|han muc)\b)(?:(?:tong|tat ca|cho (?:toi|minh)|xem|hub|ban|toi|minh|hom nay|ngay hom nay|vay|con|da|dang|the|request|quota|luot goi)[ ,]+)*(?:(?:con|da|dung|het|ton|xai|goi|duoc|co) )*"
                       r"(?:(?:bao nhieu|may|nhieu|tong|so) )?.{0,24}?\b(?:request|requests|quota|luot (?:goi|dung|hoi)|token|han muc)\b.{0,48}")
_REQUESTS_NOT = re.compile(r"\b(?:api|http|post|get|pull|code|server|web|sua|viet|tao|la gi|mua|tang|merge|gui|khach|nguoi|axios|fetch)\b")
_SO_FAR = re.compile(r"(?:(?:vay|the|con)[ ,]+)*(?:hom nay|ngay nay|nay)?(?: ?(?:da|hub|ban|toi))*(?: ?(?:dung|xai|ton|goi))(?: het)? (?:bao nhieu|may|nhieu)(?: (?:roi|vay|the|a))*")
_CAN_DO = re.compile(r"(?:(?:vay|the|chao|ban oi|hi|hello)[ ,]+)*(?:ban|hub|agent hub|bot)(?: (?:co the|co))? (?:lam|giup)(?: (?:duoc|toi|minh))*(?: (?:nhung|cac))?(?: (?:viec|thu))? (?:gi|nao)(?: (?:vay|the|khong|cho toi|nhi|a|duoc))*")
_BUILD = re.compile(r"(?:(?:cho (?:toi|minh)|xem|gui|ve|hinh|anh|so do|mo ta|noi ve)[ ,]+)*(?:toi |minh )?(?:(?:kien truc|so do|cau truc)(?: (?:kien truc|cac|cua|ve|he thong))*(?: agents?)?(?: (?:cua|trong))? (?:ban|agent hub|hub|agents? cua ban)|(?:kien truc|so do) agent hub)(?: (?:di|nhe|voi|gom gi|the nao|ra sao))*")


def _usage() -> str:
    from .usage import UsageLedger, known_limits, seconds_until_quota_reset
    used: dict[str, int] = {}
    for _agent, model, requests, *_rest in UsageLedger().summary():
        used[model] = used.get(model, 0) + int(requests or 0)
    limits = {m: limit.rpd for m, limit in known_limits().items() if limit.rpd}
    lines = [f"🔢 Hôm nay hub đã dùng {sum(used.values())} request."]
    for model, n in sorted(used.items(), key=lambda kv: -kv[1])[:6]:
        lines.append(f"- {model}: {n}/{limits[model]}, còn {max(0, limits[model] - n)}" if model in limits else f"- {model}: {n}")
    resets = datetime.now() + timedelta(seconds=seconds_until_quota_reset())
    return "\n".join(lines) + f"\nĐếm lại từ đầu lúc {resets:%H:%M}." + ("" if any(m in limits for m in used) else " Hub chưa biết gói của bạn cho bao nhiêu request mỗi ngày; muốn thấy số còn lại thì khai HUB_LIMITS trong .env.")


CAN_DO = """Tôi làm được, bạn cứ nói bình thường:
- **Máy tính**: mở/đóng ứng dụng, âm lượng, độ sáng, chụp màn hình, tắt máy, xem máy đang chạy gì.
- **YouTube**: "mở nhạc chill", "bài khác", "tua tới phút 2".
- **File**: tìm và gửi, tạo thư mục, đổi tên, chuyển, nén, sửa PDF/ảnh, tính bảng Excel.
- **Nhắc và canh**: "8h tối nhắc uống thuốc", "render xong thì báo tôi", "mỗi sáng 7h gửi tin".
- **Hỏi đáp**: tra web có nguồn, tỷ giá, thời tiết, dịch, viết, tính toán.
- **Code**: viết, sửa, chạy dự án; bạn duyệt trước khi ghi.
Lệnh đầy đủ: /help"""


def _build() -> str:
    from .registry import AGENTS
    return ("🧩 Tôi chưa có ảnh, đây là sơ đồ chữ:\n"
            "Bạn (Telegram, cửa sổ chat, VS Code)\n→ **Lệnh nhanh** bằng code, 0 request: máy tính, YouTube, nhắc việc, file\n→ không có lệnh thì **bộ điều phối** chọn agent theo từ khoá, còn lại **chat** tự trả lời hoặc chuyển việc:\n"
            f"   {', '.join(a.name for a in AGENTS)}\n→ mọi lần gọi model đi qua một cổng: che thông tin riêng, đếm hạn mức, Gemini trước, nhà cung cấp khác dự phòng.")


# "15% của 2 triệu 350 là bao nhiêu", then "chia cho 3 người thì mỗi người nhiêu"
_NUMBER = r"\d[\d.,]*(?: ?(?:k|nghin|ngan|trieu|tr|cu|ty|ti)\b(?: ?\d+(?![\d.,]*%))?(?: ruoi\b)?|(?:k|tr|ty)\d*)?"
_OPERATORS = {"+": r"\+|cong(?: them)?|them", "-": r"-|tru(?: di)?|bot(?: di)?", "*": r"\*|x|×|nhan(?: voi| cho)?", "/": r"/|:|÷|chia(?: deu)?(?: ra)?(?: cho)?(?: thanh)?"}
_MATH = re.compile(rf"(?P<pct>\d[\d.,]* ?(?:%|phan tram))|(?P<n>{_NUMBER})|(?P<of>cua\b)|(?P<less>(?:duoc )?giam(?: gia)?\b)|(?P<more>tang(?: them)?\b)|(?P<op>\+|\*|×|÷|/|:|-|(?:x(?= ?\d)|cong(?: them)?\b|them\b|tru(?: di)?\b|bot(?: di)?\b|nhan(?: voi| cho)?\b|chia(?: deu)?(?: ra)?(?: cho)?(?: thanh)?\b))|(?P<b>[()])")
_MATH_ASK = re.compile(r"\b(?:bao nhieu|nhieu|nhiu|may|tinh)\b|[=?]")
_MATH_REST = re.compile(r"(?:[ ,=?]|\b(?:la|bang|ra|duoc|thi|con|lai|bao nhieu|nhieu|nhiu|may|tinh|giup|cho|toi|minh|em|hay|ban|vay|the|roi|nha|nhe|a|di|moi|nguoi|dong|vnd|d|phan|ket qua|het|tong|so do)\b)*")


def _math(raw: str, ctx) -> str | None:
    """Plain arithmetic in words or signs; a sentence that starts with a sign goes on from the last result."""
    folded = fold(raw)
    if len(folded) != len(raw) or not re.search(r"\d", folded):
        return None
    found = list(_MATH.finditer(folded))
    if not _MATH_REST.fullmatch(_MATH.sub(" ", folded)):
        return None
    last = activity.latest(ctx, 900)
    before = re.search(r"= \*\*(-?[\d.,]+)\*\*", last["done"]) if last and last["done"].startswith("🧮") else None
    parts: list = [(m.lastgroup, m.group(m.lastgroup)) for m in found]
    if parts and parts[0][0] in {"op", "less", "more"} and before:
        parts.insert(0, ("n", before[1]))
    elif not _MATH_ASK.search(raw) and not _MATH_ASK.search(folded) and not (parts[:1] and parts[0][0] == "pct" and len(parts) == 3):
        return None                                                   # "24/12", "3-4" alone are not sums
    sum_, shown, percent = "", [], None
    kinds = [k for k, _v in parts]
    if kinds.count("n") + kinds.count("pct") < 2:
        return None
    for at, (kind, word) in enumerate(parts):
        after = kinds[at + 1] if at + 1 < len(kinds) else ""
        if kind == "pct":
            percent = amount(re.sub(r"%|phan tram", "", word))
            if percent is None:
                return None
            if at and kinds[at - 1] in {"less", "more"}:              # "350k giảm 20%"
                sum_, percent = f"({sum_})*(1{'-' if kinds[at - 1] == 'less' else '+'}{percent!r}/100)", None
                shown.append(f"{word.strip()}")
            elif after == "of":
                sum_ += f"{percent!r}/100"
                shown.append(word.strip())
            else:
                return None
        elif kind == "of":
            if not at or kinds[at - 1] != "pct" or after != "n":
                return None
            sum_ += "*"
            shown.append("của")
        elif kind in {"less", "more"}:
            if after != "pct" or not sum_:
                return None
            shown.append("giảm" if kind == "less" else "tăng")
        elif kind == "op":
            sign = next(s for s, words in _OPERATORS.items() if re.fullmatch(words, word.strip()))
            sum_ += sign
            shown.append({"*": "×", "/": "÷"}.get(sign, sign))
        elif kind == "b":
            sum_ += word
            shown.append(word)
        else:
            value = 0.0 if re.fullmatch(r"0+", word.strip()) else amount(word)
            if value is None or at and kinds[at - 1] in {"n", "pct"}:
                return None
            sum_ += f"{value!r}"
            shown.append(_plain(value))
    try:
        result = _work_out(ast.parse(sum_, mode="eval").body)
    except ZeroDivisionError:
        return "🧮 Không chia được cho 0."
    except (SyntaxError, ValueError, OverflowError):
        return None
    each = " mỗi người" if "moi nguoi" in folded else ""
    return f"🧮 {' '.join(shown).replace('( ', '(').replace(' )', ')')} = **{_plain(result)}**{each}"


def _plain(value: float) -> str:
    value = round(value, 2)
    return _vn(value) if value == int(value) else _vn(value, 2).rstrip("0")


def _work_out(node) -> float:
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return float(node.value)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        return -_work_out(node.operand)
    signs = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv}
    if isinstance(node, ast.BinOp) and type(node.op) in signs:
        return signs[type(node.op)](_work_out(node.left), _work_out(node.right))
    raise ValueError("not a sum")


def natural(text: str, ctx, now: datetime | None = None) -> str | None:
    raw = unicodedata.normalize("NFC", " ".join((text or "").split())).casefold().strip(" .!?…")
    if not raw or len(raw) > 110 or "\n" in (text or "").strip():
        return None
    folded, now = fold(raw), now or datetime.now()
    if _CAN_DO.fullmatch(folded):
        return CAN_DO
    if _BUILD.fullmatch(folded):
        return _build()
    if _REQUESTS.fullmatch(folded) and not _REQUESTS_NOT.search(folded) and re.search(r"\b(?:bao nhieu|may|tong|con|het)\b", folded):
        return _usage()
    if _SO_FAR.fullmatch(folded) and (last := activity.latest(ctx, 900)) and last["done"].startswith("🔢"):
        return _usage()
    if done := _calendar(folded, now) or _math(raw, ctx):
        return done
    try:
        return _money(raw)
    except Exception:                                                 # no network, a source that changed: an agent looks it up
        swallowed()
        return None


def fact_command(arg: str, ctx) -> str:
    from .quick import Reply
    return natural(arg, ctx) or Reply("Dùng: `/fact 250 usd bằng bao nhiêu tiền việt` · `15% của 2 triệu là bao nhiêu` · `tỷ giá usd` · `giá bitcoin` · `âm lịch hôm nay` · `còn bao nhiêu ngày nữa tới tết` · `hôm nay dùng bao nhiêu request`", ok=False)
