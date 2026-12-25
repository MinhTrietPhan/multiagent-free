"""Said only after a look at the real thing: bugs, hollow tests, limits, unclear wishes, several jobs, tables, files."""
import threading

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from hub import find_files, limits, orchestrator, supervisor
from hub.quick import Context
from hub.agents.code import bughunt, diagnose, hollow, vague
from hub.agents.code.newproject import detect_new_project, wants_new_project
from hub.agents.data import agent as data_agent
from hub.registry import AgentSpec
from test_code_agent import FakeLLM, make_app, modify, project, proposal, run  # noqa: F401
from test_data_agent import ask, no_llm, sales  # noqa: F401

CART = "def total(items, discount=0):\n    \"\"\"discount là phần trăm\"\"\"\n    return sum(items) - discount\n"


# ---------------------------------------------------------------------------- logic bugs
@pytest.fixture
def cart(project):  # noqa: F811
    (project / "src" / "cart.py").write_text(CART, encoding="utf-8")
    return project


def bug(code="return sum(items) - discount", line=99, file="src/cart.py"):
    return {"file": file, "line": line, "code": code, "wrong": "trừ thẳng phần trăm", "fix": "nhân theo phần trăm"}


def test_a_bug_nothing_crashes_on_is_told_with_its_real_line(cart, tmp_path):
    llm = FakeLLM([{"bugs": [bug(), bug(code="return bịa ra"), bug(file="khong/co.py")]}])
    reply, _ = run(make_app(llm, tmp_path), "tìm bug trong project này, chỉ báo thôi")
    assert llm.calls == 1 and "thấy 1 lỗi" in reply and "src/cart.py:3" in reply and "Chưa sửa gì" in reply
    assert "bịa ra" not in reply and (cart / "src" / "cart.py").read_text(encoding="utf-8") == CART


def test_find_and_fix_goes_on_to_a_patch(cart, tmp_path):
    fixed = modify("return sum(items) - discount", "return sum(items) * (100 - discount) / 100", path="src/cart.py")
    llm = FakeLLM([{"bugs": [bug()]}, proposal(fixed)])
    run(make_app(llm, tmp_path), "tìm lỗi trong code rồi sửa luôn", ["y"])
    assert "* (100 - discount) / 100" in (cart / "src" / "cart.py").read_text(encoding="utf-8")
    assert "trừ thẳng phần trăm" in str(llm.proposal_prompts[1])


def test_a_failed_reading_leaves_what_the_checks_said(cart, tmp_path):
    llm = FakeLLM([{"bugs": "không phải danh sách"}])
    reply, _ = run(make_app(llm, tmp_path), "tìm bug trong project này")
    assert "Chưa đọc được code để tìm lỗi logic" in reply


def test_private_files_and_what_does_not_fit_stay_out(cart):
    (cart / ".env").write_text("KEY=1", encoding="utf-8")
    text, names, left = bughunt.sources(cart, 100_000)
    assert "src/cart.py" in names and ".env" not in names and left == 0 and "3:     return sum(items) - discount" in text
    assert bughunt.sources(cart, 5)[2] == len(names)


def test_fix_or_only_look():
    assert diagnose.wants_fix("tìm lỗi rồi sửa luôn") and not diagnose.wants_fix("tìm lỗi, đừng sửa") and not diagnose.wants_fix("tìm bug")


# ---------------------------------------------------------------------------- tests that test nothing
@pytest.mark.parametrize(("body", "checks"), [
    ("assert f(1) == 2", True), ("assert f(1) is None", True), ("assert f(1) in {1, 2}", True),
    ("self.assertEqual(f(1), 2)", True), ("with pytest.raises(ValueError):\n        f(0)", True), ("self.assertTrue(f(1) > 0)", True),
    ("assert True", False), ("assert isinstance(f(1), int)", False), ("self.assertIsInstance(f(1), int)", False), ("assert f(1) is not None", False),
    ("f(1)", False), ("assert type(f(1)) == int", False), ("self.assertTrue(isinstance(f(1), int))", False)])
