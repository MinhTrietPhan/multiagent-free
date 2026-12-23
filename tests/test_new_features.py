"""Tests for the "must-have" features: progress/spinner, durable checkpoints, /undo, /doctor,
/review, link summaries, documents, Telegram status. Fake LLMs only, no network."""
import asyncio
import io
import json
import os
import shutil
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.types import Command

from hub import build_hub, checkpoint, progress
from hub.agents.base import AgentSpec
from hub.agents.code.graph import build_code_graph
from hub.agents.code.tools import MANIFEST
from hub.agents.code.undo import list_backups, undo_command
from hub.agents.research.link import find_url, summarize_link
from hub.checkpoint import compact_thread, delete_thread, has_state, make_checkpointer, pending_interrupt
from hub.cli import Spinner, call_with_progress, invoke_with_progress, parse_doc_args
from hub.documents import (DocumentError, answer_document, check_name, extract_text, select_passages)
from hub.doctor import check_env_files, check_model, run_doctor
from hub.interfaces.telegram.bot import (TelegramHub, TelegramSessionStore, clear_uploads, latest_upload,
                                         safe_upload_name, uploads_dir)
from hub.interfaces.telegram.status import ProgressRelay, run_with_status
from hub.memory import MemoryStore
from hub.model_router import ModelRouter, UsageTracker
from hub.review import collect_diff, run_review
from hub.supervisor import keyword_route

ADD_ONLY = "def add(a, b):\n    return a + b\n"
ADD_SUB = {"path": "src/calc.py", "action": "modify", "old_str": ADD_ONLY,
           "new_str": ADD_ONLY + "\n\ndef sub(a, b):\n    return a - b\n"}
CREATE_NEW = {"path": "src/new.py", "action": "create", "content": "Z = 1\n"}
HAS_GIT = shutil.which("git") is not None


class FakeCodeLLM:
    """Code-agent stand-in: answers every structured call from fixed data; counts proposal calls."""

    def __init__(self, *proposals):
        self.proposals = list(proposals)
        self.calls = 0

    def with_structured_output(self, schema):
        outer = self

        class _Runnable:
            def invoke(self, prompt):
                if schema.__name__ in {"Explore", "Review"}:
                    return schema()
                outer.calls += 1
                edits = outer.proposals[min(outer.calls - 1, len(outer.proposals) - 1)]
                return schema(analysis="phân tích", plan=["thực hiện"], risks=[], edits=edits)
        return _Runnable()


class FakeTextLLM:
    def __init__(self, answer="Trả lời giả.", error=None):
        self.answer, self.error = answer, error
        self.prompts, self.keys = [], []

    def __call__(self, key=None):          # used as llm_factory(key)
        self.keys.append(key)
        return self

    def invoke(self, prompt):
        self.prompts.append(prompt)
        if self.error:
            raise self.error
        return SimpleNamespace(content=self.answer)


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / "proj"
    (root / "src").mkdir(parents=True)
    (root / "pyproject.toml").write_text('[project]\nname = "x"\n')
    (root / "src" / "calc.py").write_text(ADD_ONLY)
    monkeypatch.chdir(root)
    return root


def code_app(llm, tmp_path, saver=None):
    spec = AgentSpec("code", "test code agent",
                     build_code_graph(llm_factory=lambda key: llm, backup_root=tmp_path / "bk"))
    no_router = lambda: (_ for _ in ()).throw(AssertionError("supervisor LLM called"))  # noqa: E731
    return build_hub([spec], llm_factory=no_router, checkpointer=saver)


def cfg(thread="t"):
    return {"configurable": {"thread_id": thread}}


def fresh_saver(path, monkeypatch):
    """A new SqliteSaver on the same file, as after a process restart."""
    monkeypatch.setattr(checkpoint, "_SAVERS", {})
    return make_checkpointer(path)


