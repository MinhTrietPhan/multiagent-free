"""Spending, notes and the small .xlsx writer."""
from datetime import date, datetime

import pytest
from hub import ledger, quick
from hub.xlsx import write_xlsx

NOW = datetime(2026, 12, 15, 10, 0)
CTX = quick.Context("telegram", 5, 5)


@pytest.mark.parametrize("text, amount", [
    ("35k", 35_000), ("100 nghin", 100_000), ("1tr2", 1_200_000), ("1tr25", 1_250_000), ("2 trieu ruoi", 2_500_000),
    ("1.200.000", 1_200_000), ("1,5tr", 1_500_000), ("50.000d", 50_000), ("2 cu", 2_000_000),
])
def test_amounts(text, amount):
    assert ledger.parse_amount(text)[0] == amount


@pytest.mark.parametrize("text, amount, category", [
    ("cà phê 35k", 35_000, "Ăn uống"), ("đổ xăng 100 nghìn", 100_000, "Đi lại"), ("mua tã cho bé 1tr2", 1_200_000, "Con cái"),
    ("tiền điện 850k", 850_000, "Nhà cửa"), ("ăn trưa 50k hôm qua", 50_000, "Ăn uống"), ("Đi siêu thị 320.000đ", 320_000, "Đi chợ"),
])
def test_spending_sentences(text, amount, category):
    reply = ledger.natural_expense(text, CTX, NOW)
    assert "Đã ghi" in reply and reply.buttons
    row = ledger.load()[-1]
    assert row["amount"] == amount and row["category"] == category


@pytest.mark.parametrize("text", [
    "giá iphone 20tr", "tìm laptop dưới 20tr", "so sánh máy lọc không khí 5tr", "model này tốn 35k", "35k", "cà phê 35",
    "nên mua xe 800tr không?", "tăng giới hạn lên 20k", "sửa hàm tính tiền 100k", "dịch câu này 2 lần", "hôm nay trời đẹp",
])
def test_other_talk_is_not_spending(text):
    assert ledger.natural_expense(text, CTX, NOW) is None and ledger.load() == []


def test_yesterday_command_report_and_delete():
    ledger.expense_command("ăn trưa 50 hôm qua", CTX, NOW)                  # the command takes "50" as 50k
    ledger.expense_command("cà phê 35k", CTX, NOW)
    assert [r["date"] for r in ledger.load()] == ["2026-12-14", "2026-12-15"]
    month = ledger.expense_command("", CTX, NOW)
    assert "85.000đ" in month and "2 khoản" in month
    assert "35.000đ" in ledger.expense_command("hôm nay", CTX, NOW) and "50.000đ" in ledger.expense_command("hôm qua", CTX, NOW)
    assert "85.000đ" in ledger.natural_expense("tháng này chi bao nhiêu", CTX, NOW)
    assert "Chưa ghi" in ledger.natural_expense("tháng trước tôi tiêu hết bao nhiêu tiền?", CTX, NOW)
    assert ledger.summary_line(date(2026, 12, 14)) == "50.000đ"
    assert "Đã xoá: cà phê" in ledger.expense_command("xoá", CTX, NOW) and len(ledger.load()) == 1
    assert "Chưa thấy số tiền" in ledger.expense_command("cà phê", CTX, NOW)


def test_export_is_a_table_the_data_agent_reads():
    from hub.agents.data.table import load
    ledger.expense_command("cà phê 35k", CTX, NOW)
    ledger.expense_command("ăn tối 120k", CTX, NOW)
    path = ledger.expense_command("xuất", CTX, NOW).files[0]
    table = load(path)
    assert "Số tiền" in table.columns and len(table.rows) == 2 and table.rows[0][2] == 35000


def test_xlsx_escapes_and_never_writes_formulas(tmp_path):
    import zipfile
    path = write_xlsx(tmp_path / "a.xlsx", ["Tên & <b>", "Giá"], [["=cmd|' /C calc'!A0", 1500], [None, 2.5], ["\x07ok", True]])
    xml = zipfile.ZipFile(path).read("xl/worksheets/sheet1.xml").decode("utf-8")
    assert "<f>" not in xml and "Tên &amp; &lt;b&gt;" in xml and "<v>1500</v>" in xml and "\x07" not in xml
    from xml.dom.minidom import parseString
    for name in zipfile.ZipFile(path).namelist():
        parseString(zipfile.ZipFile(path).read(name))


def test_notes():
    assert "Đã ghi" in ledger.natural_note("ghi chú: mật khẩu wifi dán sau tủ", CTX)
    ledger.note_command("mua pin AAA", CTX)
    assert "wifi" in ledger.note_command("tìm WIFI", CTX) and "pin" not in ledger.note_command("tìm wifi", CTX)
    listed = ledger.natural_note("xem ghi chú", CTX)
    assert listed.index("pin AAA") < listed.index("wifi")
    note_id = ledger.load_notes()[0]["id"]
    assert "Đã xoá" in ledger.note_command(f"xoá {note_id}", CTX) and len(ledger.load_notes()) == 1
    assert ledger.natural_note("ghi chú trong code bị sai", CTX) is None