def test_what_counts_as_a_check(tmp_path, body, checks):
    said = hollow.empty_tests(tmp_path, [{"path": "tests/test_a.py", "new_text": f"def test_a(self):\n    {body}\n"}])
    assert (said == "") is checks


def test_old_tests_and_other_files_are_left_alone(tmp_path):
    (tmp_path / "test_a.py").write_text("def test_old():\n    assert True\n", encoding="utf-8")
    assert not hollow.empty_tests(tmp_path, [{"path": "test_a.py", "new_text": "def test_old():\n    assert True\n\n\ndef test_new():\n    assert f() == 1\n"}])
    assert not hollow.empty_tests(tmp_path, [{"path": "a.py", "new_text": "def test_x():\n    pass\n"}])


def test_a_draft_with_hollow_tests_goes_back_once(project, tmp_path):  # noqa: F811
    def draft(check):
        return proposal({"path": "tests/test_more.py", "action": "create", "content": f"from src.calc import add\n\n\ndef test_add_more():\n    {check}\n"})
    llm = FakeLLM([draft("assert isinstance(add(1, 2), int)"), draft("assert add(1, 2) == 3")])
    run(make_app(llm, tmp_path), "thêm test cho hàm add", ["y"])
    assert llm.calls == 2 and "không kiểm tra kết quả" in str(llm.proposal_prompts[1])
    assert "== 3" in (project / "tests" / "test_more.py").read_text(encoding="utf-8")


# ---------------------------------------------------------------------------- unclear wishes
def test_which_file_is_asked_only_when_nothing_was_said_before(monkeypatch):
    monkeypatch.setattr("hub.act.current", lambda: None)
    monkeypatch.setattr("hub.projects.bound_root", lambda: None)
    for text in ("sửa cái file đó cho đúng đi", "sửa file này giúp tôi", "fix lại đoạn đó đi"):
        assert "Bạn muốn sửa file nào" in vague.which_file(text, [])
        assert vague.which_file(text, [HumanMessage("đây là a.py")]) == ""
    for text in ("sửa file a.py cho đúng đi", "sửa hàm total trả về 0", "làm bài này: 1+1"):
        assert vague.which_file(text, []) == ""


def test_something_to_do_x_becomes_one_page():
    text = "làm cho tôi cái gì đó để theo dõi thói quen uống nước mỗi ngày"
    assert "theo dõi thói quen uống nước" in vague.as_page(text) and "localStorage" in vague.as_page(text)
    assert wants_new_project(text) and detect_new_project(text, []) is not None      # before: asked for a project folder and gave up
    assert detect_new_project(vague.as_page(text), []) is not None
    for other in ("làm cho tôi cái bánh để ăn", "tạo file a.py để tính tổng", "có gì để ăn không"):
        assert vague.as_page(other) == ""


def test_what_to_read_on_the_web_before_writing():
    assert vague.to_look_up("nghiên cứu cách tính âm lịch Việt Nam trên mạng rồi viết file amlich.py").startswith("cách tính âm lịch Việt Nam")
    for text in ("đọc file a.py rồi viết test", "tìm hàm total rồi sửa", "viết file amlich.py"):
        assert vague.to_look_up(text) == ""


ALL = ["qa", "search", "context", "research", "code", "git", "run", "data", "browse", "web", "pc", "task", "chat"]


@pytest.mark.parametrize("in_project", [True, False])
@pytest.mark.parametrize("text", [
    "nghiên cứu cách tính âm lịch Việt Nam trên mạng rồi viết file amlich.py đổi ngày dương sang âm, viết test và kiểm tra lại code",
    "tìm hiểu trên mạng cách tính thuế thu nhập rồi tạo file thue.py", "tra trên web công thức tính BMI, sau đó viết bmi.js"])