def apply_via_agent(llm, tmp_path, request="thêm hàm sub và file new"):
    app = code_app(llm, tmp_path)
    result = app.invoke({"messages": [HumanMessage(request)], "forced": "code"}, cfg())
    assert "__interrupt__" in result
    return app.invoke(Command(resume="y"), cfg())


# ----------------------------------------------------------------------------- progress + spinner
def test_progress_combines_step_and_gateway_detail():
    seen = []
    with progress.listening(seen.append):
        progress.report("Tìm: tin AI (vòng 1)")
        progress.detail("chờ Gemini (gemini-x)")
        progress.report("Tóm tắt…")                     # a new step clears the old detail
        assert progress.current() == "Tóm tắt…"
    progress.report("không ai nghe")
    assert seen == ["Tìm: tin AI (vòng 1)", "Tìm: tin AI (vòng 1) · chờ Gemini (gemini-x)", "Tóm tắt…"]
    assert progress.current() == ""


def test_progress_listener_errors_never_reach_the_agent():
    def broken(_text):
        raise RuntimeError("display failed")
    with progress.listening(broken):
        progress.report("bước 1")                       # must not raise


def test_gateway_reports_which_model_it_waits_for():
    class Model:
        model = "gemini-x"

        def invoke(self, data, **kwargs):
            return AIMessage(content="ok")

    seen = []
    with progress.listening(seen.append):
        progress.report("Trả lời")
        ModelRouter([Model()], tracker=UsageTracker()).invoke("xin chào")
    assert any(text.startswith("Trả lời · chờ Gemini") and "gemini-x" in text for text in seen)


def test_spinner_prints_each_new_step_once_without_a_terminal():
    stream = io.StringIO()
    spinner = Spinner(stream=stream, enabled=True)

    class App:
        def invoke(self, payload, config):
            progress.report("Đọc code…")
            progress.report("Đọc code…")
            progress.report("Đề xuất patch…")
            return {"ok": payload}

    assert invoke_with_progress(App(), "x", {}, spinner=spinner) == {"ok": "x"}
    assert stream.getvalue() == "  … Đọc code…\n  … Đề xuất patch…\n"
    assert not spinner.running
    progress.report("sau lượt")                         # listener removed after the turn
    assert "sau lượt" not in stream.getvalue()


def test_spinner_can_be_switched_off(monkeypatch):
    monkeypatch.setenv("HUB_SPINNER", "false")
    stream = io.StringIO()
    assert call_with_progress(lambda: (progress.report("bước"), 7)[1], spinner=Spinner(stream=stream)) == 7
    assert stream.getvalue() == ""


def test_spinner_clears_its_line_on_a_terminal():
    class Tty(io.StringIO):
        def isatty(self):
            return True

    stream = Tty()
    with Spinner(stream=stream, enabled=True, interval=0.01) as spinner:
        spinner.update("Tải trang 1/4")
        time.sleep(0.3)
    out = stream.getvalue()
    assert "Đang trả lời…" in out and "Tải trang 1/4" in out
    assert out.endswith("\r")                           # the line is blanked before anything else prints


# ----------------------------------------------------------------------------- durable checkpoints
def test_pending_patch_approval_survives_a_restart(project, tmp_path, monkeypatch):
    db = tmp_path / "cp.sqlite3"
    llm = FakeCodeLLM([ADD_SUB])
    first = code_app(llm, tmp_path, make_checkpointer(db))
    result = first.invoke({"messages": [HumanMessage("thêm hàm sub vào src/calc.py")], "forced": "code"}, cfg())
    assert "__interrupt__" in result
    compact_thread(first.checkpointer, "t")             # compaction must keep the pending question
    first.checkpointer.conn.close()

    second = code_app(llm, tmp_path, fresh_saver(db, monkeypatch))
    assert "cần duyệt" in (pending_interrupt(second, cfg()) or "")
    assert has_state(second, cfg())
    final = second.invoke(Command(resume="y"), cfg())
    assert "def sub" in (project / "src" / "calc.py").read_text()
    assert "Đã sửa: src/calc.py" in final["messages"][-1].content
    assert llm.calls == 1                               # the resume did not ask Gemini again
    assert pending_interrupt(second, cfg()) is None

    compact_thread(second.checkpointer, "t")
    rows = second.checkpointer.conn.execute(
        "SELECT checkpoint_ns, COUNT(*) FROM checkpoints WHERE thread_id='t' GROUP BY checkpoint_ns").fetchall()
    assert rows and all(count == 1 for _, count in rows)
    assert has_state(second, cfg())                     # the compacted thread is still usable
    delete_thread(second.checkpointer, "t")
    assert not has_state(second, cfg())
    second.checkpointer.conn.close()


