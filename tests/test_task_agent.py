"""The Task Agent: nothing runs before the yes, code reads the script first, a failure is repaired and asked for again."""
import sys

import pytest
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from hub import questions
from hub.agents.task import checks, graph, helper
from hub.agents.task.words import on_file, wants_task
from hub.process import Done
from hub.supervisor import keyword_route

CONFIG = {"configurable": {"thread_id": "t"}}
GOOD = "from viec import trash\nprint('xong')"


class Model:
    def __init__(self, *plans):
        self.plans, self.prompts = list(plans), []

    def __call__(self, _agent):
        return self

    def with_structured_output(self, _schema):
        return self

    def invoke(self, prompt):
        self.prompts.append(prompt)
        return self.plans.pop(0)


def plan(code=GOOD, **more):
    return {"title": "Dọn thư mục", "steps": ["xem thư mục", "chuyển file"], "language": "python", "code": code, **more}


def start(model, *runs, text="/task dọn thư mục giúp tôi"):
    ran, results = [], list(runs)

    def runner(language, code):
        ran.append(code)
        return results.pop(0)
    app = graph.build_task_graph(model, runner, InMemorySaver())
    return app, ran, app.invoke({"messages": [HumanMessage(text)]}, CONFIG)


def question(result):
    return result["__interrupt__"][0].value


def test_runs_only_after_the_yes(tmp_path):
    made = tmp_path / "kết quả.txt"
    made.write_text("x", encoding="utf-8")
    app, ran, result = start(Model(plan()), Done(0, f"Đã chuyển 3 file\nFILE: {made}\n", "", 1.0))
    assert ran == [] and GOOD in question(result) and "- xem thư mục" in question(result)
    assert questions.classify(question(result)) == questions.WEB
    done = app.invoke(Command(resume="y"), CONFIG)
    last = done["messages"][-1]
    assert ran == [GOOD] and "Đã chuyển 3 file" in last.content and "1 request" in last.content and "FILE:" not in last.content
    assert last.additional_kwargs["hub_reply"]["files"] == [str(made)]


@pytest.mark.parametrize("answer", ["n", "không", "thôi", ""])
def test_no_runs_nothing(answer):
    app, ran, _r = start(Model(plan()))
    assert "chưa chạy gì" in app.invoke(Command(resume=answer or " "), CONFIG)["messages"][-1].content and ran == []


def test_a_wish_changes_the_script_and_asks_again():
    model = Model(plan(), plan("print('khác')"))
    app, ran, _r = start(model, Done(0, "ok", "", 1))
    again = app.invoke(Command(resume="chỉ làm với file pdf thôi"), CONFIG)
    assert "print('khác')" in question(again) and ran == [] and "chỉ làm với file pdf thôi" in model.prompts[1]
    app.invoke(Command(resume="ok"), CONFIG)
    assert ran == ["print('khác')"]


def test_a_failure_is_repaired_and_asked_for_again():
    model = Model(plan("print(1/0)"), plan("print(1)"))
    app, ran, _r = start(model, Done(1, "ZeroDivisionError", "", 1), Done(0, "1", "", 1))
    again = app.invoke(Command(resume="y"), CONFIG)
    assert "print(1)" in question(again) and "ZeroDivisionError" in model.prompts[1] and ran == ["print(1/0)"]
    assert "✅" in app.invoke(Command(resume="y"), CONFIG)["messages"][-1].content


def test_gives_up_honestly():
    app, _ran, _r = start(Model(plan(), plan(), plan()), *[Done(1, "hỏng", "", 1)] * 3)
    for _ in range(3):
        result = app.invoke(Command(resume="y"), CONFIG)
    assert "chưa xong" in result["messages"][-1].content and "hỏng" in result["messages"][-1].content


def test_a_bad_script_is_never_shown():
    model = Model(plan("import shutil\nshutil.rmtree('D:/x')"), plan())
    app, _ran, result = start(model)
    assert "rmtree" not in question(result) and "xoá hẳn" in model.prompts[1]
    model = Model(*[plan("import requests")] * graph.MAX_WRITES)
    assert "chưa viết được" in start(model)[2]["messages"][-1].content


