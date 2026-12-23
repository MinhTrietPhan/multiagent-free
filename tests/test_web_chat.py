"""The chat window: its conversations (WebSession), the local server and who may use it, and the launcher."""
import http.client
import json
import threading
import time
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import interrupt

from hub import build_hub, cancel, progress
from hub.agents.base import AgentSpec
from hub.interfaces.web import launch
from hub.interfaces.web.server import STATIC, Hub, LocalServer
from hub.interfaces.web.session import WebSession, diff_lines
from hub.memory.store import MemoryStore
from hub.quick import Reply

A, B = "web-aaaa1111", "web-bbbb2222"


@pytest.fixture
def desk(tmp_path, monkeypatch):
    """A session whose Code Agent works until `free` is set and then asks for a yes."""
    root = tmp_path / "work" / "shop"
    root.mkdir(parents=True)
    (root / "pyproject.toml").write_text('[project]\nname = "shop"\n')
    monkeypatch.setenv("HUB_WORKSPACE_ROOTS", str(tmp_path / "work"))

    class Desk:
        free, started, project = threading.Event(), threading.Event(), root

        def __init__(self):
            def code(state):
                self.started.set()
                progress.report("Đang sửa")
                while not self.free.wait(0.02):
                    cancel.check()
                answer = interrupt("CODE AGENT · cần duyệt trước khi sửa\ny = áp dụng")
                return {"messages": [AIMessage(f"đã {answer}", name="code")]}

            def chat(state):
                return {"messages": [AIMessage(f"trả lời: {state['messages'][-1].content}", name="chat")]}
            agents = [AgentSpec("chat", "c", chat), AgentSpec("code", "c", code), AgentSpec("qa", "q", chat)]
            self.store = MemoryStore(tmp_path / "hub.sqlite3")
            self.session = WebSession(build_hub(agents, checkpointer=MemorySaver()), self.store)

        def send(self, chat, text, **more):
            events = []
            self.session.send(chat, text, events.append, **more)
            return [e for e in events if e["type"] != "progress"]

        def work(self, chat=A, text="/code thêm nút xoá"):
            self.events = []
            self.thread = threading.Thread(target=lambda: self.events.extend(self.send(chat, text, root=str(root))))
            self.thread.start()
            assert self.started.wait(10)

        def finish(self):
            self.free.set()
            self.thread.join(10)
            return self.events
    made = Desk()
    made.free.clear()
    made.started.clear()
    yield made
    made.free.set()


# --------------------------------------------------------------------------- conversations
def test_conversations_are_listed_with_their_project_and_can_be_deleted(desk):
    desk.send(A, "chào bạn nhé")
    desk.send(B, "/qa dự án này làm gì", root=str(desk.project))
    got = desk.session.chats()
    assert [(c["id"], c["title"], c["label"]) for c in got["chats"]] == [(B, "/qa dự án này làm gì", "shop"), (A, "chào bạn nhé", "")]
    assert [p["label"] for p in got["projects"]] == ["shop"]
    shown = desk.session.open_chat(B)
    assert [m["role"] for m in shown["history"]] == ["user", "assistant"] and shown["project"]["label"] == "shop" and shown["question"] is None
    desk.session.delete_chat(A)
    assert [c["id"] for c in desk.session.chats()["chats"]] == [B] and desk.store.load_history(A) == []
    for wrong in ("telegram-1", "web-../x", "", "web-a"):
        with pytest.raises(ValueError):
            desk.session.open_chat(wrong)


def test_other_questions_are_answered_while_code_works_and_other_work_goes_in_line(desk):
    desk.work()
    said = desk.send(A, "thủ đô nước Pháp là gì")
    assert said[0]["text"].startswith("trả lời: thủ đô") and said[0]["beside"]
    assert "đang làm «thêm nút xoá»" in desk.send(B, "xong chưa")[0]["text"]
    assert desk.session.open_chat(A)["running"]["label"] == "thêm nút xoá" and desk.session.open_chat(B)["running"] is None
    queued = desk.send(B, "/code đổi màu")
    assert [e["type"] for e in queued] == ["queued"] and queued[0]["code"]                 # the page sends it again later
    with pytest.raises(ValueError):
        desk.session.delete_chat(A)
    question = desk.finish()[-1]
    assert question["kind"] == "approval" and question["answers"] == [("Áp dụng", "y"), ("Huỷ", "n")]
    assert desk.session.open_chat(A)["question"]["kind"] == "approval" and desk.session.open_chat(A)["asked"] == "thêm nút xoá"