def test_memory_checkpoint_mode(monkeypatch):
    from langgraph.checkpoint.memory import MemorySaver
    monkeypatch.setenv("HUB_CHECKPOINT", "memory")
    assert isinstance(make_checkpointer(), MemorySaver)
    monkeypatch.setenv("HUB_CHECKPOINT", "sqlite")
    assert type(make_checkpointer()).__name__ == "SqliteSaver"


def test_telegram_answer_after_bot_restart(project, tmp_path, monkeypatch):
    db = tmp_path / "cp.sqlite3"
    llm = FakeCodeLLM([ADD_SUB])
    store = MemoryStore()
    sessions = TelegramSessionStore(store.directory)
    bot = TelegramHub(code_app(llm, tmp_path, make_checkpointer(db)), store, sessions)
    asked = bot.run_message(1, 1, "/code thêm hàm sub vào src/calc.py")
    assert "cần duyệt" in asked and "Trả lời tin nhắn này" in asked
    assert "cần duyệt" in (bot.waiting_question(1, 1) or "")
    bot.app.checkpointer.conn.close()

    restarted = TelegramHub(code_app(llm, tmp_path, fresh_saver(db, monkeypatch)), store, sessions)
    reply = restarted.run_message(1, 1, "y")
    assert "Đã sửa: src/calc.py" in reply and "def sub" in (project / "src" / "calc.py").read_text()
    assert restarted.waiting_question(1, 1) is None
    history = store.load_history(sessions.get_thread("1:1"))
    assert [item["role"] for item in history] == ["user", "assistant"]     # saved once, not replayed twice
    restarted.app.checkpointer.conn.close()


# ----------------------------------------------------------------------------- /undo
def test_undo_restores_modified_and_removes_created_files(project, tmp_path):
    apply_via_agent(FakeCodeLLM([ADD_SUB, CREATE_NEW]), tmp_path)
    assert (project / "src" / "new.py").exists() and "def sub" in (project / "src" / "calc.py").read_text()
    base = tmp_path / "bk"
    [backup] = list_backups(project, base)
    assert backup.note.startswith("thêm hàm sub") and {c["action"] for c in backup.changes} == {"modify", "create"}

    preview = undo_command("", project, base)
    assert f"/undo yes {backup.id}" in preview and "src/new.py: tạo mới → sẽ xoá" in preview
    assert "def sub" in (project / "src" / "calc.py").read_text()          # a preview changes nothing

    done = undo_command(f"yes {backup.id}", project, base)
    assert done.startswith(f"Đã hoàn tác lần sửa {backup.id}")
    assert (project / "src" / "calc.py").read_text() == ADD_ONLY
    assert not (project / "src" / "new.py").exists()
    assert (backup.path / ".hub-before-undo" / "src" / "calc.py").is_file()  # the undo itself is reversible
    assert "đã được hoàn tác" in undo_command(f"yes {backup.id}", project, base)
    assert "Không có lần sửa nào" in undo_command("", project, base)


def test_undo_refuses_to_overwrite_a_later_manual_edit(project, tmp_path):
    apply_via_agent(FakeCodeLLM([ADD_SUB]), tmp_path)
    base = tmp_path / "bk"
    [backup] = list_backups(project, base)
    calc = project / "src" / "calc.py"
    calc.write_text(calc.read_text(encoding="utf-8") + "\n# sửa tay\n", encoding="utf-8")
    refused = undo_command(f"yes {backup.id}", project, base)
    assert "xung đột" in refused and "src/calc.py" in refused and "# sửa tay" in calc.read_text(encoding="utf-8")
    assert "Đã hoàn tác" in undo_command(f"force {backup.id}", project, base)
    assert calc.read_text() == ADD_ONLY


