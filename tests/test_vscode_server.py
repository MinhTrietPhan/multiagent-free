"""VS Code backend: HubSession events, native-diff data, and the JSON-lines server (clean stdout)."""
import io
import json
import os
import subprocess
import textwrap
import sys
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import MemorySaver

from hub import build_hub
from hub.agents.base import AgentSpec
from hub.agents.code.graph import build_code_graph
from hub.interfaces.vscode.server import Server
from hub.interfaces.vscode.session import HubSession, editor_context, thread_id_for
from hub.memory.store import MemoryStore
from test_code_agent import ADD_ONLY, ADD_SUB, FakeLLM, proposal, write_settings


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / "proj"
    (root / "src").mkdir(parents=True)
    (root / "pyproject.toml").write_text('[project]\nname = "x"\n')
    (root / "src" / "calc.py").write_text(ADD_ONLY)
    monkeypatch.chdir(root)
    monkeypatch.setenv("HUB_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("HUB_WORKSPACE_ROOTS", str(tmp_path))
    return root


def make_session(tmp_path, llm, checkpointer=None):
    def factory(key):
        llm._key = key
        return llm
    spec = AgentSpec("code", "t", build_code_graph(llm_factory=factory, backup_root=tmp_path / "bk"))
    app = build_hub([spec], llm_factory=lambda: (_ for _ in ()).throw(AssertionError("router LLM")),
                    checkpointer=checkpointer or MemorySaver())
    return HubSession(app=app, store=MemoryStore(tmp_path / "hub.sqlite3"))


def collect():
    events = []
    return events, events.append


def test_approval_carries_changes_and_yes_writes(project, tmp_path):
    session = make_session(tmp_path, FakeLLM([proposal(ADD_SUB)]))
    events, emit = collect()
    session.send("c1", "/code thêm hàm sub", emit, root=str(project))
    question = events[-1]
    assert question["type"] == "question" and question["kind"] == "approval"
    change = question["changes"][0]
    assert change["path"] == "src/calc.py" and change["action"] == "modify"
    assert "def sub" in change["new_text"] and change["orig_hash"]
    assert Path(question["root"]) == project.resolve()
    assert "def sub" not in (project / "src" / "calc.py").read_text()       # nothing written before the answer
    assert session.pending("c1")["kind"] == "approval"

    events.clear()
    session.answer("c1", "y", emit)
    assert events[-1]["type"] == "reply" and events[-1]["agent"] == "code"
    assert "def sub" in (project / "src" / "calc.py").read_text()
    assert session.pending("c1") is None
    assert session.history("c1")[0]["content"] == "thêm hàm sub"


def test_no_leaves_file_untouched(project, tmp_path):
    session = make_session(tmp_path, FakeLLM([proposal(ADD_SUB)]))
    events, emit = collect()
    session.send("c1", "/code thêm hàm sub", emit, root=str(project))
    session.answer("c1", "n", emit)
    assert events[-1]["type"] == "reply"
    assert (project / "src" / "calc.py").read_text() == ADD_ONLY


def test_typed_text_answers_a_pending_question(project, tmp_path):
    session = make_session(tmp_path, FakeLLM([proposal(ADD_SUB)]))
    events, emit = collect()
    session.send("c1", "/code thêm hàm sub", emit, root=str(project))
    session.send("c1", "y", emit)
    assert events[-1]["type"] == "reply" and "def sub" in (project / "src" / "calc.py").read_text()


def test_chats_do_not_share_threads(project, tmp_path):
    session = make_session(tmp_path, FakeLLM([proposal(ADD_SUB)]))
    events, emit = collect()
    session.send("a", "/code thêm hàm sub", emit, root=str(project))
    assert session.pending("a") and session.pending("b") is None
    session.answer("b", "y", emit)
    assert events[-1]["type"] == "error" and "def sub" not in (project / "src" / "calc.py").read_text()


def test_pending_question_survives_restart_with_sqlite(project, tmp_path):
    from langgraph.checkpoint.sqlite import SqliteSaver
    import sqlite3
    conn = sqlite3.connect(str(tmp_path / "cp.sqlite3"), check_same_thread=False)
    saver = SqliteSaver(conn)
    saver.setup()
    events, emit = collect()
    make_session(tmp_path, FakeLLM([proposal(ADD_SUB)]), saver).send("c1", "/code thêm hàm sub", emit,
                                                                     root=str(project))
    again = make_session(tmp_path, FakeLLM([proposal(ADD_SUB)]), saver)       # a new process, same database
    question = again.pending("c1")
    assert question["kind"] == "approval" and question["changes"][0]["path"] == "src/calc.py"
    again.answer("c1", "y", emit)
    assert "def sub" in (project / "src" / "calc.py").read_text()


def test_auto_mode_is_refused(project, tmp_path):
    write_settings(tmp_path, approval_mode="auto")
    session = make_session(tmp_path, FakeLLM([proposal(ADD_SUB)]))
    events, emit = collect()
    session.send("c1", "/code thêm hàm sub", emit, root=str(project))
    assert events[-1]["type"] == "error" and "approval_mode" in events[-1]["message"]
    assert (project / "src" / "calc.py").read_text() == ADD_ONLY


def test_editor_context_adds_selection_but_never_secrets(tmp_path):
    root = tmp_path / "p"
    sel = {"text": "x = 1", "start_line": 3, "end_line": 3}
    text = editor_context("giải thích", str(root), str(root / "src" / "a.py"), sel)
    assert "src/a.py" in text and "@src/a.py:L3-3" in text and "x = 1" in text
    secret = editor_context("giải thích", str(root), str(root / ".env"), {"text": "KEY=abc"})
    assert ".env" in secret and "KEY=abc" not in secret
    assert editor_context("hỏi", None, None, None) == "hỏi"


def test_thread_ids_are_sanitised():
    assert thread_id_for("ab-1") == "vscode-ab-1"
    assert thread_id_for("../x y") == "vscode-xy"
    with pytest.raises(ValueError):
        thread_id_for("///")


def test_server_protocol_round_trip(project, tmp_path):
    session = make_session(tmp_path, FakeLLM([proposal(ADD_SUB)]))
    out = io.StringIO()
    requests = [
        {"id": 1, "method": "ping"},
        {"id": 2, "method": "send", "params": {"chat": "c", "text": "/code thêm hàm sub", "root": str(project)}},
        {"id": 3, "method": "answer", "params": {"chat": "c", "text": "y"}},
        {"id": 4, "method": "nope"},
    ]
    Server(out, session).serve([json.dumps(r) for r in requests] + ["not json", ""])
    events = [json.loads(line) for line in out.getvalue().splitlines()]
    assert events[0]["type"] == "ready"
    by_id = {}
    for e in events[1:]:
        by_id.setdefault(e.get("id"), []).append(e["type"])
    assert by_id[1] == ["result", "done"]
    assert by_id[2][-2:] == ["question", "done"] and by_id[3][-2:] == ["reply", "done"]
    assert by_id[4] == ["error", "done"] and by_id[None] == ["error"]


def test_hub_serve_keeps_stdout_for_the_protocol(tmp_path):
    """Real process: a print() anywhere in the hub must not corrupt the JSON stream."""
    env = {**os.environ, "HUB_DATA_DIR": str(tmp_path / "data"), "PYTHONUTF8": "1", "HUB_CHECKPOINT": "memory"}
    script = textwrap.dedent("""
        import os
        from hub.interfaces.vscode import server as s
        orig = s.claim_stdio
        def claim():
            requests, channel = orig()
            print("python noise")
            os.write(1, b"raw noise" + bytes([10]))
            return requests, channel
        s.claim_stdio = claim
        s.main()
    """)
    proc = subprocess.run([sys.executable, "-c", script], input='{"id": 1, "method": "ping"}\n',
                          capture_output=True, text=True, encoding="utf-8", env=env, timeout=120)
    lines = proc.stdout.splitlines()
    assert [json.loads(line)["type"] for line in lines] == ["ready", "result", "done"], proc.stdout + proc.stderr
    assert "python noise" in proc.stderr and "raw noise" in proc.stderr


# ----------------------------------------------------------------------------- commands and attachments
def test_command_list_has_agents_and_commands():
    from hub.interfaces.vscode.commands import command_list, help_text
    items = {c["name"]: c for c in command_list()}
    assert items["code"]["kind"] == "agent" and items["review"]["kind"] == "command"
    assert items["new"].get("client") is True
    assert "/undo" in help_text() and "/qa" in help_text()
    from hub.menu import NAMES
    shown = {c["name"] for c in command_list() if not c.get("hidden")}
    assert shown == NAMES & set(items) and "code" in shown and items["qa"]["hidden"]


def test_local_command_answers_without_graph(project, tmp_path):
    session = make_session(tmp_path, FakeLLM([]))
    events, emit = collect()
    session.send("c1", "/help", emit, root=str(project))
    assert events[-1]["type"] == "reply" and events[-1]["agent"] == "help" and "/review" not in events[-1]["text"]
    session.send("c1", "/help tất cả", emit)
    assert "/review" in events[-1]["text"]
    session.send("c1", "/memory add thích tiếng Việt", emit)
    session.send("c1", "/memory", emit)
    assert "Thích tiếng Việt" in events[-1]["text"]
    session.send("c1", "/khongco", emit)
    assert events[-1]["type"] == "error" and "Gõ `/`" in events[-1]["message"]


def test_attached_text_file_goes_to_the_agent(project, tmp_path):
    llm = FakeLLM([proposal(ADD_SUB)])
    session = make_session(tmp_path, llm)
    note = tmp_path / "spec.md"
    note.write_text("Hàm sub phải trả a - b", encoding="utf-8")
    events, emit = collect()
    session.send("c1", "/code làm theo spec", emit, root=str(project), attachments=[str(note)])
    assert events[-1]["kind"] == "approval"
    assert "Hàm sub phải trả a - b" in str(llm.proposal_prompts[0])
    session.answer("c1", "y", emit)
    assert events[-1]["type"] == "reply" and events[-1]["applied"] is True
    assert "[đính kèm: spec.md]" in session.history("c1")[0]["content"]


def test_rejected_patch_is_not_marked_applied(project, tmp_path):
    session = make_session(tmp_path, FakeLLM([proposal(ADD_SUB)]))
    events, emit = collect()
    session.send("c1", "/code thêm hàm sub", emit, root=str(project))
    session.answer("c1", "n", emit)
    assert events[-1]["type"] == "reply" and events[-1]["applied"] is False


def test_single_document_without_agent_is_answered_directly(project, tmp_path, monkeypatch):
    import hub.documents as docs
    monkeypatch.setattr(docs, "ask_file", lambda path, question="": f"đọc {Path(path).name}: {question}")
    session = make_session(tmp_path, FakeLLM([]))
    note = tmp_path / "notes.txt"
    note.write_text("nội dung", encoding="utf-8")
    events, emit = collect()
    session.send("c1", "tóm tắt", emit, attachments=[str(note)])
    assert events[-1] == {**events[-1], "type": "reply", "agent": "docs", "text": "đọc notes.txt: tóm tắt"}


def test_attachment_text_skips_secrets_and_caps_size(tmp_path):
    from hub.interfaces.vscode import session as ss
    big = tmp_path / "big.txt"
    big.write_text("x" * (ss.MAX_ATTACHMENT_CHARS + 50), encoding="utf-8")
    secret_dir = tmp_path / ".ssh"
    secret_dir.mkdir()
    (secret_dir / "id.txt").write_text("PRIVATE", encoding="utf-8")
    text = ss.attachment_text([big, secret_dir / "id.txt"])
    assert "cắt bớt 50" in text and "PRIVATE" not in text and "bỏ qua" in text


def test_child_processes_do_not_inherit_the_protocol_pipe(tmp_path):
    """A child (git, pytest) must get an empty stdin, never the requests still waiting in the pipe."""
    script = textwrap.dedent("""
        import subprocess, sys
        from hub.interfaces.vscode.server import claim_stdio
        requests, channel = claim_stdio()
        child = subprocess.run([sys.executable, "-c", "import sys; print(repr(sys.stdin.read()))"],
                               capture_output=True, text=True, timeout=20)
        channel.write(child.stdout.strip() + "|" + requests.readline().strip() + chr(10))
        channel.flush()
    """)
    proc = subprocess.Popen([sys.executable, "-c", script], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, encoding="utf-8",
                            env={**os.environ, "PYTHONUTF8": "1"})
    proc.stdin.write("SECRET-REQUEST\n")
    proc.stdin.flush()                     # the pipe stays open, like the extension keeps it
    line = proc.stdout.readline().strip()
    proc.stdin.close()
    proc.wait(timeout=30)
    assert line == "''|SECRET-REQUEST", line + proc.stderr.read()


def test_looks_like_answer():
    from hub.questions import APPROVAL, CHOICE, MENU, TEXT, looks_like_answer
    assert looks_like_answer(CHOICE, "2") and looks_like_answer(CHOICE, "agent hub")
    assert looks_like_answer(CHOICE, r"D:\code\a b c d e f g") and looks_like_answer(CHOICE, "huỷ")
    assert not looks_like_answer(CHOICE, "bạn có thể code ra được 1 dự án không")
    assert looks_like_answer(APPROVAL, "y") and looks_like_answer(APPROVAL, "diff 2")
    assert not looks_like_answer(APPROVAL, "thêm cả hàm nhân nữa được không")
    assert looks_like_answer(MENU, "1") and looks_like_answer(TEXT, "một câu dài bất kỳ " * 5)


def hub_with_a_patch(tmp_path):
    """/code asks for a yes; the chat agent answers, and hands "bí mật" over to /code."""
    from langgraph.types import interrupt
    seen = []

    def code(state):
        answer = interrupt("Sửa a.py\ny = áp dụng, n = huỷ")
        return {"messages": [AIMessage(f"đã {answer}", name="code")]}

    def chat(state):
        seen.append([str(m.content) for m in state["messages"]])
        if "bí mật" in seen[-1][-1]:
            return {"handoff": "code", "handoff_task": ""}
        return {"messages": [AIMessage(f"trả lời: {seen[-1][-1]}", name="chat")]}
    app = build_hub([AgentSpec("chat", "c", chat), AgentSpec("code", "c", code)], checkpointer=MemorySaver())
    return HubSession(app=app, store=MemoryStore(tmp_path / "hub.sqlite3")), seen


def test_a_question_about_something_else_keeps_the_patch(tmp_path):
    session, seen = hub_with_a_patch(tmp_path)
    events, emit = collect()
    session.send("c1", "/code thêm nút", emit)
    assert events[-1]["kind"] == "approval"
    events.clear()
    session.send("c1", "thủ đô nước Pháp là gì vậy bạn", emit)
    kinds = [e["type"] for e in events if e["type"] != "progress"]
    assert kinds == ["reply", "question"], events
    assert "thủ đô" in events[-2]["text"] and events[-1]["again"]
    assert "Sửa a.py" in seen[-1][-2] and "CHƯA áp dụng" in seen[-1][-2]           # it knows what waits
    events.clear()
    session.send("c1", "/code đổi màu nền trang chủ", emit)                       # work: not now, and nothing is lost
    assert [e["type"] for e in events] == ["error", "question"] and events[0]["later"] == "/code đổi màu nền trang chủ"
    events.clear()
    session.send("c1", "cho tôi biết bí mật của dự án này", emit)
    assert [e["type"] for e in events if e["type"] != "progress"] == ["error", "question"]
    events.clear()
    session.answer("c1", "y", emit)
    assert events[-1]["text"] == "đã y" and session.pending("c1") is None
    session.send("c1", "cảm ơn bạn nhiều lắm nhé", emit)
    assert sum("thủ đô nước Pháp là gì vậy bạn" == m for m in seen[-1]) == 1
    assert not [t for t in session.app.checkpointer.storage if ":beside:" in str(t)]


def test_a_new_request_skips_the_pending_project_question(project, tmp_path, monkeypatch):
    other = tmp_path / "other"
    (other / "src").mkdir(parents=True)
    (other / "pyproject.toml").write_text('[project]\nname = "o"\n')
    session = make_session(tmp_path, FakeLLM([proposal(ADD_SUB)]))
    events, emit = collect()
    session.send("c1", "/code thêm hàm sub", emit)                   # no editor root: two projects -> ask
    assert events[-1]["type"] == "question" and events[-1]["kind"] == "choice"
    events.clear()
    session.send("c1", "/code thêm hàm sub vào calc giúp tôi nhé", emit, root=str(project))
    kinds = [e["type"] for e in events if e["type"] != "progress"]
    assert kinds[0] == "dismissed" and events[-1]["kind"] == "approval"
    assert events[-1]["changes"][0]["path"] == "src/calc.py"


def test_a_short_reply_still_answers_the_pending_question(project, tmp_path):
    other = tmp_path / "other"
    (other / "src").mkdir(parents=True)
    (other / "pyproject.toml").write_text('[project]\nname = "o"\n')
    session = make_session(tmp_path, FakeLLM([proposal(ADD_SUB)]))
    events, emit = collect()
    session.send("c1", "/code thêm hàm sub", emit)
    number = next(o["answer"] for o in events[-1]["options"] if o["label"].startswith("proj"))
    session.send("c1", number, emit)
    assert events[-1]["kind"] == "approval" and not any(e["type"] == "dismissed" for e in events)