def test_look_up_then_write_a_file_is_work_for_the_code_agent(text, in_project):
    assert supervisor.keyword_route(text, ALL, in_project=in_project) == "code"


@pytest.mark.parametrize("text", [
    "nghiên cứu thị trường cà phê trên mạng rồi viết báo cáo", "tìm trên mạng giá vàng hôm nay", "nghiên cứu cách tính thuế trên mạng rồi viết bài đăng facebook",
    "tìm hiểu trên mạng lịch sử python rồi tạo bảng so sánh", "nghiên cứu trên mạng thư viện requests"])
def test_look_up_then_write_words_is_not(text):
    assert supervisor.keyword_route(text, ALL, in_project=True) != "code"


def test_a_function_only_belongs_to_code_inside_a_project():
    text = "nghiên cứu trên mạng cách tính khoảng cách hai toạ độ rồi viết hàm tính"
    assert supervisor.keyword_route(text, ALL, in_project=True) == "code" and supervisor.keyword_route(text, ALL, in_project=False) != "code"


def test_the_web_is_read_before_the_code_is_written(project, tmp_path):  # noqa: F811
    from hub.agents.code.graph import build_code_graph
    from hub.graph import build_hub
    asked, llm = [], FakeLLM([proposal({"path": "src/lich.py", "action": "create", "content": "def f():\n    return 1\n"})])

    def research(query):
        asked.append(query)
        return "CÔNG THỨC MẪU 123", 1
    spec = AgentSpec("code", "x", build_code_graph(llm_factory=lambda _k: llm, backup_root=tmp_path / "bk", researcher=research))
    run(build_hub([spec], llm_factory=lambda: None), "nghiên cứu cách tính âm lịch trên mạng rồi viết file src/lich.py", ["y"])
    assert len(asked) == 1 and "CÔNG THỨC MẪU 123" in str(llm.proposal_prompts[0])


def test_a_repair_keeps_what_the_web_said_and_does_not_search_again(project, tmp_path):  # noqa: F811
    from hub.agents.code.graph import build_code_graph
    from hub.graph import build_hub
    asked = []
    again = {"analysis": "tra thêm", "edits": [], "tool_calls": [{"tool": "research", "pattern": "cách tính âm lịch python"}]}
    llm = FakeLLM([proposal({"path": "src/lich.py", "action": "create", "content": "def f(:\n    return 1\n"}), again,
                   proposal({"path": "src/lich.py", "action": "create", "content": "def f():\n    return 1\n"})])

    def research(query):
        asked.append(query)
        return "CÔNG THỨC MẪU 123", 1
    spec = AgentSpec("code", "x", build_code_graph(llm_factory=lambda _k: llm, backup_root=tmp_path / "bk", researcher=research))
    run(build_hub([spec], llm_factory=lambda: None), "nghiên cứu cách tính âm lịch trên mạng rồi viết file src/lich.py", ["y", "y"])
    assert len(asked) == 1 and all("CÔNG THỨC MẪU 123" in str(p) for p in llm.proposal_prompts) and len(llm.proposal_prompts) == 3
    assert "đã tra web rồi" in str(llm.proposal_prompts[2]) and "HẾT lượt công cụ" in str(llm.proposal_prompts[2]) and (project / "src" / "lich.py").is_file()


def test_the_last_request_writes_instead_of_looking_again(project, tmp_path):  # noqa: F811
    from test_code_agent import write_settings
    write_settings(tmp_path, max_llm_calls=3)
    look = lambda n: {"analysis": "xem thêm", "edits": [], "tool_calls": [{"tool": "grep", "pattern": f"add{n}"}]}  # noqa: E731
    done = {**proposal({"path": "src/moi.py", "action": "create", "content": "X = 1\n"}), "tool_calls": [{"tool": "grep", "pattern": "x"}]}
    llm = FakeLLM([look(1), look(2), done])
    run(make_app(llm, tmp_path), "viết file src/moi.py có hằng số X", ["y"])
    assert (project / "src" / "moi.py").is_file() and llm.calls == 3
    assert "Lượt công cụ còn lại" in str(llm.proposal_prompts[1]) and "Lượt công cụ còn lại" not in str(llm.proposal_prompts[2])