def test_asks_and_says_what_it_cannot():
    model = Model({"ask": "Thư mục nào?"}, plan())
    app, _ran, result = start(model)
    assert questions.classify(question(result)) == questions.WEB_ASK
    assert GOOD in question(app.invoke(Command(resume="Pictures"), CONFIG)) and "Pictures" in model.prompts[1]
    assert "cần mạng" in start(Model({"cannot": "Việc này cần mạng."}))[2]["messages"][-1].content


def test_a_long_script_can_be_read_to_the_end():
    code = "\n".join(f"print({n})" for n in range(500))
    app, ran, result = start(Model(plan(code)))
    seen = question(result)
    while "còn" in question(result).splitlines()[-2]:
        result = app.invoke(Command(resume="xem"), CONFIG)
        seen += question(result)
    assert "print(0)" in seen and "print(499)" in seen and ran == []


def test_again_costs_nothing():
    app, ran, _r = start(Model(plan()), Done(0, "ok", "", 1), Done(0, "ok", "", 1))
    app.invoke(Command(resume="y"), CONFIG)
    assert GOOD in question(app.invoke({"messages": [HumanMessage("/task lại")]}, CONFIG))
    assert "request" not in app.invoke(Command(resume="y"), CONFIG)["messages"][-1].content and len(ran) == 2


def test_what_the_chat_agent_understood():
    model = Model(plan())
    app = graph.build_task_graph(model, None, InMemorySaver())
    app.invoke({"messages": [HumanMessage("làm đi")], "handoff_task": "đổi tên ảnh trong Pictures theo ngày"}, CONFIG)
    assert "đổi tên ảnh trong Pictures theo ngày" in model.prompts[0]


@pytest.mark.parametrize("code,why", [
    ("import os\nos.remove('a')", "xoá hẳn"), ("from os import unlink as u\nu('a')", "xoá hẳn"), ("from pathlib import Path\nPath('a').unlink()", "xoá hẳn"),
    ("import urllib.request", "mạng"), ("import socket", "mạng"), ("exec('1')", "giấu"), ("import base64", "giấu"), ("__import__('os')", "giấu"),
    ("import os\nos.system('dir')", "os.system"), ("import subprocess\nsubprocess.run('dir', shell=True)", "shell"), ("open('C:/x/.env').read()", "mật khẩu"),
    ("import subprocess\nsubprocess.run(['pip', 'install', 'x'])\n# pip install x", "phần mềm"), ("import subprocess\nsubprocess.run(['schtasks'])", "tự chạy"), ("from hub import config", "Agent Hub"),
    ("import subprocess\nsubprocess.run(['shutdown','/s'])", "tắt"), ("print(", "cú pháp"), ("mail.Send()", "thư")])
def test_refused_in_python(code, why):
    assert any(why in r for r in checks.refusals("python", code))


@pytest.mark.parametrize("code,why", [
    ("Remove-Item C:\\x -Recurse", "xoá hẳn"), ("del a.txt", "xoá hẳn"), ("Invoke-WebRequest https://a.vn", "mạng"), ("iex $x", "giấu"), ("Set-MpPreference -DisableRealtimeMonitoring $true", "bảo mật"),
    ("Set-ItemProperty HKLM:\\Software\\x", "hệ thống"), ("Start-Process x -Verb RunAs", "quản trị"), ("netsh wlan show profile a key=clear", "mật khẩu"), ("Restart-Computer", "tắt")])
def test_refused_in_powershell(code, why):
    assert any(why in r for r in checks.refusals("powershell", code))


@pytest.mark.parametrize("code", ["names = [1]\nnames.remove(1)", "import re\nre.compile('a').sub('', 'b')", GOOD, "import subprocess\nsubprocess.run(['ffmpeg', '-i', 'a'])",
                                  "import pandas as pd\npd.DataFrame().eval('a')", "print('danh sách curling, wallet của tôi')", "rows = {}\ndel rows['a']"])
def test_ordinary_code_passes(code):
    assert checks.refusals("python", code) == []


