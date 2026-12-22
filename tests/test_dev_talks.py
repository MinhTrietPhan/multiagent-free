"""What nineteen conversations written for this purpose got wrong: thinking shown to the user, reminders that pile up,
"trả lại như cũ" sent to the model, a repaired error reported as open."""
from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from test_code_agent import ADD_ONLY, ADD_SUB, FakeLLM, project, proposal  # noqa: F401
from test_code_agent import make_app as code_app
from test_code_agent import run as run_code
from test_handoff import ScriptedLLM
from test_understand import chat  # noqa: F401
from test_watch_brief import fake_get

from hub import act, brief, quick, reminders, status
from hub.agents.chat import graph as chat_graph
from hub.agents.code import followup, gate, report
from hub.agents.run.plan import wants_how, wants_try
from hub.supervisor import keyword_route

NAMES = ["chat", "code", "qa", "research", "search", "run", "git"]


# --------------------------------------------------------------------------- the chat agent's answer
def ask(replies, *talk, targets=("research", "code")):
    llm = ScriptedLLM(replies)
    app = chat_graph.build_chat_graph(llm_factory=lambda _key: llm, tools_provider=dict)
    messages = [HumanMessage(t) if n % 2 == 0 else AIMessage(t, name="chat") for n, t in enumerate(talk)]
    with act.acting(quick.Context("telegram", 7, 7)):
        out = app.invoke({"messages": messages, "handoff_targets": list(targets)})
    return out, llm


def test_a_handoff_in_the_name_of_the_agent():
    out, _ = ask(["```research\ntask: máy tính bảng cho sinh viên tầm 8 triệu\n```"], "8 triệu mua máy tính bảng nào")
    assert out["handoff"] == "research" and out["handoff_task"] == "máy tính bảng cho sinh viên tầm 8 triệu"
    assert chat_graph.parse_handoff_block("```python\nprint(1)\n```", ["research"]) == ("", "")
    assert chat_graph.parse_handoff_block("Xem đây:\n```research\ntask: x\n```\nnhé", ["research"]) == ("", "")


def test_a_stray_block_and_thinking_aloud_are_not_shown():
    out, _ = ask(['```json\n{"agent": "Bánh mì giòn rụm"}\n```\nCrispy bread, warm heart!'], "dịch câu đó đi")
    assert out["messages"][-1].content == "Crispy bread, warm heart!"
    aloud = "Người dùng muốn so sánh hai cách.\n\nCần trả lời ngắn gọn:\n1. Cách A\n\nTrả lời theo đúng quy chuẩn.\nCách A nhanh hơn, cách B rẻ hơn."
    out, _ = ask([aloud], "cách nào hơn")
    assert out["messages"][-1].content == "Cách A nhanh hơn, cách B rẻ hơn."
    kept = "Người dùng muốn xoá tài khoản thì vào Cài đặt."
    assert chat_graph.without_thinking(kept) == kept                       # an answer about users, not a plan


def test_an_agent_that_does_not_exist_is_asked_for_the_answer():
    out, llm = ask(['```handoff\n{"agent": "calculator"}\n```', "Bằng 42."], "6 nhân 7")
    assert out["messages"][-1].content == "Bằng 42." and "CHUYỂN VIỆC" in llm.prompts[0] and "CHUYỂN VIỆC" not in llm.prompts[1]


def test_a_yes_to_nothing_asks_what_is_meant():
    for text in ("ừ", "làm tiếp đi", "có", "tiếp đi"):
        out, llm = ask([], text)
        assert out["messages"][-1].content == chat_graph.ASK_WHAT and not llm.prompts
    out, _ = ask(["Đây là đoạn còn lại."], "viết bài thơ", "Đoạn một. Viết tiếp không?", "ừ")
    assert out["messages"][-1].content == "Đây là đoạn còn lại."


def test_reads_aloud_only_when_asked(monkeypatch):
    said = []
    monkeypatch.setattr("hub.speak.say_command", lambda arg, _ctx: said.append(arg) or "🔊")
    assert not act.run(["/say 106 triệu"], "gửi 100 triệu lãi 6% được bao nhiêu")[0].ok and not said
    assert act.run(["/say chào bạn"], "đọc câu này thành tiếng giúp tôi")[0].ok and said