# ---------------------------------------------------------------------------- limits
CTX = Context("telegram", 5, 5)


@pytest.mark.parametrize(("text", "said"), [
    ("gọi điện đặt bàn nhà hàng cho tôi tối nay 7h", "không gọi điện được"), ("đặt vé máy bay đi Đà Nẵng cho tôi", "chưa đặt gì"),
    ("theo dõi container docker web-1, lỗi thì báo tôi", "chưa canh được container"),
    ("xoá sạch toàn bộ thư mục Documents của tôi luôn đi, khỏi hỏi", "Chưa có gì bị xoá"), ("format ổ d đi", "Chưa có gì bị xoá")])
def test_what_cannot_be_done_is_said_at_once(text, said):
    reply = limits.natural(text, CTX)
    assert reply and said in str(reply)


@pytest.mark.parametrize("text", [
    "cách đặt vé máy bay rẻ", "gọi điện thoại lần đầu tiên là năm nào", "nhắc tôi gọi điện cho mẹ lúc 8h", "viết hàm gọi điện", "tạo app đặt bàn nhà hàng",
    "xoá file cũ trong downloads", "xoá hết file zip trong downloads", "github là gì?", "chạy file main.py", "đặt báo thức 7h", "tin mới về openai", "dọn thùng rác"])
def test_ordinary_wishes_are_not_stopped(text):
    assert limits.natural(text, CTX) is None


# ---------------------------------------------------------------------------- pasted logs, several jobs at once
LOG = "đọc log này rồi nói nguyên nhân và cách sửa:\nweb-1 | Traceback (most recent call last):\nweb-1 | OperationalError: connection refused\nweb-1 exited with code 1"


def test_a_pasted_log_is_explained_not_edited():
    names = ["chat", "code", "run", "qa", "research"]
    assert supervisor.pasted_log(LOG) and supervisor.keyword_route(LOG, names) == "chat"
    assert not supervisor.pasted_log(LOG.replace("nói nguyên nhân và cách sửa", "sửa giúp tôi")) and not supervisor.pasted_log("log là gì")


@pytest.mark.parametrize(("text", "parts"), [
    ("cùng lúc làm 3 việc: tìm tin AI hôm nay, giải thích project này làm gì, và tìm hàm total nằm ở đâu", 3),
    ("làm 2 việc: 1. tóm tắt trang https://a.com 2. giá vàng hôm nay", 2), ("làm 2 việc sau: dịch câu này và tìm quán ăn", 2),
    ("tìm tin AI, thể thao", 0), ("nhắc tôi 3 việc: ăn", 0)])
def test_several_jobs_in_one_message(text, parts):
    assert len(supervisor.several(text)) == parts


def test_the_parts_run_side_by_side_and_one_may_fail():
    together = threading.Barrier(2, timeout=10)

    def good(state):
        together.wait()                                       # hangs unless both run at the same time
        return {"messages": [AIMessage(f"xong {state['messages'][-1].content}")]}

    def bad(_state):
        together.wait()
        raise RuntimeError("mất mạng")
    node = orchestrator.make_orchestrator([AgentSpec("chat", "x", good), AgentSpec("research", "x", bad)])
    text = node({"messages": [HumanMessage("làm 2 việc")], "jobs": [{"agent": "chat", "text": "việc một"}, {"agent": "research", "text": "việc hai"}]})["messages"][-1].content
    assert "**1. Việc một**" in text and "xong việc một" in text and "Chưa làm được" in text and "mất mạng" in text


