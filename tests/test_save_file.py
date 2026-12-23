"""Saving the code the hub just wrote, volume by percent, and other everyday sentences that used to fail."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from hub import act, find_files, save_file
from hub.agents.code.newproject import detect_new_project
from hub.opener import set_volume, volume_to
from hub.reminders import action_of

PAGE = "Đây là trang:\n```html\n<!DOCTYPE html>\n<html><head><title>Lý thuyết GAF</title></head>\n<body>GAF</body>\n</html>\n```\nLưu bằng `/code`."


@pytest.fixture
def desk(tmp_path, monkeypatch):
    places = {name: [tmp_path / name] for name in ("Desktop", "Documents", "Downloads")}
    for paths in places.values():
        paths[0].mkdir()
    monkeypatch.setattr(find_files, "roots", lambda: places)
    return tmp_path


class Store:
    def __init__(self, messages):
        self.messages = messages

    def load_history(self, _thread, _limit):
        return self.messages


def ctx_with(*answers):
    messages = [m for a in answers for m in ({"role": "user", "content": "viết đi"}, {"role": "assistant", "content": a})]
    return SimpleNamespace(store=Store(messages), thread="t1", interface="telegram")


@pytest.mark.parametrize("text, place, name", [
    ("tạo file ra desktop", "Desktop", ""),
    ("/code tạo file gaf.html ở desktop với nội dung trên", "Desktop", "gaf.html"),
    ("lưu đoạn code trên thành gaf.html", "", "gaf.html"),
    ("lưu file này vào documents", "Documents", ""),
])
def test_sentences_that_save(text, place, name):
    assert save_file.wanted(text) and save_file.place_of(text) == place and save_file.name_of(text) == name


@pytest.mark.parametrize("text", ["tạo file test cho hàm cong", "tạo file README cho dự án", "code trang html về gaf", "lưu lại"])
def test_sentences_that_do_not(text):
    assert not save_file.wanted(text)


def test_save_the_last_page_to_the_desktop(desk):
    reply = save_file.natural("tạo file ra desktop", ctx_with("chào", PAGE))
    saved = desk / "Desktop" / "ly-thuyet-gaf.html"
    assert saved.read_text(encoding="utf-8").startswith("<!DOCTYPE html>") and str(saved) in reply
    assert list(map(str, reply.files)) == [str(saved)] and reply.buttons == [[("🌐 Mở file", "/save mở")]]
    again = save_file.natural("lưu đoạn code trên thành ly-thuyet-gaf.html ở desktop", ctx_with(PAGE))
    assert "ly-thuyet-gaf-2.html" in again and saved.read_text(encoding="utf-8").startswith("<!DOCTYPE")      # never overwritten


def test_nothing_to_save_is_left_to_the_agents(desk):
    assert save_file.natural("tạo file ra desktop", ctx_with("Không có code ở đây.")) is None
    assert "Chưa thấy đoạn code" in save_file.save_command("desktop", ctx_with("Không có code."))


def test_a_named_file_and_a_python_block(desk):
    reply = save_file.save_command("documents tinh.py", ctx_with("```python\ndef cong(a, b):\n    return a + b\n```"))
    assert (desk / "Documents" / "tinh.py").read_text(encoding="utf-8") == "def cong(a, b):\n    return a + b\n" and reply.buttons == []


def test_the_code_agent_saves_instead_of_asking_for_a_project(desk):
    from langchain_core.messages import AIMessage, HumanMessage
    from hub.agents.code.graph import build_code_graph
    graph = build_code_graph(llm_factory=lambda *_a, **_k: pytest.fail("no model call"))
    out = graph.invoke({"messages": [HumanMessage("viết trang gaf"), AIMessage(PAGE),
                                     HumanMessage("tạo file gaf.html ở desktop với nội dung trên")]})
    assert "Đã lưu" in out["messages"][-1].content and (desk / "Desktop" / "gaf.html").exists()


def test_chat_offers_to_save_a_whole_file(monkeypatch):
    from hub.agents.chat import graph
    from hub.quick import Context
    monkeypatch.setattr(graph, "bound_root", lambda: None)
    long = "```html\n" + "<p>x</p>\n" * 15 + "```"
    assert graph._save_offer(long, Context(interface="telegram"))["hub_reply"]["buttons"] == [[("💾 Lưu ra Desktop", "/save desktop")]]
    assert graph._save_offer("```py\nx = 1\n```", Context(interface="telegram")) == {}
    assert graph._save_offer(long, Context(interface="vscode")) == {}


@pytest.mark.parametrize("text, level", [("Tăng lên 100% âm lượng", 100), ("Tăng 100%", 100), ("âm lượng 30%", 30),
                                         ("chỉnh âm lượng về 50%", 50), ("tăng 100% doanh thu", None), ("tăng âm lượng", None)])
def test_volume_to_a_level(text, level):
    assert volume_to(text) == level


def test_set_volume_goes_down_then_up(monkeypatch):
    pressed = []
    monkeypatch.setattr("os.name", "nt")
    assert set_volume(30, press=lambda key, times: pressed.append((key, times)) or "") == "🔊 Âm lượng máy: 30%."
    assert pressed == [("volume_down", 10)] * 5 + [("volume_up", 10), ("volume_up", 5)]


def test_sleep_and_closing_youtube():
    assert action_of("Sleep máy tính dùm tôi") == "sleep"
    why, askable = act.problem("/media close", "Không thấy gì hết", asked="Không thấy gì hết")
    assert askable and why                                   # nobody asked to close: a button asks first
    assert act.problem("/media close", "tắt youtube đi", asked="tắt youtube đi") == ("", False)


def test_where_to_create_by_name(tmp_path, monkeypatch):
    from langchain_core.messages import HumanMessage
    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.types import Command
    import hub.agents.code.graph as code_graph
    monkeypatch.setattr(code_graph, "desktop_dir", lambda: tmp_path)
    monkeypatch.setattr(code_graph, "workspace_roots", lambda: [])
    graph = code_graph.build_code_graph(llm_factory=lambda *_a, **_k: pytest.fail("stop before the model"), checkpointer=MemorySaver())
    config = {"configurable": {"thread_id": "w"}}
    first = graph.invoke({"messages": [HumanMessage("code ứng dụng web về GAF")]}, config)
    assert "ở đâu?" in str(first["__interrupt__"][0].value)
    with pytest.raises(BaseException):        # the place is taken, then the model (failing here) is asked to write the page
        graph.invoke(Command(resume="tạo file ra desktop"), config)
    assert graph.get_state(config).values.get("project_root", "").startswith(str(tmp_path))


def test_a_html_page_without_a_project_is_a_new_one():
    assert detect_new_project("code trang html về các bước tạo ma trận gaf và lý thuyết", []).name.startswith("trang-html")


def test_a_page_goes_to_the_desktop_without_asking(tmp_path, monkeypatch):
    from langchain_core.messages import HumanMessage
    from langgraph.checkpoint.memory import MemorySaver
    import hub.agents.code.graph as code_graph
    monkeypatch.setattr(code_graph, "desktop_dir", lambda: tmp_path)
    graph = code_graph.build_code_graph(llm_factory=lambda *_a, **_k: pytest.fail("stop before the model"), checkpointer=MemorySaver())
    config = {"configurable": {"thread_id": "p"}}
    with pytest.raises(BaseException):
        graph.invoke({"messages": [HumanMessage("viết 1 trang html chủ đề bạn tự chọn")]}, config)
    assert graph.get_state(config).values.get("project_root", "").startswith(str(tmp_path))


def test_files_the_code_agent_already_made_are_pointed_at(tmp_path, monkeypatch):
    from hub.agents.qa.project import add_workspace_root
    from hub.save_file import save
    monkeypatch.setenv("HUB_DATA_DIR", str(tmp_path / "data"))
    made = tmp_path / "Desktop" / "trang-gioi-thieu"
    made.mkdir(parents=True)
    (made / "index.html").write_text("<html></html>", encoding="utf-8")
    add_workspace_root(made)
    told = [{"role": "user", "content": "tạo trang giới thiệu"}, {"role": "assistant", "content": f"✅ Đã tạo {made}"}]
    reply = save("tạo file ra desktop", told)
    assert "đã có sẵn" in reply and str(made / "index.html") in reply and reply.ok
    assert "Chưa thấy" in save("tạo file ra desktop", [{"role": "assistant", "content": "Chào bạn"}])
    assert "Chưa thấy" in save("lưu file vào downloads", told)            # it is not there: nothing false is said


@pytest.mark.parametrize("name, opened", [("don.bat", False), ("chay.py", False), ("x.PS1", False), ("trang.HTML", True), ("ghi.txt", True)])
def test_only_files_to_look_at_are_opened(desk, monkeypatch, name, opened):
    from hub import pc
    seen = []
    monkeypatch.setattr(pc, "enabled", lambda: True)
    monkeypatch.setattr(save_file, "_start", seen.append)
    save_file.save_command(f"desktop {name}", ctx_with("```bat\necho xin chao\n```"))
    reply = save_file.save_command("mở", ctx_with())
    assert bool(seen) is opened and (opened or name.casefold() in reply.casefold() and "Desktop" in reply)