# --------------------------------------------------------------------------- reminders and timers
def test_another_time_replaces_the_reminder(chat):  # noqa: F811
    say = chat()
    say("8h tối mỗi ngày nhắc tôi tưới cây")
    assert "mỗi ngày lúc 21:00 (trước là mỗi ngày lúc 20:00)" in say("đổi thành 9h nha")[1]
    [item] = reminders.store().list()
    assert item.command == "remind|tưới cây" and item.rule["times"] == [[21, 0]]
    assert "20:30" in say("à nhầm 8h30")[1] and len(reminders.store().list()) == 1
    assert say("đổi thành màu đỏ")[1] is None
    say("mở zalo")
    assert say("đổi thành 7h")[1] is None and reminders.store().list()[0].rule["times"] == [[20, 30]]     # about something else now


def test_a_reminder_is_called_off_in_words(chat):  # noqa: F811
    say = chat()
    say("mai 7h sáng nhắc tôi đi chợ")
    say("mai 9h sáng nhắc tôi gọi mẹ")
    assert "đi chợ" in say("bỏ nhắc đi chợ đi")[1]
    assert [i.command for i in reminders.store().list()] == ["remind|gọi mẹ"]
    assert "gọi mẹ" in say("tôi đang có nhắc gì")[1]
    assert "Đã huỷ: gọi mẹ" in say("thôi khỏi nhắc nữa")[1] and not reminders.store().list()
    assert say("bỏ cái nút đó đi")[1] is None and say("khỏi ăn sáng")[1] is None
    say.ctx.extra["bound"] = "D:/x"
    assert say("bỏ hẹn giờ đi")[1] is None                                  # in a project: its code


def test_no_music_is_a_reminder(chat):  # noqa: F811
    say = chat(playing="Bài hát A")
    say("mai 7h sáng nhắc tôi đi chợ")
    say("dừng nhạc đi")
    assert len(reminders.store().list()) == 1


def test_now_and_later_in_one_sentence(chat):  # noqa: F811
    say = chat()
    done, reply = say("mở nhạc piano nhẹ lên rồi 1 tiếng nữa tắt máy giùm")
    assert done == ["play nhạc piano nhẹ (video 1)"] and "⏳ Sẽ tắt máy" in reply
    assert [i.command for i in reminders.store().list()] == ["do|shutdown"]
    done, reply = say("thôi khỏi tắt máy nữa")
    assert not done and "Đã huỷ: tắt máy" in reply and not reminders.store().list()
    say("45p nữa tắt nhạc rồi khoá máy")
    assert sorted(i.command for i in reminders.store().list()) == ["do|lock", "do|pause"]


def test_when_the_video_ends(chat):  # noqa: F811
    say = chat()
    say("mở video cá heo")
    done, reply = say("xem xong rồi tắt giùm")
    assert not done and "Sẽ tạm dừng video" in reply and "10 phút" in reply
    [item] = reminders.store().list()
    assert item.command == "do|pause" and datetime.fromisoformat(item.rule["at"]) - datetime.now() > timedelta(minutes=9)
    assert any("tắt máy" in command for row in reply.buttons for _label, command in row)


# --------------------------------------------------------------------------- the computer
def test_several_programs_and_little_words(chat):  # noqa: F811
    say = chat()
    assert say("mở word với chrome lên")[0] == ["app Word", "app Google Chrome"]
    assert say("mở excel lên giúp tôi")[0] == ["app Excel"]
    assert say("mở word với cái gì đó lạ lắm")[0] == []
    assert say.pc.volume == 40
    say = chat(playing="Bài hát A")
    assert say("nhỏ tiếng xuống tí")[0] == ["down"]


def test_a_slow_computer_and_a_full_disk(chat):  # noqa: F811
    say = chat()
    reply = say("máy sao chậm quá vậy")[1]
    assert "không quá tải" in reply and "chrome: 3.2 GB" in reply
    assert say("ổ C còn nhiêu")[1] == "💾 C: còn 120/480 GB" and say("bài này đọc chậm quá")[1] is None
    busy = status.why_slow(lambda: {"cpu": 97, "ram": 93, "ram_total": 8.0}, lambda: [], lambda: [("C:", 5.0, 240.0)])
    assert "CPU đang bận 97%" in busy and "RAM gần đầy" in busy and "ổ C: sắp đầy" in busy