def test_the_user_is_told_what_the_code_does():
    assert checks.effects("from viec import trash, move\nmove(a, b)\ntrash(c)") == ["bỏ file vào thùng rác (lấy lại được)", "đổi tên hoặc chuyển chỗ file"]
    assert checks.effects("print(len(list(Path('.').iterdir())))") == []
    assert checks.effects("doc.save('a.docx')") == ["tạo hoặc ghi file"]


def test_the_helper_overwrites_nothing(tmp_path):
    (tmp_path / "a.txt").write_text("a", encoding="utf-8")
    (tmp_path / "b.txt").write_text("b", encoding="utf-8")
    assert helper.move(tmp_path / "a.txt", tmp_path / "b.txt").name == "b (2).txt"
    assert (tmp_path / "b.txt").read_text(encoding="utf-8") == "b"
    assert helper.move(tmp_path / "b.txt", tmp_path / "moi" / "c.txt").exists()
    helper.trash(tmp_path / "khong co.txt")


def test_the_helper_keeps_whole_folders_of_the_user(monkeypatch, tmp_path):
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    (tmp_path / "Documents").mkdir()
    for place in (tmp_path, tmp_path / "Documents", tmp_path.parent):
        with pytest.raises(PermissionError):
            helper.trash(place)


def test_a_real_script_without_the_keys_of_the_hub(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "bi-mat-123")
    monkeypatch.setattr("hub.agents.task.graph.sys.audit", lambda *_a: None)
    done = graph.run_script("python", "import os, viec\nprint('Xin chào ổn', 'GEMINI_API_KEY' in os.environ, viec.free('a.txt'))")
    assert (done.code, done.out.strip()) == (0, "Xin chào ổn False a.txt")
    assert sys.executable


NAMES = ["qa", "search", "context", "research", "code", "git", "run", "data", "browse", "web", "pc", "task", "chat"]


@pytest.mark.parametrize("text", ["sắp xếp lại thư mục downloads", "đổi tên hàng loạt file trong thư mục ảnh", "chuyển file hoá đơn sang desktop", "xoá file nhap.txt trên desktop",
                                  "tạo thư mục mới tên Bài tập ở desktop", "tìm ảnh bị trùng trong pictures", "đổi các file word sang pdf"])
def test_routed_without_a_request(text):
    assert wants_task(text) and keyword_route(text, NAMES) == "task"


@pytest.mark.parametrize("text", ["sắp xếp lại code trong file main.py", "đổi tên hàm load trong các file", "cách sắp xếp thư mục downloads", "xoá file test cũ trong dự án", "đổi tên các component",
                                  "tạo trang web bán hoa ở desktop", "tìm nhạc trẻ"])
def test_not_routed_here(text):
    assert not wants_task(text)


def test_captions():
    assert on_file("xoay ảnh sang phải 90 độ") and on_file("ghép ảnh này với logo") and not on_file("ảnh này là gì") and not on_file("sửa lỗi này") and not on_file("đổi được không?")


def test_a_library_that_is_not_here_is_noticed_before_the_question():
    model = Model(plan("import thu_vien_khong_co\nprint(1)"), plan())
    _app, _ran, result = start(model)
    assert GOOD in question(result) and "thu_vien_khong_co" in model.prompts[1]
    assert checks.missing("import os, viec\nfrom hub import x") == []


def test_a_spreadsheet_without_a_library(tmp_path):
    rows = [["Ngày", "Khoản", "Số tiền"], ["01/12", "Ăn & uống <trưa>", 50000], ["02/12", "", 1.5], ["Tổng", None, "=SUM(C2:C3)"]]
    made = helper.excel(tmp_path / "chi tiêu.xlsx", rows, sheet="Tháng 12/2026")
    assert helper.excel(tmp_path / "chi tiêu.xlsx", rows).name == "chi tiêu (2).xlsx"
    assert helper.read_excel(made) == [["Ngày", "Khoản", "Số tiền"], ["01/12", "Ăn & uống <trưa>", 50000], ["02/12", "", 1.5], ["Tổng", "", ""]]
    from hub.agents.data.table import load
    assert load(made)