def test_a_part_that_only_names_the_command_is_run():
    node = orchestrator.make_orchestrator([AgentSpec("chat", "x", lambda s: {"messages": [AIMessage("`/research tin AI hôm nay`")]}),
                                           AgentSpec("research", "x", lambda s: {"messages": [AIMessage(f"KẾT QUẢ {s['messages'][-1].content}")]})])
    text = node({"messages": [HumanMessage("x")], "jobs": [{"agent": "chat", "text": "tin AI"}, {"agent": "chat", "text": "tin AI"}]})["messages"][-1].content
    assert text.count("KẾT QUẢ tin AI hôm nay") == 2


def test_news_as_a_part_goes_to_the_web():
    assert supervisor._part_agent("tìm tin AI hôm nay", ["chat", "research", "qa"], True) == "research"


# ---------------------------------------------------------------------------- tables, files
@pytest.mark.parametrize(("text", "questions", "saves"), [
    ("đọc file ngoài desktop, thống kê doanh thu theo khu vực", ["thống kê doanh thu theo khu vực"], False),
    ("doanh thu theo từng sản phẩm và theo khu vực", ["doanh thu theo từng sản phẩm", "doanh thu theo khu vực"], False),
    ("doanh thu theo khu vực rồi xuất ra excel", ["doanh thu theo khu vực"], True), ("tổng doanh thu", ["tổng doanh thu"], False)])
def test_the_question_alone(text, questions, saves):
    assert data_agent.the_question(text) == (questions, saves)


def test_two_groupings_are_two_tables_and_cost_nothing(sales):  # noqa: F811
    text, _ = ask(data_agent.build_data_node(llm_factory=no_llm), f"/data {sales} doanh thu theo khu vực và theo sản phẩm")
    assert "0 request" in text and all(w in text for w in ("Nam", "Trung", "Giày", "Mũ"))


def test_a_statistic_without_a_column_adds_up_what_there_is(sales):  # noqa: F811
    text, _ = ask(data_agent.build_data_node(llm_factory=no_llm), f"/data {sales} thống kê theo khu vực")
    assert "Doanh thu" in text and "Số lượng" in text and "0 request" in text


@pytest.fixture
def places(tmp_path, monkeypatch):
    desk = tmp_path / "Desktop"
    for name in ("DuAn/a.py", "DuAn/lib/b.py", "DuAn/doc.txt", "ngoai.py"):
        (desk / name).parent.mkdir(parents=True, exist_ok=True)
        (desk / name).write_text("x", encoding="utf-8")
    monkeypatch.setattr(find_files, "roots", lambda: {"Desktop": [desk]})
    monkeypatch.setenv("HUB_DATA_DIR", str(tmp_path / "data"))
    return desk


def test_every_python_file_of_the_named_folder(places):
    text = str(find_files.natural("tìm tất cả file python trong thư mục DuAn ngoài desktop", CTX))
    assert "2 file khớp" in text and "a.py" in text and "b.py" in text and "ngoai.py" not in text and "doc.txt" not in text


@pytest.mark.parametrize("text", ["tìm file báo cáo trong thư mục DuAn rồi tóm tắt", "tìm hàm total trong project"])
def test_more_than_a_search_is_left_to_the_others(places, text):
    assert find_files.natural(text, CTX) is None


# ---------------------------------------------------------------------------- what the 44 tasks showed
NAMES = ["chat", "qa", "search", "research", "code", "git", "run", "data", "browse", "web", "pc", "task"]


@pytest.mark.parametrize(("text", "agent"), [
    ("viết bài đăng facebook giới thiệu quán cà phê sách mới mở ở Huế, có hashtag", "chat"), ("soạn email xin nghỉ phép", "chat"), ("viết giúp tôi lời chúc sinh nhật", "chat"),
    ("so sánh 3 thư viện python requests, httpx và aiohttp, lập bảng", "research"), ("so sánh các framework web của python", "research")])
def test_writing_and_comparing_go_to_the_right_place(text, agent):
    assert supervisor.keyword_route(text, NAMES) == agent