def test_undo_list_filters_by_project_and_handles_old_backups(tmp_path, monkeypatch):
    base = tmp_path / "bk"
    for name, root in (("20260101-000000-000001", tmp_path / "a"), ("20260102-000000-000001", tmp_path / "b")):
        (base / name).mkdir(parents=True)
        (base / name / MANIFEST).write_text(json.dumps(
            {"root": str(root), "note": f"việc của {root.name}", "changes": [{"path": "x.py", "action": "create"}]}),
            encoding="utf-8")
    old = base / "20251231-000000-000001"
    (old / "src").mkdir(parents=True)
    (old / "src" / "legacy.py").write_text("x = 1\n")                     # pre-manifest backup: a bare copy

    only_a = undo_command("list", tmp_path / "a", base)
    assert "việc của a" in only_a and "việc của b" not in only_a
    everything = undo_command("list", None, base)
    assert "việc của b" in everything and "cũ, không có manifest" in everything
    assert "trước khi có manifest" in undo_command(f"yes {old.name}", None, base)
    assert "Không tìm thấy" in undo_command("nope", None, base)


# ----------------------------------------------------------------------------- /doctor
def test_doctor_reports_missing_key_and_never_prints_the_value(monkeypatch):
    for name in ("GOOGLE_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    assert check_model()[0][0] == "❌"
    secret = "fake-" + "doctor-key-0123456789abcdef"
    monkeypatch.setenv("GOOGLE_API_KEY", secret)
    monkeypatch.setenv("HUB_TELEGRAM_BOT_TOKEN", "123456:" + "telegram-token-value")
    assert check_model()[0][0] == "✅"
    report = run_doctor()
    assert "Kết luận:" in report and "API key Gemini: đã đặt" in report
    assert secret not in report and "telegram-token-value" not in report


@pytest.mark.skipif(not HAS_GIT, reason="git not installed")
def test_doctor_flags_a_tracked_env_file(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / ".env").write_text("GOOGLE_API_KEY=x\n")
    monkeypatch.chdir(repo)
    assert not any(status == "❌" for status, text in check_env_files() if str(repo.resolve()) in text)
    subprocess.run(["git", "-C", str(repo), "add", "-f", ".env"], check=True)   # -f: even if globally ignored
    assert any(status == "❌" and "ĐANG bị git theo dõi" in text and str(repo.resolve()) in text
               for status, text in check_env_files())


# ----------------------------------------------------------------------------- /review
def git_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    return path


@pytest.mark.skipif(not HAS_GIT, reason="git not installed")
def test_review_sends_the_diff_but_never_secret_or_private_files(tmp_path, monkeypatch):
    repo = git_repo(tmp_path / "repo")
    monkeypatch.chdir(repo)
    (repo / "app.py").write_text("def total(items):\n    return sum(items)\n")
    subprocess.run(["git", "-C", str(repo), "add", "app.py"], check=True)    # staged, no commit needed
    (repo / "new_module.py").write_text("VALUE = 42\n")                         # untracked
    (repo / ".env").write_text("GOOGLE_API_KEY=super-secret-value\n")
    (repo / ".hubignore").write_text("private/**\n")
    (repo / "private").mkdir()
    (repo / "private" / "notes.txt").write_text("customer list: secret-customer\n")
    llm = FakeTextLLM("## Lỗi\nKhông thấy vấn đề")

    report = run_review("", repo, llm_factory=llm)
    assert len(llm.prompts) == 1 and llm.keys == ["review"]
    prompt = llm.prompts[0]
    assert "def total" in prompt and "VALUE = 42" in prompt
    assert "super-secret-value" not in prompt and "secret-customer" not in prompt
    assert report.startswith("## 🔍 Review · repo · ")
    assert "private/notes.txt: riêng tư" in report   # (.env may also be hidden by a global gitignore)


@pytest.mark.skipif(not HAS_GIT, reason="git not installed")
def test_review_budget_keeps_small_files_next_to_a_huge_one(tmp_path, monkeypatch):
    repo = git_repo(tmp_path / "repo")
    monkeypatch.chdir(repo)
    (repo / "big.py").write_text("".join(f"line_{i} = {i}\n" for i in range(3000)))
    (repo / "small.py").write_text("def risky():\n    return eval(input())\n")
    diff, files, skipped, (added, _) = collect_diff(repo, max_chars=6000)
    assert "small.py" in files and "big.py (cắt bớt)" in files
    assert "eval(input())" in diff and len(diff) <= 6000 + 200 and added > 0


@pytest.mark.skipif(not HAS_GIT, reason="git not installed")
def test_review_explains_non_git_and_clean_projects(tmp_path, monkeypatch):
    plain = tmp_path / "plain"
    plain.mkdir()
    monkeypatch.chdir(tmp_path)
    llm = FakeTextLLM()
    assert "không phải git repository" in run_review(str(plain), None, llm_factory=llm)
    clean = git_repo(tmp_path / "clean")
    assert "Không có thay đổi nào" in run_review(str(clean), None, llm_factory=llm)
    assert "Chưa có project đang chọn" in run_review("", None, llm_factory=llm)
    assert llm.prompts == []


# ----------------------------------------------------------------------------- link summaries
ARTICLE = ("OpenAI công bố mô hình mới vào ngày 5/12. " + "Mô hình xử lý văn bản và hình ảnh nhanh hơn. " * 8
           + "Giá API giảm 50% so với phiên bản trước. " + "Các nhà phát triển có thể dùng thử ngay hôm nay. " * 4)


def test_link_summary_one_call_and_the_url_is_not_sent():
    llm = FakeTextLLM("**Mô hình mới**\n- Giá API giảm 50%")
    seen = []
    with progress.listening(seen.append):
        report = summarize_link("giá API giảm bao nhiêu? https://example.com/tin/ai?id=1.",
                                fetcher=lambda url: (ARTICLE, "https://example.com/tin/ai?id=1", "2026-12-05T08:00"),
                                llm_factory=llm, enabled=True, validator=lambda url: url)
    assert len(llm.prompts) == 1 and llm.keys == ["research"]
    assert "example.com" in llm.prompts[0] and "https://example.com" not in llm.prompts[0]
    assert "giá API giảm bao nhiêu?" in llm.prompts[0]
    assert report.startswith("## 🔗 example.com") and "2026-12-05" in report and "Giá API giảm 50%" in report
    assert report.rstrip().endswith("https://example.com/tin/ai?id=1")
    assert any(step.startswith("Tải trang example.com") for step in seen) and "Tóm tắt trang…" in seen


def test_link_summary_falls_back_to_sentences_and_blocks_local_addresses():
    llm = FakeTextLLM(error=RuntimeError("quota"))
    report = summarize_link("https://example.com/a", fetcher=lambda url: (ARTICLE, url, None),
                            llm_factory=llm, enabled=True, validator=lambda url: url)
    assert "LLM lỗi" in report and "OpenAI công bố mô hình mới" in report

    def never_fetch(url):
        raise AssertionError("local address must not be fetched")
    blocked = summarize_link("đọc http://127.0.0.1:8000/admin", fetcher=never_fetch, llm_factory=llm, enabled=True)
    assert blocked.startswith("Không mở link này")
    assert find_url("xem (https://vnexpress.net/a-1.html), nhé") == "https://vnexpress.net/a-1.html"


def test_messages_with_a_link_route_to_research():
    names = ["qa", "search", "context", "research", "code"]
    assert keyword_route("tóm tắt giúp https://example.com/bai-viet", names) == "research"


# ----------------------------------------------------------------------------- documents
def tiny_pdf(text: str) -> bytes:
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode("latin-1")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets)
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def test_text_documents_and_refused_names(tmp_path):
    note = tmp_path / "ghi-chu.md"
    note.write_bytes("# Kế hoạch\r\n\r\nHọp lúc 9h.".encode("utf-8"))
    assert extract_text(note) == "# Kế hoạch\n\nHọp lúc 9h."
    for name in (".env", "id_rsa", "credentials.json", "prod.pem"):
        with pytest.raises(DocumentError, match="bí mật"):
            check_name(name)
    with pytest.raises(DocumentError, match="Chưa hỗ trợ"):
        check_name("anh.png")
    hidden = tmp_path / ".ssh" / "notes.txt"
    hidden.parent.mkdir()
    hidden.write_text("host config")
    with pytest.raises(DocumentError, match="thư mục bí mật"):
        extract_text(hidden)
    binary = tmp_path / "data.txt"
    binary.write_bytes(b"\x00\x01\x02")
    with pytest.raises(DocumentError, match="nhị phân"):
        extract_text(binary)