def test_a_wide_sheet(tmp_path):
    assert helper.read_excel(helper.excel(tmp_path / "rộng.xlsx", [list(range(60))])) == [list(range(60))]


def test_an_office_program_that_is_open_is_never_taken_over():
    for code in ("import win32com.client\nwin32com.client.Dispatch('Word.Application').Quit()", "from win32com.client import Dispatch\nDispatch('Excel.Application')"):
        assert any("đang mở" in r for r in checks.refusals("python", code))
    assert checks.refusals("python", "import win32com.client\nwin32com.client.DispatchEx('Word.Application')") == []


def test_only_our_own_office_is_closed(monkeypatch, tmp_path):
    import types
    source, said = tmp_path / "bài.docx", []
    source.write_bytes(b"x")

    class App:
        def __getattr__(self, _name):
            return self

        def __call__(self, *_a):
            return self

        def ExportAsFixedFormat(self, target, _kind):
            open(target, "wb").close()

        def Quit(self):
            said.append("quit")
    client = types.SimpleNamespace(DispatchEx=lambda _name: App())
    monkeypatch.setitem(sys.modules, "win32com", types.SimpleNamespace(client=client))
    monkeypatch.setitem(sys.modules, "win32com.client", client)
    for seen, closed in (([{5}, {5, 9}], ["quit"]), ([{5}, {5}], [])):
        answers = iter(seen)
        monkeypatch.setattr(helper, "_running", lambda _p, a=answers: next(a))
        said.clear()
        assert helper.to_pdf(source).suffix == ".pdf" and said == closed
    with pytest.raises(ValueError):
        helper.to_pdf(tmp_path / "a.exe")


def test_file_work_without_a_command_goes_to_this_agent(monkeypatch, tmp_path):
    from hub import act, quick
    from hub.agents.chat.graph import build_chat_graph

    class Chat:
        def __call__(self, _agent):
            return self

        def invoke(self, _messages):
            from langchain_core.messages import AIMessage
            return AIMessage("```do\n/file chuyển điểm trong file word điểm lớp thành file excel\n```")
    monkeypatch.setattr("hub.pc.enabled", lambda: True)
    with act.acting(quick.Context("telegram", 1, 1)):
        result = build_chat_graph(llm_factory=Chat(), tools_provider=dict).invoke({"handoff_targets": ["task"], "messages": [HumanMessage("chuyển điểm lớp ra bảng tính giúp tôi")]}, CONFIG)
    assert result["handoff"] == "task" and "điểm lớp" in result["handoff_task"]


def test_the_build_of_a_file_is_told_not_its_contents(monkeypatch, tmp_path):
    docx = pytest.importorskip("docx")
    monkeypatch.setattr("hub.find_files.roots", lambda: {"Documents": [tmp_path]})
    (tmp_path / "Lớp 5A").mkdir()
    made = docx.Document()
    for line in ("Danh sách", "Chi: 9.25", "Dũng: 7"):
        made.add_paragraph(line)
    made.save(tmp_path / "Lớp 5A" / "điểm lớp.docx")
    helper.excel(tmp_path / "lương.xlsx", [["Tên", "Số tiền"], ["Bí mật", 123456]])
    (tmp_path / "mật khẩu.txt").write_text("abc", encoding="utf-8")
    model = Model(plan())
    start(model, text="/task lấy điểm trong file word diem lop và lương ra một bảng")
    told = model.prompts[0]
    assert "Aaa: 9.99" in told and "KHÔNG có bảng nào" in told and "Tên | Số tiền" in told
    assert "9.25" not in told and "Bí mật" not in told and "123456" not in told and "Dũng" not in told
    model = Model(plan())
    start(model, text="/task sắp xếp thư mục nhạc")
    assert "Cấu trúc file" not in model.prompts[0]


@pytest.mark.parametrize("code,why", [
    ("from pathlib import Path\nif not Path('a').exists():\n    sys.exit(1)", "sys"),
    ("from pathlib import Path\ndoanh_thu = 0\nfor p in Path('a').iterdir():\n    chu = p.read_text()\nprint(f'Doanh thu: {doanh_thu}')", "doanh_thu"),
    ("tong = {'thu': 0, 'chi': 0}\nchu = open('a').read()\nprint(tong['thu'])", "tong"),
    ("from pathlib import Path\nfor p in Path('a').iterdir():\n    print(p.name)", "không hề đọc")])
