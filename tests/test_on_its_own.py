"""Scripts that run on time, a GitHub repository and a background program that are watched. No request, no network."""
import subprocess
import sys
import time
from datetime import datetime, timedelta

import pytest

from hub import act, background, find_files, guard, proc_watch, procs, quick, repo_watch, routine, script_jobs, until, when_done, why
from hub.agents.research.collectors.fetch import FetchError
from hub.process import Done
from hub.quick import Context

CTX = Context("telegram", 5, 5)
NOON = datetime(2026, 3, 2, 12, 0)


@pytest.fixture(autouse=True)
def own_data(tmp_path, monkeypatch):
    monkeypatch.setenv("HUB_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("HUB_PC", "1")
    (tmp_path / "data").mkdir()
    (tmp_path / "desk").mkdir()
    monkeypatch.setattr(find_files, "roots", lambda: {"Desktop": [tmp_path / "desk"]})
    monkeypatch.setattr(background, "nobody_listening", lambda _ctx: "")
    monkeypatch.setattr(script_jobs, "_running", {})
    monkeypatch.setattr(script_jobs, "_told", [])
    monkeypatch.setattr(script_jobs, "_looked", True)
    monkeypatch.setattr(procs, "listing", lambda programs=None: [])


# ------------------------------------------------------------------ scripts on time
@pytest.fixture
def script(tmp_path):
    path = tmp_path / "desk" / "sao_luu.py"
    path.write_text("print('xong 3 file')", encoding="utf-8")
    return path


def wait_for_news(now, seconds=20):
    end, out = time.monotonic() + seconds, []
    while not out and time.monotonic() < end:
        out = script_jobs.due(now)
        time.sleep(0.05)
    return out


@pytest.mark.parametrize(("text", "when"), [
    ("mỗi ngày 8h sáng chạy script sao_luu.py ngoài desktop cho tôi", "08:00"), ("chạy file sao_luu.py mỗi ngày lúc 8h", "08:00"),
    ("mỗi 30 phút chạy sao_luu.py", "30 phút"), ("thứ 2 hàng tuần 9h chạy sao_luu.py", "09:00")])
def test_a_sentence_sets_a_script(script, text, when):
    reply = quick.natural(text, CTX)
    assert str(script) in str(reply) and when in str(reply)
    assert [i.command for i in script_jobs.store().list()] == [f'"{script}"']


@pytest.mark.parametrize("text", [
    "chạy file sao_luu.py", "nhắc tôi 8h chạy file sao_luu.py", "cách chạy sao_luu.py mỗi ngày lúc 8h", "viết script sao_luu.py chạy lúc 8h mỗi ngày", "mỗi ngày 8h gửi tôi tin công nghệ",
    "sao_luu.py chạy lỗi lúc 8h, sửa giúp", "mỗi ngày chạy bộ lúc 6h", "có nên chạy sao_luu.py mỗi ngày 8h không?", "đừng chạy sao_luu.py lúc 8h"])
def test_other_sentences_set_nothing(script, text):
    assert script_jobs.natural(text, CTX) is None and not script_jobs.store().list()


def test_a_path_with_spaces_and_a_file_that_is_not_there(tmp_path):
    folder = tmp_path / "viec nha"
    folder.mkdir()
    (folder / "bao cao.py").write_text("", encoding="utf-8")
    assert "bao cao.py" in script_jobs.natural(f'mỗi tối 10h chạy "{folder / "bao cao.py"}"', CTX) and len(script_jobs.store().list()) == 1
    assert "không thấy file `khac.py`" in script_jobs.natural("mỗi ngày 8h chạy khac.py", CTX) and len(script_jobs.store().list()) == 1


def test_two_files_of_one_name_are_asked_about(script, tmp_path):
    (tmp_path / "desk" / "cu").mkdir()
    (tmp_path / "desk" / "cu" / "sao_luu.py").write_text("", encoding="utf-8")
    assert "trùng tên" in script_jobs.natural("mỗi ngày 8h chạy sao_luu.py", CTX) and not script_jobs.store().list()


def test_it_really_runs_at_its_time_and_tells(script):
    script_jobs.natural("mỗi ngày 8h chạy sao_luu.py", CTX)
    at = script_jobs.store().list()[0].next_at
    assert script_jobs.due(at - timedelta(minutes=1)) == []
    (event,) = wait_for_news(at + timedelta(seconds=5))
    assert "✅" in event.text and "xong 3 file" in event.text and event.chat_id == 5
    assert "lần trước tốt" in script_jobs.lines()[0][1]


def test_a_script_does_not_see_the_keys_of_the_hub(script, monkeypatch, tmp_path):
    (tmp_path / "du-an").mkdir()
    (tmp_path / "du-an" / ".env").write_text("GEMINI_API_KEY=bi-mat-1\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path / "du-an")
    monkeypatch.setenv("GEMINI_API_KEY", "bi-mat-1")
    monkeypatch.setenv("CUA_NGUOI_DUNG", "van-con")
    script.write_text("import os\nprint(os.getenv('GEMINI_API_KEY'), os.getenv('CUA_NGUOI_DUNG'))", encoding="utf-8")
    assert "None van-con" in script_jobs.run(f'"{script}"')


def test_an_error_comes_with_cause_and_fix(script):
    script.write_text("import thu_vien_khong_co", encoding="utf-8")
    reply = script_jobs.run(f'"{script}"', "ab12")
    assert "❌" in reply and "pip install thu_vien_khong_co" in reply and "/script lai ab12" in str(reply.buttons)


def test_an_often_script_only_tells_changes(script, monkeypatch):
    ends = iter([Done(0, "a", "", 1), Done(0, "a", "", 1), Done(1, "PermissionError: x", "", 1), Done(1, "PermissionError: x", "", 1), Done(0, "a", "", 1)])
    monkeypatch.setattr(script_jobs, "_launch", lambda _p, _e: next(ends))
    said = [script_jobs.run(f'"{script}"', "ab12", often=True) for _ in range(5)]
    assert [bool(s) for s in said] == [True, False, True, False, True]


def test_the_same_strange_error_is_explained_once(script, monkeypatch):
    asked = []
    monkeypatch.setattr(script_jobs, "_launch", lambda _p, _e: Done(1, "OddError: la lam", "", 1))
    monkeypatch.setattr(why, "explain", lambda text: asked.append(text) or "làm thế này")
    assert all("làm thế này" in script_jobs.run(f'"{script}"', "ab12") for _ in range(3)) and len(asked) == 1


def test_a_run_that_is_not_over_is_not_started_twice(script, monkeypatch):
    monkeypatch.setattr(script_jobs, "_launch", lambda _p, _e: time.sleep(0.5) or Done(0, "", "", 1))
    assert script_jobs._start("ab12", 5, f'"{script}"') and not script_jobs._start("ab12", 5, f'"{script}"')
    script_jobs._running["ab12"].join()


def test_a_run_cut_off_by_a_restart_is_told(script, monkeypatch):
    script_jobs.natural("mỗi ngày 8h chạy sao_luu.py", CTX)
    job = script_jobs.store().list()[0].id
    script_jobs._keep(job, name="sao_luu.py", by=[999999, 1.0])
    monkeypatch.setattr(script_jobs, "_looked", False)
    (event,) = script_jobs.due(datetime.now())
    assert "bị ngắt giữa chừng" in event.text and script_jobs.due(datetime.now()) == []


def test_drop_and_list(script):
    quick.natural("mỗi ngày 8h chạy sao_luu.py", CTX)
    assert "sao_luu.py" in routine.lich_command("", CTX)
    assert "Đã bỏ" in quick.natural("bỏ lịch sao_luu.py", CTX) and not script_jobs.store().list() and script.is_file()


def test_pin_group_switch_and_model(script, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(guard, "blocks", lambda _ctx: True)
        assert isinstance(script_jobs.natural("mỗi ngày 8h chạy sao_luu.py", CTX), guard.Ask) and isinstance(script_jobs.script_command("sao_luu.py", CTX), guard.Ask)
    with monkeypatch.context() as m:
        m.setenv("HUB_PC", "0")
        assert script_jobs.natural("mỗi ngày 8h chạy sao_luu.py", CTX) is None and "đang tắt" in script_jobs.script_command("sao_luu.py", CTX)
    assert "script" not in act.ACTIONS
    why_not, _asks = act.problem("/lich mỗi ngày 8h chạy la.py", "gửi tôi tin mỗi ngày")
    assert "la.py" in why_not
    assert not script_jobs.store().list()


# ------------------------------------------------------------------ GitHub
class Reply:
    def __init__(self, data):
        self.data = data

    def json(self):
        return self.data


def release(number, day):
    return {"id": number, "name": f"v{number}", "tag_name": f"v{number}", "published_at": f"2026-01-{day:02d}T00:00:00Z", "html_url": f"https://github.com/a/b/releases/tag/v{number}", "body": "## Mới\n* Nhanh hơn [xem](https://x.y)"}


@pytest.fixture
def github(monkeypatch):
    pages = {"/repos/a/b/releases": [release(1, 1)], "/repos/a/b/tags": [], "/repos/a/b/commits": []}

    def api(path, get=None):
        page = pages.get(path.split("?")[0])
        if page is None:
            raise FetchError("không có", category="not_found")
        if isinstance(page, Exception):
            raise page
        return page
    monkeypatch.setattr(repo_watch, "_api", api)
    return pages


def test_a_new_release_is_told_and_the_watch_stays(github):
    reply = quick.natural("theo dõi repo https://github.com/a/b, có bản mới thì báo tôi", CTX)
    assert "a/b" in reply and "v1" in reply
    assert list(until.due(NOON + timedelta(days=400))) == [] and len(until.load()) == 1
    github["/repos/a/b/releases"].insert(0, release(2, 5))
    (news,) = until.due(NOON + timedelta(days=401))
    assert "v2" in news and "Nhanh hơn xem" in news and "releases/tag/v2" in news and "v1]" not in news
    assert len(until.load()) == 1 and list(until.due(NOON + timedelta(days=402))) == []


def test_night_is_quiet_and_the_morning_tells(github):
    repo_watch.natural("theo dõi repo a/b", "theo doi repo a/b, co ban moi thi bao toi", CTX)
    github["/repos/a/b/releases"].insert(0, release(2, 5))
    night = (NOON + timedelta(days=400)).replace(hour=2)
    assert list(until.due(night)) == [] and len(list(until.due(night.replace(hour=9)))) == 1


def test_a_repository_that_is_not_there_is_not_watched(github):
    assert "Không thấy repo" in quick.natural("theo dõi repo khong/co, có bản mới thì báo tôi", CTX) and not until.load()


def test_no_network_is_not_news(github):
    quick.natural("theo dõi repo a/b, có bản mới thì báo tôi", CTX)
    github["/repos/a/b/releases"] = FetchError("mạng", category="network_error")
    assert not any(list(until.due(NOON + timedelta(days=400, hours=n))) for n in range(9)) and len(until.load()) == 1


def test_commits_and_a_repository_without_releases(github):
    commit = lambda n: {"sha": f"s{n}", "commit": {"message": f"việc {n}\nthêm", "committer": {"date": "2026-01-01T00:00:00Z"}}, "html_url": f"https://github.com/a/b/commit/s{n}"}  # noqa: E731
    github["/repos/a/b/releases"], github["/repos/a/b/commits"] = [], [commit(1)]
    assert "chưa phát hành" in quick.natural("theo dõi repo a/b, có bản mới thì báo tôi", CTX)
    github["/repos/a/b/commits"] = [commit(3), commit(2), commit(1)]
    (news,) = until.due(NOON + timedelta(days=400))
    assert "việc 3" in news and "việc 2" in news and "việc 1" not in news


def test_a_watch_is_dropped_by_its_name(github):
    quick.natural("theo dõi repo a/b, có bản mới thì báo tôi", CTX)
    assert "thôi canh" in quick.natural("thôi theo dõi repo a/b", CTX) and not until.load()


@pytest.mark.parametrize("text", [
    "github là gì", "tìm repo python hay trên github", "viết script theo dõi repo github", "theo dõi giá vàng", "tóm tắt repo https://github.com/a/b", "cách theo dõi repo trên github",
    "theo dõi server python, lỗi thì báo tôi", "bản mới của python là gì"])
def test_other_sentences_watch_no_repository(github, text):
    assert repo_watch.natural(text, when_done.fold(text), CTX) is None


# ------------------------------------------------------------------ background programs
SERVER = procs.Proc(41, 1, "python", "C:/py/python.exe", "python.exe server.py", "C:/lam/shop", 1000.0, (8000,))
WORKER = procs.Proc(42, 1, "node", "C:/node.exe", "node worker.js", "C:/lam/gui-thu", 1000.0)


@pytest.fixture
def table(monkeypatch):
    shown = [SERVER, WORKER]
    monkeypatch.setattr(procs, "listing", lambda programs=None: list(shown))
    monkeypatch.setattr(procs, "is_running", lambda pid, born: any((p.pid, p.born) == (pid, born) for p in shown))
    monkeypatch.setattr(procs, "answers", lambda port, timeout=3: True)
    monkeypatch.setattr(procs, "hold", lambda *_a: None)
    monkeypatch.setattr(procs, "exit_code", lambda *_a: 1)
    monkeypatch.setattr(procs, "booted", lambda: 0)
    return shown


@pytest.mark.parametrize(("text", "name"), [
    ("theo dõi server python đang chạy nền, nếu nó lỗi thì báo tôi và nói cách sửa", "server.py"), ("canh worker.js, chết thì báo tôi", "worker.js"),
    ("canh server ở cổng 8000, sập thì nhắn tôi", "server.py"), ("node bị tắt thì báo tôi, canh giúp tiến trình đó", "worker.js")])
def test_a_program_is_watched(table, text, name):
    assert name in quick.natural(text, CTX) and [r["about"] for r in until.load()] == [name]


@pytest.mark.parametrize("text", ["server là gì", "viết server python, lỗi thì báo tôi", "vì sao server bị sập", "chạy server.py, lỗi thì sửa", "render xong thì báo tôi", "bitcoin sập dưới 60k thì báo tôi"])
def test_other_sentences_watch_no_program(table, text):
    assert proc_watch.natural(text, when_done.fold(text), CTX) is None


def test_several_or_none_are_not_guessed(table):
    reply = proc_watch.start("theo doi chuong trinh dang chay", CTX)
    assert [b[0][1] for b in reply.buttons] == ["/canh pid:41", "/canh pid:42"] and not until.load()
    assert "Tôi canh" in quick.find("/canh")[0].run("pid:42", CTX)
    table.clear()
    assert "không thấy chương trình đó đang chạy" in proc_watch.start("theo doi server python", CTX)


def test_the_end_of_a_program_is_told_with_its_error(table, tmp_path, monkeypatch):
    folder = tmp_path / "shop"
    folder.mkdir()
    (folder / "app.log").write_text('INFO bắt đầu\nTraceback (most recent call last):\n  File "C:/lam/server.py", line 7, in <module>\n    open("c.json")\nFileNotFoundError: [Errno 2] No such file or directory: \'c.json\'\n', encoding="utf-8")
    table[0] = procs.Proc(41, 1, "python", "C:/py/python.exe", "python.exe server.py", str(folder), 1000.0, (8000,))
    quick.natural("theo dõi server.py, lỗi thì báo tôi", CTX)
    soon = datetime.now() + timedelta(seconds=30)
    assert list(until.due(soon)) == []
    table.pop(0)
    (news,) = until.due(soon + timedelta(minutes=1))
    assert "đã tắt" in news and "FileNotFoundError" in news and "Không thấy file `c.json`" in news and "server.py dòng 7" in news and "/canh chay" in str(news.buttons)
    assert not until.load()


def test_without_a_log_it_says_so_and_offers_to_run_again(table):
    quick.natural("theo dõi worker.js, lỗi thì báo tôi", CTX)
    table.pop()
    (news,) = until.due(datetime.now() + timedelta(seconds=30))
    assert "không đọc được lỗi" in news and "Chạy lại" in str(news.buttons)


def test_a_port_that_does_not_answer_is_told_once(table, monkeypatch):
    quick.natural("theo dõi server.py, lỗi thì báo tôi", CTX)
    monkeypatch.setattr(procs, "answers", lambda port, timeout=3: False)
    news = [n for step in range(1, 9) for n in until.due(datetime.now() + timedelta(seconds=30 * step))]
    assert len(news) == 1 and "không trả lời" in news[0]
    monkeypatch.setattr(procs, "answers", lambda port, timeout=3: True)
    assert "đã trả lời lại" in next(iter(until.due(datetime.now() + timedelta(seconds=300))))


def test_a_real_program_is_seen_held_and_its_exit_code_read(tmp_path, monkeypatch):
    monkeypatch.undo()
    child = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read(); sys.exit(3)", "server.py"], cwd=tmp_path, stdin=subprocess.PIPE)
    try:
        found = procs.details(child.pid)
        assert abs(found["born"] - time.time()) < 60 and "server.py" in found["args"]
        assert any(p.pid == child.pid or p.parent == child.pid for p in procs.listing())
        procs.hold(child.pid, found["born"])
        assert procs.is_running(child.pid, found["born"]) and not procs.is_running(child.pid, found["born"] - 100)
    finally:
        child.communicate(b"")
    assert not procs.is_running(child.pid, found["born"])
    if sys.platform == "win32":
        assert procs.exit_code(child.pid, found["born"]) == 3


def test_run_again_keeps_what_it_prints(tmp_path, table):
    (tmp_path / "hong.py").write_text("raise PermissionError('khong duoc')", encoding="utf-8")
    row = {"id": "ab12", "about": "hong.py", "path": sys.executable, "args": f'"{sys.executable}" hong.py' if sys.platform == "win32" else f"{sys.executable} hong.py", "folder": str(tmp_path), "since": "2026-01-01T00:00:00", "born": 1.0, "ports": []}
    proc_watch._remember(row)
    assert "PermissionError" in proc_watch.run_again("ab12", CTX)
    assert "không còn giữ" in proc_watch.run_again("khong", CTX)


# ------------------------------------------------------------------ why
@pytest.mark.parametrize(("log", "said"), [
    ("ModuleNotFoundError: No module named 'cv2'", "pip install opencv-python"), ("Error: Cannot find module 'express'", "npm install"),
    ("Error: listen EADDRINUSE: address already in use :::3000", "Cổng 3000 đang có"), ("OSError: [WinError 10048] Only one usage of each socket address", "đang có chương trình khác"),
    ("psycopg2.OperationalError: Connection refused", "dịch vụ đó chưa bật"), ("SyntaxError: invalid syntax", "sai cú pháp"), ("MemoryError", "bộ nhớ")])
def test_usual_errors_cost_no_request(log, said):
    assert said in why.explain(log, llm_factory=lambda _a: pytest.fail("asked a model"))


def test_a_strange_error_asks_once_without_secrets():
    asked = []

    class Model:
        def invoke(self, prompt):
            asked.append(prompt)
            return type("R", (), {"content": "Do cấu hình."})()
    assert why.explain("OddError: api_key=sk-abcdefghijklmnopqrstuvwxyz123456 sai", llm_factory=lambda _a: Model()) == "Do cấu hình."
    assert len(asked) == 1 and "abcdefghijklmnopqrstuvwxyz" not in asked[0]
    assert why.explain("OddError: x", llm_factory=lambda _a: 1 / 0) == ""


def test_the_last_traceback_is_taken():
    log = "Traceback (most recent call last):\n  File \"a.py\", line 1\nValueError: cu\n" + "INFO chạy\n" * 50 + "Traceback (most recent call last):\n  File \"b.py\", line 2\nKeyError: 'moi'\nINFO tắt\n"
    assert why.last_error(log).startswith("Traceback") and "KeyError: 'moi'" in why.last_error(log) and "ValueError" not in why.last_error(log) and "INFO" not in why.last_error(log)