def test_a_patch_can_be_answered_after_the_program_was_closed(desk):
    desk.work()
    desk.finish()
    again = WebSession(desk.session.app, desk.store)
    shown = again.open_chat(A)
    assert shown["question"]["kind"] == "approval" and shown["history"] == [] and shown["asked"] == "/code thêm nút xoá"
    events = []
    again.answer(A, "y", events.append)
    assert events[-1]["text"] == "đã y" and desk.store.load_history(A)[0]["content"] == "/code thêm nút xoá"


def test_a_command_that_moves_to_another_conversation_tells_the_page(desk):
    desk.send(A, "chào bạn nhé")
    move, reply = desk.send(A, "/project shop")
    assert move["type"] == "goto" and move["to"] != A and move["project"]["label"] == "shop"
    assert reply["chat"] == move["to"] and "shop" in reply["text"] and reply["buttons"]
    assert desk.session.open_chat(move["to"])["project"]["label"] == "shop"


def test_answers_made_by_code_stay_in_the_conversation_with_files_and_buttons(desk, tmp_path, monkeypatch):
    picture = tmp_path / "chụp.png"
    picture.write_bytes(b"png")
    monkeypatch.setattr("hub.quick.natural", lambda text, ctx: Reply("đây", files=[picture], buttons=[[("Lại", "/screen")]]))
    said = desk.send(A, "chụp màn hình")[0]
    assert said["files"] == [{"path": str(picture), "name": "chụp.png", "kind": "image"}] and said["buttons"] == [[("Lại", "/screen")]]
    assert str(picture) in desk.session.files and [m["content"] for m in desk.store.load_history(A)] == ["chụp màn hình", "đây"]


def test_undo_shows_what_it_undoes_with_a_button_to_agree(desk):
    shown = desk.session._shown("Lần sửa 20261223-020418-904813\nGõ /undo yes 20261223-020418-904813 để hoàn tác.")
    assert shown["text"] == "Lần sửa 20261223-020418-904813"
    assert shown["buttons"] == [[("Hoàn tác lần sửa này", "/undo yes 20261223-020418-904813")]]
    assert desk.session._shown("Đã hoàn tác 1 file.")["buttons"] == []


def test_projects_are_chosen_from_folders(desk, tmp_path):
    inside = desk.session.folders(str(desk.project.parent))
    assert [(f["name"], f["project"]) for f in inside["folders"]] == [("shop", True)]
    assert any(p["label"] == "shop" for p in desk.session.folders()["projects"])
    new = tmp_path / "elsewhere" / "blog"
    new.mkdir(parents=True)
    (new / "package.json").write_text("{}")
    assert desk.session.choose(str(new))["note"] and not desk.session.choose(str(new))["note"]        # allowed by choosing it
    for bad in (str(Path(tmp_path.anchor)), str(tmp_path / "none")):
        with pytest.raises(ValueError):
            desk.session.choose(bad)


def test_a_whole_drive_is_refused_even_when_it_holds_one_project(desk, monkeypatch):
    from hub import projects
    drive, allowed = desk.project.parent, []
    monkeypatch.setattr(projects, "too_broad", lambda p: "quá rộng" if p == drive.resolve() else "")
    monkeypatch.setattr(projects, "add_workspace_root", allowed.append)
    with pytest.raises(ValueError, match="quá rộng"):
        desk.session.choose(str(drive))
    assert not allowed and projects.settle(desk.project.resolve()) == (desk.project.resolve(), [])


def test_uploads_keep_apart_and_only_they_can_be_attached(desk, tmp_path):
    first, second = (desk.session.save_upload("../../ghi chú.txt", b"x") for _ in "ab")
    assert first["path"] != second["path"] and Path(first["path"]).parent == desk.session.uploads()
    secret = tmp_path / "secret.txt"
    secret.write_text("mật khẩu nhà", encoding="utf-8")
    said = desk.send(A, "/qa file này nói gì", attachments=[str(secret), first["path"]])
    assert "ghi chú.txt" in said[-1]["text"] and "mật khẩu nhà" not in said[-1]["text"]


def test_diff_lines_leave_out_the_file_names_and_cap():
    got = diff_lines("--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+b\n" + " c\n" * 2000)
    assert got["diff"][:3] == ["@@ -1 +1 @@", "-a", "+b"] and got["more"] == 503


