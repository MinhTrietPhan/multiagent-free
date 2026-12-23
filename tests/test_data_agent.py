"""Data Agent: files load without pandas, plain questions cost 0 requests, the model only fills a checked query."""
import json
import zipfile
from datetime import date

import pytest
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import MemorySaver

from hub import build_hub
from hub.agents.base import AgentSpec
from hub.agents.data import query as dq
from hub.agents.data.agent import build_data_node, parse_request
from hub.agents.data.table import DATE, NUMBER, TEXT, DataError, load, overview, parse_number, schema_text
from hub.supervisor import keyword_route

CSV = """Ngày;Khu vực;Sản phẩm;Số lượng;Doanh thu
02/01/2024;Bắc;Áo;5;1.200.000
15/01/2024;Nam;Áo;3;800.000
03/02/2024;Nam;Mũ;9;450.000
20/02/2024;Trung;Giày;2;2.000.000
05/03/2024;Nam;Giày;1;1.000.000
"""


@pytest.fixture()
def sales(tmp_path, monkeypatch):
    monkeypatch.setenv("HUB_DATA_DIR", str(tmp_path / "hubdata"))
    path = tmp_path / "ban-hang.csv"
    path.write_text(CSV, encoding="utf-8")
    return path


def no_llm(*_):
    raise AssertionError("LLM must not be called")


class FakeModel:
    def __init__(self, query, calls):
        self.query, self.calls = query, calls

    def with_structured_output(self, schema):
        assert schema is dq.Query
        return self

    def invoke(self, prompt):
        self.calls.append(prompt)
        return self.query


def ask(node, text, state=None):
    out = node({**(state or {}), "messages": [HumanMessage(text)]})
    return out["messages"][-1].content, out.get("active_dataset", (state or {}).get("active_dataset"))


# --------------------------------------------------------------------------- loading
def test_csv_types_vietnamese_numbers_and_dates(sales):
    table = load(sales)
    assert table.types == {"Ngày": DATE, "Khu vực": TEXT, "Sản phẩm": TEXT, "Số lượng": NUMBER, "Doanh thu": NUMBER}
    assert table.col("Doanh thu") == [1_200_000, 800_000, 450_000, 2_000_000, 1_000_000]
    assert table.col("Ngày")[0] == date(2024, 1, 2)


@pytest.mark.parametrize("text, expected", [("1.234.567", 1234567), ("1,234,567.5", 1234567.5), ("1,5", 1.5),
                                            ("12%", 12), ("₫1,200", 1200), ("(300)", -300), ("abc", None),
                                            ("", None), ("2024-01-02", None)])
def test_parse_number(text, expected):
    assert parse_number(text) == expected


def test_json_and_jsonl(tmp_path):
    (tmp_path / "a.json").write_text(json.dumps({"items": [{"x": 1, "y": "a"}, {"x": 2, "z": True}]}), encoding="utf-8")
    table = load(tmp_path / "a.json")
    assert table.columns == ["x", "y", "z"] and table.col("x") == [1, 2]
    (tmp_path / "b.jsonl").write_text('{"n": 1}\n{"n": 2}\n', encoding="utf-8")
    assert load(tmp_path / "b.jsonl").col("n") == [1, 2]


