"""The data agent finds a table by its name, and gives the last result back as an Excel file (0 requests)."""
import pytest
from langchain_core.messages import HumanMessage

from hub import find_files
from hub.agents.data.agent import build_data_node
from hub.agents.data.table import load
from hub.supervisor import keyword_route

CSV = "Ngày;Khu vực;Doanh thu\n02/01/2024;Bắc;1.200.000\n15/01/2024;Nam;800.000\n03/02/2024;Nam;450.000\n"


@pytest.fixture
def home(tmp_path, monkeypatch):
    docs = tmp_path / "Documents"
    docs.mkdir()
    (docs / "ban hang.csv").write_text(CSV, encoding="utf-8")
    (docs / "ghi chu.txt").write_text("x", encoding="utf-8")
    monkeypatch.setattr(find_files, "roots", lambda: {"Documents": [docs]})
    return docs


def ask(text, state=None):
    def no_llm(*_a):
        raise AssertionError("no request")
    state = state or {}
    out = build_data_node(no_llm)({**state, "messages": [HumanMessage(text)]})
    return out["messages"][-1], out


@pytest.mark.parametrize("text", ["trong documents có file ban hang, tính tổng doanh thu theo khu vực giúp tôi", "file bán hàng: tổng doanh thu theo khu vực", "tổng doanh thu theo khu vực trong file ban-hang.csv"])
def test_a_table_is_found_by_its_name(home, text):
    message, out = ask(text)
    assert "1,250,000" in message.content and out["active_dataset"]["path"].endswith("ban hang.csv")


def test_two_with_that_name_are_both_told(home):
    (home / "cu").mkdir()
    (home / "cu" / "ban hang.csv").write_text(CSV, encoding="utf-8")
    message, out = ask("tính tổng doanh thu theo khu vực của file ban hang")
    assert message.content.count("ban hang.csv") >= 2 and "active_dataset" not in out


def test_no_table_says_so_briefly(home):
    message, _out = ask("tổng doanh thu theo khu vực")
    assert len(message.content) < 400 and "tên file" in message.content


def test_the_result_as_an_excel_file(home):
    _message, out = ask("file ban hang: tổng doanh thu theo khu vực")
    message, _out = ask("xuất ra excel cho tôi", out)
    (path,) = message.additional_kwargs["hub_reply"]["files"]
    table = load(path)
    assert table.columns[0] == "Khu vực" and sorted(r[1] for r in table.rows) == [1200000, 1250000] and str(home) in path
    second, _out = ask("xuất ra excel", out)
    assert second.additional_kwargs["hub_reply"]["files"][0] != path


def test_the_whole_table_when_nothing_was_asked_yet(home):
    message, _out = ask("xuất ra file excel", {"active_dataset": {"path": str(home / "ban hang.csv"), "sheet": ""}})
    assert len(load(message.additional_kwargs["hub_reply"]["files"][0]).rows) == 3


def test_the_route():
    names = ["qa", "code", "data", "chat", "research"]
    assert keyword_route("xuất ra excel cho tôi", names, last_agent="data") == "data"
    assert keyword_route("xuất ra excel cho tôi", names, last_agent="chat") != "data"




@pytest.mark.parametrize("text, agent", [("trong documents có file ban hang, tính tổng doanh thu theo khu vực giúp tôi", "data"), ("tóm tắt file ghi chu, tổng quan thôi", None), ("file ban hang ở đâu", None),
                                         ("sửa code đọc file ban hang để tính tổng", None)])
def test_a_named_table_goes_to_the_data_agent(home, text, agent):
    route = keyword_route(text, ["qa", "code", "data", "chat", "research", "task"])
    assert route == agent if agent else route != "data"