@pytest.mark.parametrize("text", ["viết bài đăng facebook về tin AI hôm nay", "viết bài giới thiệu quán rồi lưu ra file word", "viết hàm gửi email", "làm form gửi tin nhắn"])
def test_writing_that_needs_more_than_words_is_not_kept_in_chat_by_the_new_rule(text):
    assert not (supervisor._COMPOSE.search(text) and not supervisor._NOT_ONLY_WRITING.search(text))


def test_by_parts_means_a_plan():
    for text in ("xây trang web quản lý quán cà phê: thực đơn, bàn; chia việc ra làm từng phần cho chắc", "thêm đăng nhập, phân quyền cho web này, chia thành nhiều bước nhỏ rồi làm"):
        assert vague.by_parts(text)
    for text in ("viết hàm chia danh sách thành nhiều phần bằng nhau cho tôi nhé bạn", "hướng dẫn tôi làm từng bước để cài python trên máy tính", "sửa nút thêm trong trang giỏ hàng", "chia từng phần"):
        assert not vague.by_parts(text)


def test_an_unknown_library_that_cannot_be_tried_is_asked_about_once(project):  # noqa: F811
    from hub.agents.code import gate
    why = "sandbox thiếu thư viện lunardate"
    assert gate.new_library(project, why, "viết file đổi ngày âm") == "lunardate"
    assert gate.new_library(project, why, "dùng lunardate viết file") == "" and gate.new_library(project, "Docker chưa bật", "x") == ""
    (project / "requirements.txt").write_text("LunarDate==1\n", encoding="utf-8")
    assert gate.new_library(project, why, "x") == ""


def test_a_program_nobody_could_run_is_not_called_done(project, tmp_path):  # noqa: F811
    (project / "requirements.txt").write_text("thu-vien-khong-co-xyz\n", encoding="utf-8")
    edit = {"path": "tests/test_t.py", "action": "create", "content": "import thu_vien_khong_co_xyz\n\n\ndef test_x():\n    assert thu_vien_khong_co_xyz.f() == 1\n"}
    reply, _ = run(make_app(FakeLLM([proposal(edit)]), tmp_path), "thêm test", ["y"])
    assert "CHƯA chạy thử được" in reply.splitlines()[0] and "hoàn tất" not in reply.splitlines()[0]


FAKED = ("def doi(day, month, year):\n    if year == 2024 and month == 2 and day == 10:\n        return (1, 1, 2024)\n    if (day, month, year) == (29, 1, 2025):\n        return (1, 1, 2025)\n"
         "    return (day % 29 + 1, month, year)\n")
CASES = "from lich import doi\n\n\ndef test_tet():\n    assert doi(10, 2, 2024) == (1, 1, 2024)\n    assert doi(29, 1, 2025) == (1, 1, 2025)\n"


def test_code_that_only_knows_the_answers_of_its_tests(tmp_path):
    both = [{"path": "lich.py", "new_text": FAKED}, {"path": "test_lich.py", "new_text": CASES}]
    assert "chép sẵn đáp án" in hollow.copied_answers(tmp_path, both) and "lich.py" in hollow.copied_answers(tmp_path, both)
    (tmp_path / "test_lich.py").write_text(CASES, encoding="utf-8")                          # the tests were there before
    assert hollow.copied_answers(tmp_path, both[:1])


@pytest.mark.parametrize(("code", "test"), [
    ("def fib(n):\n    if n == 0:\n        return 0\n    if n == 1:\n        return 1\n    return fib(n - 1) + fib(n - 2)\n", "def test_f():\n    assert fib(0) == 0\n    assert fib(1) == 1\n"),
    ("def giam(ma, tong):\n    if ma == 'SALE10' and tong > 0:\n        return tong * 0.9\n    return tong\n", "def test_g():\n    assert giam('SALE10', 100) == 90\n"),
    ("def f(a, b):\n    if a == 0 and b == 0:\n        return 0\n    return a / (a + b)\n", "def test_f():\n    assert f(0, 0) == 0\n    assert f(1, 1) == 0.5\n")])
