"""/collect: rows come only from what the pages say; search, pages and the model are fakes."""
import pytest
from hub import collect as c
from hub import places, quick
from hub.agents.data.table import load
from hub.collect import Row, Table

CTX = quick.Context("telegram", 5, 5)
PAGES = {
    "https://a.example/cafe": "Quán Mộc, 12 Lê Lợi, Quận 1, mở 7h-22h. " * 3 + "Cà phê Sớm - 5 Nguyễn Huệ, điện thoại 0905123456.",
    "https://b.example/list": "Danh sách quán: The Corner ở 99 Pasteur; giá 45.000. Quán Mộc ở 12 Lê Lợi." + " x" * 60,
}


class Model:
    def __init__(self, *tables):
        self.tables, self.prompts = list(tables), []

    def with_structured_output(self, _schema):
        return self

    def invoke(self, prompt):
        self.prompts.append(prompt)
        table = self.tables.pop(0)
        if isinstance(table, Exception):
            raise table
        return table


@pytest.fixture(autouse=True)
def no_map(monkeypatch):
    monkeypatch.setattr(places, "_get", lambda *_a: 1 / 0)
    monkeypatch.setattr(places, "find", lambda *_a: None)


def search(_query):
    return [{"url": u} for u in [*PAGES, "https://dead.example/"]]


def read(url):
    return PAGES[url]


def test_only_what_the_pages_say_is_kept():
    model = Model(Table(columns=["Tên", "Địa chỉ", "Giá"], rows=[
        Row(source=1, cells=["Quán Mộc", "12 Lê Lợi, Quận 1", "30.000"]),          # the price is not on the page
        Row(source=1, cells=["Quán Bịa", "1 Đường Ảo", ""]),                        # made up
        Row(source=1, cells=["The Corner", "99 Pasteur", "45.000"]),                # wrong page number
        Row(source=2, cells=["quán mộc", "12 Lê Lợi", ""]),                         # the same place twice
        Row(source=1, cells=["Cà phê Sớm", "5 Nguyễn Huệ"])]))
    reply = c.collect("10 quán cà phê ở quận 1, kèm địa chỉ, giá ra excel", model, search, read)
    assert "**3 dòng** từ 2 trang (bạn cần 10)" in reply and "bỏ 1 dòng và để trống 1 ô" in reply
    table = load(reply.files[0])
    assert table.columns == ["Tên", "Địa chỉ", "Giá", "Nguồn"]
    rows = {r[0]: r for r in table.rows}
    assert set(rows) == {"Quán Mộc", "The Corner", "Cà phê Sớm"} and not rows["Quán Mộc"][2]
    assert rows["The Corner"][3] == "https://b.example/list" and rows["The Corner"][2] == 45000
    assert len(model.prompts) == 1 and "DỮ LIỆU" in model.prompts[0]


def test_stops_at_three_requests_and_keeps_partial_results(monkeypatch):
    monkeypatch.setattr(c, "BATCH_CHARS", 10)                # one page per request
    good = Table(columns=["Tên"], rows=[Row(source=1, cells=["Quán Mộc"])])
    reply = c.collect("5 quán cà phê", Model(good, RuntimeError("hết quota")), search, read)
    assert "**1 dòng**" in reply
    assert "hết quota" in c.collect("5 quán cà phê", Model(RuntimeError("hết quota")), search, read)
    many = {f"https://s{i}.example/": f"Mục {i} " * 20 for i in range(6)}
    model = Model(*[Table(columns=["Tên"], rows=[])] * 6)
    c.collect("5 mục", model, lambda _q: [{"url": u} for u in many], many.get)
    assert len(model.prompts) == c.MAX_REQUESTS


def test_given_link_and_nothing_found():
    model = Model(Table(columns=["Tên"], rows=[Row(source=1, cells=["The Corner"])]))
    reply = c.collect("https://b.example/list tên quán", model, lambda _q: 1 / 0, read)
    assert "**1 dòng**" in reply
    assert "không trang nào đọc được" in c.collect("https://dead.example/ tên", Model(), search, read)
    assert "Không tìm được trang" in c.collect("abc xyz", Model(), lambda _q: [], read)
    assert "/collect" in c.collect_command("", CTX)


@pytest.mark.parametrize("text, count, query", [
    ("20 quán cà phê ở quận 1, kèm địa chỉ", 20, "20 quán cà phê ở quận 1, kèm địa chỉ"),
    ("lấy danh sách trường mầm non ở Đà Nẵng ra file excel giúp tôi", 20, "trường mầm non ở Đà Nẵng"),
    ("gom 5 khách sạn ở Huế kèm giá rồi lưu vào excel", 5, "5 khách sạn ở Huế kèm giá"),
])
def test_parse(text, count, query):
    parsed = c.parse(text)
    assert parsed["count"] == count and parsed["query"] == query


@pytest.mark.parametrize("text, ours", [
    ("lấy 20 quán cà phê ở quận 1 kèm địa chỉ ra excel", True), ("tổng hợp giá iPhone ở các cửa hàng vào file excel", True),
    ("tìm file excel trong downloads", False), ("phân tích file excel này", False), ("tạo hàm đọc excel trong project của tôi", False),
    ("lấy danh sách quán cà phê", False),
])
def test_sentences(text, ours):
    assert bool(quick.as_command(text, CTX)) is ours


def test_phone_numbers_keep_their_zero():
    assert c._number("0905123456") == "0905123456" and c._number("1.200.000") == 1_200_000 and c._number("45.000đ") == "45.000đ"


# --------------------------------------------------------------------------- places from the open map
FIND = places.find


def feature(name, lon=106.7, lat=10.77, **info):
    return {"properties": {"name": name, **info}, "geometry": {"coordinates": [lon, lat]}}


def fake_map(params):
    values = dict(params)
    if values.get("osm_tag") == "boundary":
        return [feature("Quận 12", extent=[1, 2, 3, 1]), feature("Quận 1", extent=[106.68, 10.79, 106.71, 10.75])]
    assert values["osm_tag"] == "amenity:cafe" and values["bbox"] == "106.68000,10.75000,106.71000,10.79000"
    return [feature(f"Quán {i}", housenumber=str(i), street="Lê Lợi", district="Bến Thành", city="TP HCM") for i in range(30)] \
        + [feature("Quán không địa chỉ"), feature("Quán 1", street="Lê Lợi")]


def test_places_cost_no_request():
    request = "20 quán cà phê ở quận 1, kèm địa chỉ, giờ mở cửa"
    reply = c.collect(request, Model(), lambda _q: 1 / 0, read, lambda q, n: FIND(q, n, fake_map))
    table = load(reply.files[0])
    assert "**20 địa điểm** ở Quận 1 · 0 request" in reply and "không có giá" in reply
    assert len(table.rows) == 20 and table.rows[0][:3] == ["Quán 0", "0 Lê Lợi", "Bến Thành"]


def test_places_falls_back_to_the_web():
    model = Model(Table(columns=["Tên"], rows=[Row(source=1, cells=["Quán Mộc"])]))
    assert "**1 dòng**" in c.collect("3 quán cà phê ở quận 1", model, search, read, lambda *_a: 1 / 0)
    assert places.parse("so sánh giá iphone ở các cửa hàng") is None and places.parse("quán cà phê đẹp") is None
    assert places.parse("khách sạn gần hội an, kèm giá")[2] == "hoi an"
    assert places.locate("quan 1", fake_map)["name"] == "Quận 1" and places.locate("hue", lambda _p: []) is None