def test_pdf_and_docx_are_extracted(tmp_path):
    pytest.importorskip("pypdf")
    pdf = tmp_path / "hop-dong.pdf"
    pdf.write_bytes(tiny_pdf("Thanh toan trong 30 ngay"))
    text = extract_text(pdf)
    assert text.startswith("[Trang 1]") and "Thanh toan trong 30 ngay" in text

    docx = pytest.importorskip("docx")
    document = docx.Document()
    document.add_paragraph("Báo cáo quý 3")
    table = document.add_table(rows=1, cols=2)
    table.cell(0, 0).text, table.cell(0, 1).text = "Doanh thu", "12 tỷ"
    path = tmp_path / "bao-cao.docx"
    document.save(path)
    text = extract_text(path)
    assert "Báo cáo quý 3" in text and "Doanh thu | 12 tỷ" in text


def test_select_passages_keeps_the_opening_and_the_matching_part():
    filler = [f"Đoạn {i}: nội dung chung chung về dự án, lịch họp và nhân sự. " * 4 for i in range(60)]
    filler[45] = "Điều khoản thanh toán: hạn thanh toán là 45 ngày kể từ ngày nhận hoá đơn."
    text = "Hợp đồng dịch vụ phần mềm\n\n" + "\n\n".join(filler)
    picked = select_passages(text, "hạn thanh toán bao lâu?", budget=3000)
    assert picked.startswith("Hợp đồng dịch vụ phần mềm") and "45 ngày" in picked
    assert "[…]" in picked and len(picked) <= 3000 + 100
    assert select_passages("ngắn", "gì", budget=3000) == "ngắn"