def write_xlsx(path, rows, sheet="Doanh số"):
    """A minimal .xlsx: shared strings, numbers and one date-formatted column (style 1 = numFmt 14)."""
    strings, cells_xml = [], []
    for r, row in enumerate(rows, start=1):
        cells = []
        for c, value in enumerate(row):
            ref = f"{chr(65 + c)}{r}"
            if isinstance(value, date):
                serial = (value - date(1899, 12, 30)).days
                cells.append(f'<c r="{ref}" s="1"><v>{serial}</v></c>')
            elif isinstance(value, (int, float)):
                cells.append(f'<c r="{ref}"><v>{value}</v></c>')
            else:
                strings.append(value)
                cells.append(f'<c r="{ref}" t="s"><v>{len(strings) - 1}</v></c>')
        cells_xml.append(f'<row r="{r}">{"".join(cells)}</row>')
    ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
    rel = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
    with zipfile.ZipFile(path, "w") as book:
        book.writestr("xl/workbook.xml", f'<workbook {ns} {rel}><sheets><sheet name="{sheet}" sheetId="1" '
                                         f'r:id="rId1"/></sheets></workbook>')
        book.writestr("xl/_rels/workbook.xml.rels",
                      '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                      '<Relationship Id="rId1" Target="worksheets/sheet1.xml" Type="x"/></Relationships>')
        book.writestr("xl/sharedStrings.xml", f'<sst {ns}>' + "".join(f"<si><t>{s}</t></si>" for s in strings) + "</sst>")
        book.writestr("xl/styles.xml", f'<styleSheet {ns}><cellXfs><xf numFmtId="0"/><xf numFmtId="14"/></cellXfs>'
                                       "</styleSheet>")
        book.writestr("xl/worksheets/sheet1.xml", f'<worksheet {ns}><sheetData>{"".join(cells_xml)}</sheetData></worksheet>')


def test_xlsx_without_openpyxl(tmp_path):
    path = tmp_path / "s.xlsx"
    write_xlsx(path, [["Ngày", "Khu vực", "Doanh thu"], [date(2024, 1, 5), "Bắc", 100], [date(2024, 2, 1), "Nam", 250.5]])
    table = load(path)
    assert table.sheet == "Doanh số"
    assert table.types == {"Ngày": DATE, "Khu vực": TEXT, "Doanh thu": NUMBER}
    assert table.col("Ngày") == [date(2024, 1, 5), date(2024, 2, 1)] and table.col("Doanh thu") == [100, 250.5]


def test_refuses_secret_names_and_unknown_types(tmp_path):
    (tmp_path / ".env").write_text("A=1", encoding="utf-8")
    (tmp_path / "x.parquet").write_bytes(b"PAR1")
    with pytest.raises(DataError):
        load(tmp_path / ".env")
    with pytest.raises(DataError, match="Chưa hỗ trợ"):
        load(tmp_path / "x.parquet")


def test_overview_and_schema(sales):
    table = load(sales)
    text = overview(table)
    assert "5 dòng × 5 cột" in text and "2024-01-02 → 2024-03-05" in text and "hay gặp: Nam (3)" in text
    schema = schema_text(table, 2)
    assert "Doanh thu (number" in schema and schema.count("vd") == 5
    assert "2.000.000" not in schema                                   # typed values, not raw text


# --------------------------------------------------------------------------- Python rules
@pytest.mark.parametrize("question, rows", [
    ("tổng doanh thu theo khu vực", [["Nam", 2_250_000], ["Trung", 2_000_000], ["Bắc", 1_200_000]]),
    ("top 2 sản phẩm theo số lượng", [["Mũ", 9], ["Áo", 8]]),
    ("sản phẩm nào doanh thu cao nhất", [["Giày", 3_000_000], ["Áo", 2_000_000], ["Mũ", 450_000]]),
    ("tổng doanh thu theo tháng", [["2024-01", 2_000_000], ["2024-02", 2_450_000], ["2024-03", 1_000_000]]),
    ("đếm theo khu vực", [["Nam", 3], ["Bắc", 1], ["Trung", 1]]),
    ("có bao nhiêu dòng", [[5]]),
    ("trung bình số lượng", [[4]]),
])
def test_rules_answer_plain_questions(sales, question, rows):
    table = load(sales)
    spec = dq.rule_query(table, question)
    assert spec is not None, question
    _, got, _ = dq.execute(table, spec)
    assert got[:len(rows)] == rows


@pytest.mark.parametrize("question", ["doanh thu năm 2024 theo khu vực", "khu vực Nam bán gì", "giải thích dữ liệu",
                                      "doanh thu lớn hơn 1 triệu", "tỉ lệ khách quay lại"])
def test_unclear_or_filtered_questions_go_to_the_model(sales, question):
    assert dq.rule_query(load(sales), question) is None


def test_group_by_two_columns_and_two_metrics(sales):
    table = load(sales)
    spec = dq.rule_query(table, "doanh thu và số lượng theo khu vực")
    columns, rows, _ = dq.execute(table, spec)
    assert columns == ["Khu vực", "tổng Doanh thu", "tổng Số lượng"] and rows[0] == ["Nam", 2_250_000, 13]
    spec = dq.rule_query(table, "tổng doanh thu theo khu vực và sản phẩm")
    assert spec.group_by == ["Khu vực", "Sản phẩm"]


# --------------------------------------------------------------------------- executing model queries
def test_execute_filters_dates_and_sorting(sales):
    table = load(sales)
    query = dq.Query(filters=[dq.Filter(column="ngày", op=">=", value="2024-02-01"),
                              dq.Filter(column="Khu vực", op="=", value="nam")],
                     metrics=[dq.Metric(column="Doanh thu", agg="sum")])
    columns, rows, matched = dq.execute(table, query)
    assert matched == 2 and rows == [[1_450_000]]
    listing = dq.Query(select=["Sản phẩm", "Doanh thu"], sort_by="Doanh thu", limit=2)
    assert dq.execute(table, listing)[1] == [["Giày", 2_000_000], ["Áo", 1_200_000]]


def test_bad_model_queries_are_rejected(sales):
    table = load(sales)
    with pytest.raises(dq.QueryError, match="không có cột"):
        dq.execute(table, dq.Query(metrics=[dq.Metric(column="Lợi nhuận", agg="sum")]))
    with pytest.raises(dq.QueryError, match="không phải số"):
        dq.execute(table, dq.Query(filters=[dq.Filter(column="Số lượng", op=">", value="nhiều")]))
    with pytest.raises(dq.QueryError, match="không phải số"):
        dq.execute(table, dq.Query(metrics=[dq.Metric(column="Khu vực", agg="sum")]))


# --------------------------------------------------------------------------- the agent
def test_parse_request():
    assert parse_request('/data "D:\\số liệu\\bán hàng.xlsx" | tổng theo tháng') == (
        "D:\\số liệu\\bán hàng.xlsx", "tổng theo tháng", "")
    assert parse_request("/data D:\\x\\s.xlsx sheet Q1 | đếm theo khu vực") == ("D:\\x\\s.xlsx", "đếm theo khu vực", "Q1")
    assert parse_request("/data data/sales.csv") == ("data/sales.csv", "", "")
    assert parse_request("tổng doanh thu theo tháng") == ("", "tổng doanh thu theo tháng", "")


def test_agent_overview_then_follow_up_with_zero_requests(sales):
    node = build_data_node(llm_factory=no_llm)
    text, dataset = ask(node, f"/data {sales}")
    assert "5 dòng × 5 cột" in text and "0 request" in text and dataset["path"] == str(sales)
    text, _ = ask(node, "tổng doanh thu theo khu vực, vẽ biểu đồ", {"active_dataset": dataset})
    assert "| Nam | 2,250,000 |" in text and "0 request (Python hiểu câu hỏi)" in text
    chart = text.split("Biểu đồ: ")[1].split("\n")[0]
    assert chart.endswith(".svg") and "<svg" in open(chart, encoding="utf-8").read()


def test_agent_asks_the_model_once_with_schema_only(sales):
    calls = []
    query = dq.Query(filters=[dq.Filter(column="Doanh thu", op=">", value=900000)],
                     group_by=["Khu vực"], metrics=[dq.Metric(column="Doanh thu", agg="sum")], title="Đơn lớn")
    node = build_data_node(llm_factory=lambda key: FakeModel(query, calls))
    text, _ = ask(node, f"/data {sales} | doanh thu các đơn lớn hơn 900 nghìn theo khu vực")
    assert len(calls) == 1 and "Đơn lớn" in text and "3/5 dòng" in text and "1 request" in text
    assert "05/03/2024" not in calls[0] and "Giày" in calls[0]            # schema + samples, never the raw rows
    calls.clear()
    unsupported = dq.Query(unsupported="không có cột khách hàng")
    node = build_data_node(llm_factory=lambda key: FakeModel(unsupported, calls))
    text, _ = ask(node, f"/data {sales} | tỉ lệ khách quay lại")
    assert "không trả lời được" in text and "khách hàng" in text


def test_agent_without_file_or_llm(sales, monkeypatch):
    node = build_data_node(llm_factory=no_llm)
    assert "Chưa có file dữ liệu" in ask(node, "/data tổng theo tháng")[0]
    monkeypatch.setenv("HUB_DATA_LLM", "false")
    text, _ = ask(node, f"/data {sales} | doanh thu năm 2024 theo khu vực")
    assert "HUB_DATA_LLM=false" in text


def test_hub_remembers_the_file_across_turns(sales):
    app = build_hub([AgentSpec("data", "data", build_data_node(llm_factory=no_llm)),
                     AgentSpec("chat", "chat", lambda s: {"messages": []})],
                    llm_factory=no_llm, checkpointer=MemorySaver())
    config = {"configurable": {"thread_id": "t"}}
    app.invoke({"messages": [HumanMessage(f"/data {sales}")], "forced": "data"}, config)
    out = app.invoke({"messages": [HumanMessage("top 1 khu vực theo doanh thu")], "forced": None}, config)
    assert "| Nam | 2,250,000 |" in out["messages"][-1].content


# --------------------------------------------------------------------------- routing
NAMES = ["qa", "search", "context", "research", "code", "git", "run", "data", "chat"]


@pytest.mark.parametrize("text, last, expected", [
    ("phân tích D:\\so-lieu\\ban-hang.xlsx", None, "data"),
    ("sales.csv", None, "data"),
    ("tổng doanh thu theo tháng", "data", "data"),
    ("sửa hàm đọc data.csv trong loader.py", None, "code"),
    ("cảm ơn", "data", "chat"),
])
def test_routing(text, last, expected):
    assert keyword_route(text, NAMES, last) == expected


def test_routing_leaves_unrelated_questions_alone():
    assert keyword_route("tổng doanh thu theo tháng", NAMES, None) != "data"
    assert keyword_route("đọc file sales.csv bằng pandas thế nào?", NAMES, None) != "data"


# --------------------------------------------------------------------------- never a wrong total without a word
def table_of(tmp_path, text):
    path = tmp_path / "bang.csv"
    path.write_text(text, encoding="utf-8")
    return load(path)


@pytest.mark.parametrize("cells, values", [
    (["1,200", "3,400", "2,500"], [1200, 3400, 2500]),                       # English thousands
    (["1,234,567", "2,234,567"], [1234567, 2234567]),
    (["1,200", "12.5"], [1200, 12.5]),
    (["1,234.50", "980"], [1234.5, 980]),
    (["0,125", "1,250", "2,375"], [0.125, 1.25, 2.375]),                     # "0,125" can only be a decimal
    (["1,5", "2,375"], [1.5, 2.375]),
    (["0.125", "1.250", "2.375"], [0.125, 1.25, 2.375]),
    (["1.200", "3.400"], [1200, 3400]),                                      # Vietnamese thousands
    (["1.200", "12,5"], [1200, 12.5]),
    (["1.234.567,5", "980"], [1234567.5, 980]),
    (["1,5", "2.5"], [1.5, 2.5]),                                            # both used as decimals
    (["-1,200", "(3,400)"], [-1200, -3400]),
])
def test_the_number_style_is_read_from_the_whole_column(tmp_path, cells, values):
    assert table_of(tmp_path, "Tên;Giá\n" + "".join(f"a;{c}\n" for c in cells)).col("Giá") == values


def test_an_unclear_comma_is_said_in_the_answer(tmp_path):
    table = table_of(tmp_path, "Tên;Giá\na;1,200\nb;3,400\n")
    spec = dq.rule_query(table, "tổng giá")
    text = dq.render(table, spec, *dq.execute(table, spec))
    assert "4,600" in text and "`1,200`" in text and "hàng nghìn" in text
    clear = table_of(tmp_path, "Tên;Giá\na;1,234.5\nb;3,400\n")
    assert "hàng nghìn" not in dq.render(clear, spec, *dq.execute(clear, spec))


@pytest.mark.parametrize("question", [
    "tổng doanh thu của Nam", "tổng doanh thu miền Nam", "doanh thu trung bình của khách hàng An", "tổng doanh thu sản phẩm Áo",
    "tổng doanh thu theo khu vực trừ Bắc", "tổng doanh thu và lợi nhuận", "tổng và trung bình doanh thu", "tổng doanh thu theo khách hàng",
    "tổng doanh thu theo khu vực tăng dần", "tổng doanh thu theo số lượng", "tháng nào doanh thu cao nhất"])
def test_a_word_the_rules_do_not_know_goes_to_the_model(sales, question):
    assert dq.rule_query(load(sales), question) is None


@pytest.mark.parametrize("question", [
    "cho tôi biết tổng doanh thu là bao nhiêu", "tính tổng doanh thu theo từng khu vực giúp tôi nhé", "vẽ biểu đồ doanh thu theo tháng",
    "file này có bao nhiêu dòng vậy", "tổng doanh thu của tất cả khu vực", "doanh thu của từng sản phẩm",
    "top 3 khu vực có doanh thu cao nhất", "show total doanh thu by khu vực"])
def test_filler_words_still_cost_no_request(sales, question):
    assert dq.rule_query(load(sales), question) is not None


def test_a_month_column_of_numbers_is_grouped_not_added(tmp_path):
    table = table_of(tmp_path, "Tháng;Khu vực;Doanh thu\n2;Nam;200\n1;Nam;100\n10;Bắc;300\n1;Bắc;50\n")
    assert dq.execute(table, dq.rule_query(table, "tổng doanh thu theo tháng"))[1] == [[1, 150], [2, 200], [10, 300]]
    assert dq.execute(table, dq.rule_query(table, "tháng nào doanh thu cao nhất"))[1][0] == [10, 300]
    columns, _rows, _ = dq.execute(table, dq.rule_query(table, "tổng doanh thu theo khu vực và tháng"))
    assert columns == ["Khu vực", "Tháng", "tổng Doanh thu"]
    years = table_of(tmp_path, "Năm;Doanh thu\n2024;20\n2023;10\n")
    assert dq.execute(years, dq.rule_query(years, "tổng doanh thu theo năm"))[1] == [[2023, 10], [2024, 20]]
    assert dq.rule_query(years, "tổng doanh thu theo tháng") is None          # the table has no months


def test_a_long_timeline_is_not_cut_without_a_word(tmp_path):
    from datetime import timedelta
    rows = "".join(f"{date(2024, 1, 1) + timedelta(days=n)};1\n" for n in range(250))
    table = table_of(tmp_path, "Ngày;Doanh thu\n" + rows)
    spec = dq.rule_query(table, "tổng doanh thu theo ngày")
    text = dq.render(table, spec, *dq.execute(table, spec))
    assert "2024-06-30" in text and "50 nhóm" in text                          # 200 shown, 50 more are named


def test_dates_with_and_without_a_time_in_one_column(tmp_path):
    table = table_of(tmp_path, "Ngày;Tiền\n2024-01-01 10:00;1\n2024-01-02;2\n2024-02-03 08:30:15;4\n")
    assert table.types["Ngày"] == DATE and "2024-02-03" in overview(table)
    ask_for = dq.rule_query(table, "tổng tiền theo tháng")
    assert dq.execute(table, ask_for)[1] == [["2024-01", 3], ["2024-02", 4]]
    late = dq.Query(filters=[dq.Filter(column="Ngày", op="<=", value="2024-01-02")], metrics=[dq.Metric(column="Tiền", agg="sum")])
    assert dq.execute(table, late)[1] == [[3]]
    first = dq.Query(metrics=[dq.Metric(column="Ngày", agg="min"), dq.Metric(column="Ngày", agg="max")])
    assert dq.execute(table, first)[1][0][0] < dq.execute(table, first)[1][0][1]


@pytest.mark.parametrize("cells,months", [
    (["13/01/2024 10:20:30", "02/03/2024 00:00:00"], [1, 3]), (["01/13/2024", "02/03/2024"], [1, 2]), (["13/01/2024", "02/03/2024"], [1, 3]), (["01/02/2024", "02/03/2024"], [2, 3]),
    (["1/13/2024 9:05", "2/3/2024 10:00"], [1, 2])])
def test_the_order_of_day_and_month_is_read_from_the_whole_column(tmp_path, cells, months):
    table = table_of(tmp_path, "Ngày;Tiền\n" + "".join(f"{c};1\n" for c in cells))
    assert table.types["Ngày"] == DATE and [d.month for d in table.col("Ngày")] == months
    assert ("tháng trước ngày sau" in dq.render(table, dq.Query(group_by=["Ngày:month"]), *dq.execute(table, dq.Query(group_by=["Ngày:month"])))) == (cells[0].startswith(("01/13", "1/13")))


def two_sheets(path):
    write_xlsx(path, [["Khu vực", "Tiền"], ["Bắc", 1]], sheet="Quý 1")
    with zipfile.ZipFile(path) as old:
        files = {n: old.read(n).decode() for n in old.namelist()}
    files["xl/workbook.xml"] = files["xl/workbook.xml"].replace("</sheets>", '<sheet name="Quý 2" sheetId="2" r:id="rId2"/></sheets>')
    files["xl/_rels/workbook.xml.rels"] = files["xl/_rels/workbook.xml.rels"].replace("</Relationships>", '<Relationship Id="rId2" Target="worksheets/sheet2.xml" Type="x"/></Relationships>')
    files["xl/worksheets/sheet2.xml"] = files["xl/worksheets/sheet1.xml"].replace("<v>1</v></c></row></sheetData>", "<v>50</v></c></row></sheetData>")
    with zipfile.ZipFile(path, "w") as book:
        for name, text in files.items():
            book.writestr(name, text)


@pytest.mark.parametrize("asked", ['sheet "Quý 2" | tổng tiền', "sheet Quý 2 | tổng tiền", "sheet quy 2 tổng tiền", "tổng tiền sheet: Quý 2", "sheet 'QUÝ 2' tổng tiền"])
def test_the_sheet_that_was_named_is_read(tmp_path, asked):
    path = tmp_path / "s.xlsx"
    two_sheets(path)
    said, _ = ask(build_data_node(no_llm), f"/data {path} {asked}")
    assert "**tổng Tiền: 50**" in said


def test_a_sheet_that_is_not_there_is_said(tmp_path):
    path = tmp_path / "s.xlsx"
    two_sheets(path)
    said, _ = ask(build_data_node(no_llm), f'/data {path} sheet "Q2" | tổng tiền')
    assert "Q2" in said and "Quý 1, Quý 2" in said and "tổng Tiền" not in said


def test_how_many_customers_counts_customers_not_rows(sales):
    table = load(sales)
    column = next(c for c in table.columns if table.types[c] == TEXT)
    spec = dq.rule_query(table, f"có bao nhiêu {column}")
    assert dq.execute(table, spec)[1] == [[len(set(table.col(column)))]] and "khác nhau" in dq.describe(spec)
    assert dq.rule_query(table, "có bao nhiêu dòng").metrics[0].agg == "count"