# --------------------------------------------------------------------------- the server
@pytest.fixture
def server(desk):
    local = LocalServer(Hub(desk.session))
    threading.Thread(target=local.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    yield local
    local.closing.set()
    local.shutdown()
    local.server_close()


def ask(server, method, path, body=None, **headers):
    link = http.client.HTTPConnection("127.0.0.1", server.port, timeout=10)
    known = {"Cookie": f"hub{server.port}={server.token}", "X-Agent-Hub": "1"}
    link.request(method, path, body, {k: v for k, v in {**known, **{k.replace("_", "-"): v for k, v in headers.items()}}.items() if v})
    reply = link.getresponse()
    data = reply.read()
    link.close()
    return reply, data


def test_only_the_window_that_knows_the_token_gets_in(server):
    assert server.server_address[0] == "127.0.0.1"
    reply, _ = ask(server, "GET", f"/?k={server.token}", Cookie="")
    cookie = reply.getheader("Set-Cookie")
    assert reply.status == 302 and reply.getheader("Location") == "/" and "HttpOnly" in cookie and "SameSite=Strict" in cookie
    assert ask(server, "GET", "/?k=wrong", Cookie="")[0].status == 403
    for path in ("/", "/app.js", "/events", "/file?path=x"):
        assert ask(server, "GET", path, Cookie="")[0].status == 403
    page, body = ask(server, "GET", "/")
    assert page.status == 200 and b"composer" in body and "default-src 'none'" in page.getheader("Content-Security-Policy")
    assert ask(server, "GET", "/", Host="evil.example")[0].status == 403                        # DNS rebinding
    assert ask(server, "POST", "/api/chats", "{}")[0].status == 200
    for refused in ({"Cookie": ""}, {"X_Agent_Hub": ""}, {"Origin": "http://evil.example"}, {"Host": "evil.example"}):
        assert ask(server, "POST", "/api/chats", "{}", **refused)[0].status == 403


def test_files_only_when_an_answer_showed_them(server, desk, tmp_path):
    from urllib.parse import quote
    picture, other = tmp_path / "ảnh.png", tmp_path / "khác.png"
    picture.write_bytes(b"png")
    other.write_bytes(b"no")
    desk.session.show([picture])
    reply, data = ask(server, "GET", f"/file?path={quote(str(picture))}")
    assert reply.status == 200 and data == b"png" and reply.getheader("Content-Type") == "image/png"
    assert ask(server, "GET", f"/file?path={quote(str(other))}")[0].status == 404
    assert ask(server, "GET", "/../session.py")[0].status == 404


def test_messages_come_back_as_events(server):
    link = http.client.HTTPConnection("127.0.0.1", server.port, timeout=10)
    link.request("GET", "/events?window=w1", headers={"Cookie": f"hub{server.port}={server.token}"})
    events = link.getresponse()
    assert ask(server, "POST", "/api/send", json.dumps({"chat": A, "id": "1", "text": "chào bạn nhé"}))[0].status == 200
    got = []
    while not got or got[-1]["type"] != "done":
        line = events.readline().decode()
        if line.startswith("data: "):
            got.append(json.loads(line[6:]))
    assert {(e["chat"], e["id"]) for e in got} == {(A, "1")} and any(e["type"] == "reply" and "chào bạn nhé" in e["text"] for e in got)
    assert ask(server, "POST", "/api/send", json.dumps({"chat": "nope", "text": "x"}))[0].status == 400
    assert ask(server, "POST", "/api/visit", json.dumps({"url": "file:///C:/x"}))[0].status == 400
    assert ask(server, "POST", "/bye?window=w1", "", X_Agent_Hub="")[0].status == 200 and not len(server.hub.listeners)
    link.close()


def test_the_server_ends_when_the_window_is_closed_but_not_while_an_agent_works(server, desk):
    ended = threading.Thread(target=server.end_when_closed, kwargs={"gone": 0.2, "first": 60})
    box = server.hub.listeners.add("w")
    ended.start()
    time.sleep(0.8)
    assert ended.is_alive()                                                          # a window is open
    desk.work()
    server.hub.listeners.drop("w", box)
    time.sleep(1)
    assert ended.is_alive()                                                          # an agent works
    desk.finish()
    ended.join(5)
    assert not ended.is_alive()


def test_every_file_of_the_page_is_there_and_nothing_comes_from_elsewhere(server):
    import re
    page = (STATIC / "index.html").read_text(encoding="utf-8")
    for path in re.findall(r'(?:src|href)="(/[^"]+)"', page):
        assert ask(server, "GET", path)[0].status == 200, path
    script = (STATIC / "app.js").read_text(encoding="utf-8")
    assert "http" not in re.sub(r"https\?", "", page + script).replace("http-equiv", "") and "style=" not in page + script and "onclick=" not in page
    for name in set(re.findall(r'\$\("([\w-]+)"\)', script)):
        assert f'id="{name}"' in page, name


def _contrast(one: str, two: str) -> float:
    def light(colour):
        parts = [int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        return sum(w * (c / 12.92 if c <= .03928 else ((c + .055) / 1.055) ** 2.4) for w, c in zip((.2126, .7152, .0722), parts))
    a, b = sorted((light(one), light(two)), reverse=True)
    return (a + .05) / (b + .05)


@pytest.mark.parametrize("theme", [":root {", ':root[data-theme="dark"] {'])
def test_every_text_colour_can_be_read_on_what_is_behind_it(theme):
    """WCAG AA, in both themes: 4.5 for text, 3 for the border of a box to write in."""
    import re
    css = (STATIC / "app.css").read_text(encoding="utf-8")
    at = dict(re.findall(r"--([\w-]+): (#[0-9a-f]{6})", css[css.index(theme):].split("}")[0]))
    behind = {"ink": "page side raised soft accent-soft add del code bad-soft", "dim": "page side raised soft accent-soft", "faint": "page side raised soft code add del",
              "accent": "page side raised soft accent-soft", "wait": "page side accent-soft", "bad": "raised", "accent-ink": "accent", "add-ink": "add raised", "del-ink": "del raised",
              **dict.fromkeys(("key", "str", "num", "com", "fn"), "code add del")}
    low = [(text, back, round(_contrast(at[text], at[back]), 2)) for text, backs in behind.items() for back in backs.split() if _contrast(at[text], at[back]) < 4.5]
    assert not low and _contrast(at["edge"], at["page"]) >= 3


# --------------------------------------------------------------------------- opening the window
def test_a_new_start_runs_new_code_unless_an_agent_still_works(monkeypatch, capsys):
    place, _log = launch._paths()
    shown, started = [], []

    class Child:
        code = None

        def poll(self):
            return self.code

    def start():
        started.append(1)
        place.write_text(json.dumps({"port": 2, "token": f"new{len(started)}", "pid": 1}))
        return Child()
    place.write_text(json.dumps({"port": 1, "token": "old", "pid": 1}))
    monkeypatch.setattr(launch, "_ask_to_leave", lambda server: False)
    assert launch.launch(shown.append, start) == 0 and shown == ["http://127.0.0.1:1/?k=old"] and not started       # still working
    monkeypatch.setattr(launch, "_ask_to_leave", lambda server: True)
    assert launch.launch(shown.append, start) == 0 and shown[-1] == "http://127.0.0.1:2/?k=new1"
    monkeypatch.setattr(launch, "_ask_to_leave", lambda server: None)

    def broken():
        launch._paths()[1].write_text("ModuleNotFoundError: gì đó", encoding="utf-8")
        child = Child()
        child.code = 1
        return child
    assert launch.launch(shown.append, broken) == 1 and "ModuleNotFoundError" in capsys.readouterr().err


def test_leaving(server):
    old = {"port": server.port, "token": server.token}
    box = server.hub.listeners.add("w")
    assert launch._ask_to_leave(old) is False
    server.hub.listeners.drop("w", box)
    assert launch._ask_to_leave({**old, "token": "wrong"}) is None and not server.closing.is_set()
    assert launch._ask_to_leave(old) is True and server.closing.wait(5)            # it answers first, then ends


def test_the_window_has_its_own_profile_and_no_extensions(monkeypatch):
    monkeypatch.setattr(launch, "browser", lambda: "edge.exe")
    calls = []
    launch.open_window("http://127.0.0.1:1/?k=x", lambda args, **_: calls.append(args))
    assert calls[0][:2] == ["edge.exe", "--app=http://127.0.0.1:1/?k=x"] and "--disable-extensions" in calls[0]
    assert any(a.startswith("--user-data-dir=") and a.endswith("web-window") for a in calls[0])