def test_answer_document_calls_the_llm_once_with_the_question():
    llm = FakeTextLLM("Hạn thanh toán là 45 ngày.")
    reply = answer_document("hop-dong.pdf", "Hợp đồng.\n\nHạn thanh toán 45 ngày.", "hạn thanh toán?", llm_factory=llm)
    assert llm.keys == ["docs"] and len(llm.prompts) == 1
    assert "hạn thanh toán?" in llm.prompts[0] and "Hạn thanh toán 45 ngày." in llm.prompts[0]
    assert reply.startswith("## 📄 hop-dong.pdf") and "45 ngày" in reply
    answer_document("a.txt", "nội dung", "", llm_factory=llm)
    assert "Tóm tắt tài liệu này" in llm.prompts[-1]    # no question -> summary


def test_cli_doc_arguments():
    assert parse_doc_args("") == ("", "")
    assert parse_doc_args("a.pdf | thời hạn?") == ("a.pdf", "thời hạn?")
    assert parse_doc_args('"D:/Tài liệu/x.docx" tóm tắt') == ("D:/Tài liệu/x.docx", "tóm tắt")
    assert parse_doc_args("ghi-chu.md câu hỏi dài") == ("ghi-chu.md", "câu hỏi dài")


def test_telegram_upload_helpers(tmp_path):
    store = MemoryStore()
    assert safe_upload_name("../../evil.pdf") == "evil.pdf"
    assert safe_upload_name('bad:na*me?.docx') == "bad_na_me_.docx"
    assert safe_upload_name("") == "document"
    folder = uploads_dir(store, 42)
    folder.mkdir(parents=True)
    assert latest_upload(store, 7) is None
    for index in range(7):
        path = folder / f"f{index}.txt"
        path.write_text(str(index))
        stamp = 1_700_000_000 + index
        os.utime(path, (stamp, stamp))
    assert latest_upload(store, 42).name == "f6.txt"
    assert clear_uploads(store, 42, keep=5) == 2 and sorted(p.name for p in folder.iterdir())[0] == "f2.txt"
    assert clear_uploads(store, 42) == 5 and latest_upload(store, 42) is None