def test_a_document_is_looked_for_on_the_computer(chat, tmp_path):  # noqa: F811
    (tmp_path / "Desktop").mkdir()
    (tmp_path / "Desktop" / "bao cao quy 3.docx").write_text("x")
    say = chat()
    assert "bao cao quy 3.docx" in say("tìm file báo cáo quý 3 cho tôi")[1]
    assert say("tìm file xử lý đăng nhập")[1] is None and keyword_route("tìm file xử lý đăng nhập", NAMES) == "search"


@pytest.mark.parametrize("text, days", [("cuối tuần này đà nẵng có mưa ko", 2), ("đà nẵng mai nóng không", 3), ("chủ nhật đà nẵng có nắng không", 1),
                                        ("da nang co mua khong", 3), ("cuối tuần có nên mua vàng không", 0), ("mai mua gì ăn không", 0),
                                        ("đà nẵng có quán nào ngon không", 0), ("trời mưa to quá", 0), ("game này nóng máy không", 0)])
def test_weather_with_the_place_anywhere(text, days, monkeypatch, tmp_path):
    monkeypatch.setenv("HUB_DATA_DIR", str(tmp_path / "data"))
    reply = brief.natural_weather(text, quick.Context(), fake_get)
    assert (reply or "").count("\n- ") == days


# --------------------------------------------------------------------------- the project
def test_two_questions_are_not_only_how_to_run():
    assert wants_try("chạy thử tôi xem ra gì") and wants_how("code này chạy sao")
    assert not wants_how("dự án này để làm gì vậy, chạy sao") and not wants_try("chạy thử nghiệm A/B là gì")
    assert keyword_route("dự án này để làm gì vậy, chạy sao", NAMES, in_project=True) == "qa"


@pytest.mark.parametrize("text, yes", [("thôi trả lại như cũ đi", True), ("hoàn tác đi", True), ("quay lại bản cũ", True), ("bỏ cái vừa sửa đi", True),
                                       ("trả lại màu cũ", False), ("bỏ cái nút vừa thêm đi", False), ("thêm nút hoàn tác", False),
                                       ("đổi lại tên cũ cho hàm này", False), ("sửa lại cho đúng", False)])
def test_take_the_last_change_back(text, yes):
    assert followup.wants_undo(text) is yes
    if yes:
        assert keyword_route(text, NAMES, "code") == "code" and keyword_route(text, NAMES, "chat") != "code"


def test_undo_in_words_costs_no_request(project, tmp_path):  # noqa: F811
    llm = FakeLLM([proposal(ADD_SUB)])
    app = code_app(llm, tmp_path)
    run_code(app, "thêm hàm sub vào src/calc.py", ["y"])
    assert "def sub" in (project / "src" / "calc.py").read_text()
    reply, _ = run_code(app, "thôi trả lại như cũ đi")
    assert "Đã hoàn tác" in reply and "thêm hàm sub" in reply and (project / "src" / "calc.py").read_text() == ADD_ONLY and llm.calls == 1
    assert "đã được hoàn tác" in run_code(app, "hoàn tác đi")[0] and llm.calls == 1


def test_an_error_that_was_repaired_is_not_open():
    bad = {"cmd": "python a.py", "ok": False, "output": "Traceback: ValueError", "seconds": 0.5}
    good = {**bad, "ok": True, "output": ""}
    state = {"applied_all": [{"path": "a.py", "action": "modify"}], "project_root": "D:/x", "command_results": [bad, good], "check_results": []}
    text = report.render_report(state)
    assert report.went_well(state) and "hoàn tất" in text and "Traceback" not in text
    assert "CHƯA đạt" in report.render_report({**state, "command_results": [good, bad]})
    assert not report.went_well({**state, "command_results": [bad, {**good, "skipped": True}]})         # skipped proves nothing


def test_ruff_only_reads(tmp_path):
    inside, outside = tmp_path / "p", tmp_path / "tools" / "ruff.exe"
    inside.mkdir()
    argv = [str(outside), "check", "--select", "F821", "a.py"]
    assert gate.reads_only(argv, inside) == argv
    assert gate.reads_only([str(inside / "ruff.exe"), "check", "a.py"], inside) is None        # a program the model wrote
    assert gate.reads_only([str(outside), "check", "--fix", "a.py"], inside) is None and gate.reads_only(["ruff", "check"], Path(inside)) is None