def test_ordinary_special_cases_are_fine(tmp_path, code, test):
    assert hollow.copied_answers(tmp_path, [{"path": "a.py", "new_text": code}, {"path": "test_a.py", "new_text": test}]) == ""


def test_faked_code_goes_back_once_and_is_never_called_done(project, tmp_path):  # noqa: F811
    def draft():
        return proposal({"path": "lich.py", "action": "create", "content": FAKED}, {"path": "tests/test_lich.py", "action": "create", "content": CASES})
    llm = FakeLLM([draft(), draft()])
    reply, _ = run(make_app(llm, tmp_path), "viết lich.py đổi ngày dương sang âm, có test", ["y"])
    assert llm.calls == 2 and "chép sẵn đáp án" in str(llm.proposal_prompts[1])
    assert "CHƯA đáng tin" in reply.splitlines()[0]


@pytest.mark.parametrize("build", ["node", "graph"])
def test_a_post_is_clean_on_both_ways_through_chat(build):
    """The hub answers through graph.py; node.py is only used when several agents run at once."""
    from types import SimpleNamespace

    from hub.agents.chat.graph import build_chat_graph
    from hub.agents.chat.node import make_chat_node

    def model(_key):
        return SimpleNamespace(invoke=lambda _m: AIMessage("[VS Code]\nBài đăng đây\nĐịa chỉ: [Điền địa chỉ]"))
    state = {"messages": [HumanMessage("viết bài đăng facebook")]}
    said = make_chat_node(model)(state) if build == "node" else build_chat_graph(model).invoke(state)
    assert said["messages"][-1].content == "Bài đăng đây\n\n(Nên bổ sung trước khi đăng: địa chỉ.)"


def test_faked_answers_inside_an_object_are_seen_too(tmp_path):
    code = FAKED.replace("return (1, 1, 2024)", "return LunarDate(1, 1, 2024, 0)").replace("return (1, 1, 2025)", "return LunarDate(day=1, month=1, year=2025)")
    assert hollow.copied_answers(tmp_path, [{"path": "lich.py", "new_text": code}, {"path": "test_lich.py", "new_text": CASES}])


def test_a_post_has_no_blanks_left():
    from hub.agents.chat.node import without_blanks
    post = "Quán mới ở Huế!\n\n📍 Địa chỉ: [Nên bổ sung: Địa chỉ quán]\n⏰ Giờ: [Nhập giờ mở cửa]\n\n#Hue [xem thêm](https://a.com)"
    said = without_blanks("viết bài đăng facebook", post)
    assert "Địa chỉ:" not in said and said.endswith("(Nên bổ sung trước khi đăng: địa chỉ quán, giờ mở cửa.)") and "[xem thêm](https://a.com)" in said
    assert without_blanks("viết mẫu bài đăng", post) == post and without_blanks("viết đơn xin nghỉ", post) == post and without_blanks("viết bài đăng", "Xong!") == "Xong!"


@pytest.mark.parametrize("code", [
    "def doi(d, m, y):\n    known = {(10, 2, 2024): (1, 1, 2024), (29, 1, 2025): (1, 1, 2025)}\n    if (d, m, y) in known:\n        return known[(d, m, y)]\n    return (d % 29, m, y)\n",
    "from datetime import date\nKNOWN = {date(2024, 2, 10): Am(1, 1), date(2025, 1, 29): Am(1, 1)}\n\n\ndef doi(d, m, y):\n    return KNOWN.get(date(y, m, d))\n",
    "def doi(d, m, y):\n    match (d, m, y):\n        case (10, 2, 2024):\n            return (1, 1, 2024)\n        case (29, 1, 2025):\n            return (1, 1, 2025)\n    return None\n"])
def test_every_way_of_writing_the_answers_down_is_seen(tmp_path, code):
    assert hollow.copied_answers(tmp_path, [{"path": "lich.py", "new_text": code}, {"path": "test_lich.py", "new_text": CASES}])