def test_a_script_that_would_say_nothing_true_goes_back(code, why):
    assert any(why in w for w in checks.hollow(code, "đọc các file trong thư mục báo cáo rồi làm báo cáo tổng hợp"))


@pytest.mark.parametrize("code", [
    "import re, sys\ntong = 0\nfor dong in open('a'):\n    tong += int(dong)\nprint(tong)\nsys.exit(0)",
    "dem = {'a': 0}\nfor dong in open('a'):\n    dem['a'] += 1\nprint(dem['a'])",
    "loi = 0\ndef lam():\n    global loi\n    loi = loi + 1\nlam()\nchu = open('a').read()\nprint(loi)",
    "try:\n    x = [y for y in open('a')]\nexcept OSError as sai:\n    print(sai)\nwith open('b') as f:\n    print(f.read(), __file__)\nprint((lambda z: z)(1))"])
def test_an_honest_script_passes(code):
    assert checks.hollow(code, "đọc các file trong thư mục báo cáo rồi làm báo cáo tổng hợp") == []


def test_names_and_sizes_need_no_reading():
    assert checks.hollow("import os\nprint(os.listdir('a'))", "tổng hợp danh sách file trong thư mục ảnh ra một bảng") == []


def test_a_report_full_of_zeros_is_not_done(tmp_path):
    docx = pytest.importorskip("docx")
    made = docx.Document()
    for line in ("Báo cáo quý 1", "Doanh thu: 0", "Chi phí: 0 triệu"):
        made.add_paragraph(line)
    made.save(tmp_path / "bao cao.docx")
    model, code = Model(plan(), plan("print(open('a').read())")), "print(open('b').read())"
    model.plans[0]["code"] = code
    app, _ran, _r = start(model, Done(0, f"Đã tạo báo cáo\nFILE: {tmp_path / 'bao cao.docx'}", "", 1), Done(0, "Doanh thu: 600\nLãi: 0", "", 1),
                          text="/task đọc các file trong thư mục báo cáo rồi làm báo cáo tổng hợp")
    again = app.invoke(Command(resume="y"), CONFIG)
    assert "đều là 0" in model.prompts[1] and "bao cao.docx" in model.prompts[1]
    assert "__interrupt__" in again and app.invoke(Command(resume="y"), CONFIG)["messages"][-1].content.startswith("✅")


def test_the_files_of_the_folder_are_described_with_the_words_the_request_has(monkeypatch, tmp_path):
    monkeypatch.setattr("hub.find_files.roots", lambda: {"Desktop": [tmp_path]})
    (tmp_path / "Bao cao").mkdir()
    (tmp_path / "Bao cao" / "t1.txt").write_text("Doanh thu: 1250 triệu\nKhách: Nguyễn Văn Mẫu\nTiền điện: 77\n", encoding="utf-8")
    model = Model(plan("print(open('a').read())"))
    start(model, text="/task đọc các file trong thư mục Bao cao ngoài desktop, cộng tiền điện")
    assert "Doanh thu: 9999" in model.prompts[0] and "Tiền điện: 99" in model.prompts[0]
    assert "Nguyễn" not in model.prompts[0] and "1250" not in model.prompts[0]


@pytest.mark.parametrize("said,mark", [("File diem.docx không có bảng dữ liệu.", "ℹ️"), ("Đã đổi tên 0 file, không tìm thấy ảnh", "ℹ️"), ("Đã chuyển 3 file. Không có lỗi.", "✅"),
                                       ("Đã tạo file Excel tại: D:\\x.xlsx", "✅"), ("Không thấy a.txt\nĐã đổi tên 12 file", "✅")])
def test_no_green_tick_when_nothing_was_done(said, mark):
    app, _ran, _r = start(Model(plan("from viec import move\nmove('a', 'b')")), Done(0, said, "", 1))
    assert app.invoke(Command(resume="y"), CONFIG)["messages"][-1].content.startswith(mark)