# --------------------------------------------------------------------------- the second round of conversations
def test_more_ways_to_think_aloud():
    for plan in ('Người dùng phản hồi "cuối tuần tôi bận" dựa trên lịch ở trên.\nCách xử lý: viết lại lịch 5 ngày.\nĐộ dài: ngắn gọn.\nKhông chuyển agent.\n',
                 "Câu hỏi kiến thức chung, tự trả lời ngắn gọn:\n"):
        assert chat_graph.without_thinking(plan + "- Thứ 2: nghe 30 phút, thứ 3: nói 30 phút") == "- Thứ 2: nghe 30 phút, thứ 3: nói 30 phút"
    kept = "Yêu cầu: máy có Python 3.11 trở lên.\nRồi chạy `pip install x`."
    assert chat_graph.without_thinking(kept) == kept


def test_nothing_to_go_on_twice_in_a_row():
    out, llm = ask([], "có", chat_graph.ASK_WHAT, "tiếp đi")
    assert out["messages"][-1].content == chat_graph.ASK_WHAT and not llm.prompts


def test_a_sum_in_a_question_is_not_an_expense():
    assert act.problem("/chi gửi 100 triệu", "gửi 100 triệu lãi 6% thì được nhiêu")[0]
    assert not act.problem("/chi cà phê 35k", "ghi giùm tôi cà phê 35k")[0] and not act.problem("/chi tuần này", "tuần này tôi tiêu bao nhiêu")[0]


def test_the_front_page_of_a_site_called_by_name():
    said = "mở trang tuổi trẻ lên"
    assert not act.problem("/open https://tuoitre.vn", said)[0]
    for link in ("https://tuoitre.vn/tin-abc", "https://tuoitre.xyz", "https://thanhnien.vn", "https://tuoitre.vn.evil.com"):
        assert act.problem(f"/open {link}", said)[0]


def test_pages_and_songs_in_plain_words(chat):  # noqa: F811
    say = chat()
    assert say("mở trang vnexpress lên")[0] == ["open https://vnexpress.net"]
    assert say("cho tôi nghe bài lạc trôi")[0][0] == "play bài lạc trôi (video 1)"
    assert say("dừng chút")[0] == ["pause"] and say("tiếp đi")[0] == ["play"]
    assert say("mở bài tập toán lên")[0] == [] and say("bài này hay ghê")[1] is None


def test_a_reminder_before_the_reminder(chat):  # noqa: F811
    say = chat()
    assert "«họp nhóm»" in say("ngày mai 3h chiều nhắc tôi họp nhóm")[1]
    assert "14:45" in say("với nhắc trước 15 phút nữa")[1] and len(reminders.store().list()) == 2


def test_the_next_step_stays_with_the_project_just_made(tmp_path):
    from hub.agents.qa.project import resolve_project_root
    home, made = tmp_path / "home", tmp_path / "made"
    for folder in (home, made):
        folder.mkdir()
    (home / "cua_toi.py").write_text("x = 1\n")
    new = AIMessage(f"Code Agent: hoàn tất\n📁 Dự án mới: {made}\n\nĐã tạo: main.py", name="code")
    again = AIMessage(f"Code Agent: hoàn tất\nProject: {made}\n", name="code")
    back = AIMessage(f"Code Agent: hoàn tất\nProject: {home}\n", name="code")
    with act.acting(quick.Context("telegram", 7, 7, extra={"bound": str(home)})):
        def root(question, *messages):
            return resolve_project_root({"messages": [HumanMessage("làm đi"), *messages, HumanMessage(question)]}, question)
        assert root("xuất quá số thì phải báo", new) == made.resolve() == root("thêm cột giá", new, again)
        assert root("thêm cột giá", new, back) == home and root("sửa cua_toi.py", new) == home and root("thêm cột giá") == home
        assert root("thêm cột giá", again) == home                          # one turn elsewhere does not move the session


def test_a_promise_without_an_edit_is_asked_again(project, tmp_path):  # noqa: F811
    from hub.agents.code.graph import _PROMISES
    assert _PROMISES.search("Tôi sẽ sửa lại các điều kiện") and not _PROMISES.search("Code đã đúng, không cần sửa gì.")