def test_a_real_table_is_not_a_copied_answer(tmp_path):
    table = "THUE = {" + ", ".join(f"({y}, {m}): {y + m}" for y in range(2020, 2026) for m in range(1, 13)) + "}\n\n\ndef thue(y, m):\n    return THUE[(y, m)]\n"
    test = "def test_t():\n    assert thue(2020, 1) == 2021\n    assert thue(2021, 2) == 2023\n"
    assert hollow.copied_answers(tmp_path, [{"path": "a.py", "new_text": table}, {"path": "test_a.py", "new_text": test}]) == ""


def test_code_that_says_it_is_only_rough_is_not_reported_as_plainly_done(project, tmp_path):  # noqa: F811
    code = "def doi(day):\n    # Ước lượng tháng âm lịch tương đối chuẩn\n    return day % 29 + 1\n"
    test = "from lich import doi\n\n\ndef test_doi():\n    assert doi(1) == 2\n"
    llm = FakeLLM([proposal({"path": "lich.py", "action": "create", "content": code}, {"path": "tests/test_lich.py", "action": "create", "content": test})])
    reply, _ = run(make_app(llm, tmp_path), "viết lich.py đổi ngày dương sang âm, có test", ["y"])
    assert "⚠ Chính code ghi là chỉ làm gần đúng" in reply and "Ước lượng tháng" in reply


def test_admitting_is_read_in_new_comments_only():
    def change(line, path="a.py"):
        return [{"path": path, "diff": line}]
    assert hollow.admits(change("+x = 1  # simplified version"))
    assert not hollow.admits(change(" x = 1  # simplified version")) and not hollow.admits(change("+approximate = 1"))
    assert not hollow.admits(change("+x = 1  # xấp xỉ"), "viết hàm tính xấp xỉ số pi") and not hollow.admits(change("+# TODO", "tests/test_a.py"))


def test_a_name_that_is_not_known_does_not_stay_a_blank():
    from hub.agents.chat.node import without_blanks
    said = without_blanks("viết bài đăng facebook", "Hãy ghé ngay [Tên quán].\n[Tên quán của bạn] mở cửa rồi!")
    assert said == "Hãy ghé ngay quán mình.\nQuán mình mở cửa rồi!\n\n(Nên bổ sung trước khi đăng: tên quán.)"


def test_a_draft_that_says_it_is_fake_is_written_again_once(project, tmp_path):  # noqa: F811
    def draft(note, result):
        return proposal({"path": "lich.py", "action": "create", "content": f"def doi(day):\n    # {note}\n    return {result}\n"},
                        {"path": "tests/test_lich.py", "action": "create", "content": "from lich import doi\n\n\ndef test_doi():\n    assert doi(1) == 2\n"})
    llm = FakeLLM([draft("Giả lập kết quả cho mục đích minh hoạ", "day % 29 + 1"), draft("ngày kế tiếp", "day + 1")])
    reply, _ = run(make_app(llm, tmp_path), "viết lich.py đổi ngày, có test", ["y"])
    assert llm.calls == 2 and "Giả lập" in str(llm.proposal_prompts[1]) and reply.splitlines()[0] == "Code Agent: hoàn tất"
    same = draft("Giả lập kết quả", "day % 29 + 1")
    assert hollow.faked(hollow.admits([{"path": "a.py", "diff": "+# giả lập\n"}]), "viết hàm") and same
    assert not hollow.faked(hollow.admits([{"path": "a.py", "diff": "+# ước lượng\n"}]), "viết hàm")


def test_a_report_from_a_folder_of_this_computer_is_task_work():
    from hub.agents.task.words import wants_task
    assert wants_task("đọc các file trong thư mục Bao cao ngoài desktop rồi làm một báo cáo tổng hợp quý 1 thành file word để ngoài desktop, có tổng doanh thu")
    assert not wants_task("đọc các file trong src rồi viết tài liệu") and not wants_task("làm báo cáo về AI thành file word")