# ----------------------------------------------------------------------------- Telegram status message
def test_progress_relay_throttles_edits():
    now = [0.0]
    relay = ProgressRelay(min_interval=2.5, refresh=15, clock=lambda: now[0])
    assert relay.text() == "⏳ Đang xử lý… · 0s"
    assert relay.due() is None                          # nothing new, too early
    now[0] = 3
    relay.update("Tìm: tin AI (vòng 1)")
    assert relay.due() == "⏳ Tìm: tin AI (vòng 1) · 3s"
    now[0] = 4
    relay.update("Đọc trang 1/4")
    assert relay.due() is None                          # at most one edit per 2.5 s
    now[0] = 6
    assert relay.due() == "⏳ Đọc trang 1/4 · 6s"
    now[0] = 12
    assert relay.due() is None                          # same step: no edit until the refresh interval
    now[0] = 21.5
    assert relay.due() == "⏳ Đọc trang 1/4 · 21s"


class FakeStatus:
    def __init__(self, log):
        self.log = log

    async def edit_text(self, text, **kwargs):
        self.log.append(("edit", text))

    async def delete(self):
        self.log.append(("delete", None))


class FakeMessage:
    def __init__(self):
        self.log = []
        log = self.log

        class Chat:
            async def send_action(self, action):
                log.append(("action", action))
        self.chat = Chat()

    async def reply_text(self, text, **kwargs):
        self.log.append(("status", text))
        return FakeStatus(self.log)


def test_run_with_status_edits_then_deletes_the_status_message(monkeypatch):
    from hub.interfaces.telegram import status
    monkeypatch.setattr(status, "SHOW_AFTER", 0.05)
    message = FakeMessage()

    def work(on_progress):
        time.sleep(0.3)
        on_progress("Đọc trang 1/4")
        time.sleep(0.3)
        return "câu trả lời"

    relay = ProgressRelay(min_interval=0.05, refresh=60)
    assert asyncio.run(run_with_status(message, work, relay=relay, interval=0.05)) == "câu trả lời"
    kinds = [kind for kind, _ in message.log]
    assert kinds[:2] == ["action", "status"] and message.log[1][1] == "⏳ Đang xử lý… · 0s"          # "typing…" at once
    assert ("action", "typing") in message.log
    assert any(kind == "edit" and "Đọc trang 1/4" in text for kind, text in message.log)
    assert kinds[-1] == "delete"


def test_work_that_is_done_at_once_gets_no_status_message():
    message = FakeMessage()
    assert asyncio.run(run_with_status(message, lambda _p: "xong")) == "xong" and message.log == []


def test_run_with_status_cleans_up_when_the_work_fails(monkeypatch):
    from hub.interfaces.telegram import status
    monkeypatch.setattr(status, "SHOW_AFTER", 0.05)
    message = FakeMessage()

    def work(on_progress):
        time.sleep(0.4)
        raise ValueError("boom")

    with pytest.raises(ValueError):
        asyncio.run(run_with_status(message, work, interval=0.05))
    assert message.log[-1] == ("delete", None)          # no orphan status message
