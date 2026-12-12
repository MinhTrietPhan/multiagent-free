"""P4: Python routing before the supervisor LLM, FTS5 recall and Telegram schedules."""
import asyncio
from datetime import datetime

from langchain_core.messages import AIMessage, HumanMessage

from hub.agents.base import AgentSpec
from hub.interfaces.telegram.bot import run_due_schedules
from hub.interfaces.telegram.schedule import (
    ScheduleStore,
    format_schedules,
    parse_schedule_args,
    parse_time,
)
from hub.memory.store import MemoryStore, recall_report, recall_text, wants_recall
from hub.supervisor import keyword_route, make_supervisor

NAMES = ["context", "qa", "search", "code", "research"]


# -- keyword routing ------------------------------------------------------------
def test_keyword_route_clear_cases():
    assert keyword_route("tin tức AI hôm nay", NAMES) == "research"
    assert keyword_route("giá vàng tuần này thế nào", NAMES) == "research"
    assert keyword_route("tin đồn iPhone 18 có thật không?", NAMES) == "research"
    assert keyword_route("sửa lỗi ImportError trong train.py", NAMES) == "code"
    assert keyword_route("thêm hàm validate_email vào utils", NAMES) == "code"
    assert keyword_route("viết test cho class Trainer", NAMES) == "code"
    assert keyword_route("giải thích hàm train_model hoạt động thế nào", NAMES) == "qa"
    assert keyword_route("tại sao import này bị lỗi?", NAMES) == "qa"
    assert keyword_route("tìm hàm load_config", NAMES) == "search"


def test_keyword_route_leaves_ambiguous_or_mixed_requests_to_the_llm():
    assert keyword_route("xin chào", NAMES) is None
    assert keyword_route("hãy echo giúp tôi", ["context", "echo"]) is None
    # research + code in one message: the LLM decides (it can also delegate).
    assert keyword_route("đọc tin tức AI rồi sửa hàm crawl trong news.py", NAMES) is None
    # Only agents that exist can be chosen.
    assert keyword_route("tin tức AI hôm nay", ["context", "qa"]) is None


def test_follow_up_goes_to_the_agent_that_answered_last():
    assert keyword_route("tiếp tục", NAMES, last_agent="code") == "code"
    assert keyword_route("làm tiếp đi.", NAMES, last_agent="research") == "research"
    assert keyword_route("tiếp tục", NAMES, last_agent=None) is None


def _agents():
    def node(state):
        return {"messages": [AIMessage("ok")]}
    return [AgentSpec(name, name, node) for name in NAMES]


def _no_llm(*_args):
    raise AssertionError("routing LLM must not be called")


def test_supervisor_routes_by_keywords_without_llm():
    supervisor = make_supervisor(_agents(), llm_factory=_no_llm)
    out = supervisor({"messages": [HumanMessage("tin tức công nghệ hôm nay")]})
    assert out["next"] == "research" and out["delegated"] == []
    out = supervisor({"messages": [HumanMessage("sửa hàm parse trong cli.py"), ]})
    assert out["next"] == "code"
    history = [HumanMessage("thêm hàm a"), AIMessage("xong", name="code"), HumanMessage("tiếp tục")]
    assert supervisor({"messages": history})["next"] == "code"


def test_supervisor_still_asks_llm_when_rules_do_not_match(monkeypatch):
    calls = []

    class Router:
        def with_structured_output(self, schema):
            class _R:
                def invoke(self, prompt):
                    calls.append(prompt)
                    return schema(agent="qa")
            return _R()

    supervisor = make_supervisor(_agents(), llm_factory=lambda *_: Router())
    assert supervisor({"messages": [HumanMessage("xin chào bạn")]})["next"] == "qa"
    assert len(calls) == 1
    monkeypatch.setenv("HUB_KEYWORD_ROUTER", "false")
    message = {"messages": [HumanMessage("cho tôi điểm tin AI")]}
    supervisor(message)
    assert len(calls) == 2
    monkeypatch.setenv("HUB_KEYWORD_ROUTER", "true")
    assert supervisor(message)["next"] == "research" and len(calls) == 2


# -- recall -----------------------------------------------------------------------
def _store(tmp_path):
    store = MemoryStore(tmp_path / "hub.sqlite3")
    store.save_turn("t1", "Làm sao tối ưu hàm train_model?",
                    "Dùng mixed precision và gradient accumulation cho train_model.", "qa")
    store.save_turn("t2", "tin AI hôm nay", "OpenAI ra mắt model mới", "research")
    return store


def test_history_search_is_accent_insensitive_and_follows_deletes(tmp_path):
    store = _store(tmp_path)
    hits = store.search_history("toi uu train_model")
    assert hits and {hit["thread_id"] for hit in hits} == {"t1"}
    assert store.search_history("train_model", exclude_thread="t1") == []
    with store._connect() as db:
        db.execute("DELETE FROM messages WHERE thread_id=?", ("t1",))
    assert store.search_history("train_model") == []


def test_history_search_like_fallback(tmp_path):
    store = _store(tmp_path)
    store.fts = False
    hits = store.search_history("OpenAI")
    assert hits[0]["thread_id"] == "t2"


def test_existing_history_is_indexed_when_fts_is_added(tmp_path):
    import sqlite3
    path = tmp_path / "old.sqlite3"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, thread_id TEXT NOT NULL, role TEXT NOT NULL, "
                   "content TEXT NOT NULL, agent TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP)")
        db.execute("INSERT INTO messages(thread_id, role, content) VALUES ('old', 'user', 'cấu hình redis cluster')")
    store = MemoryStore(path)
    assert store.search_history("redis")[0]["thread_id"] == "old"


def test_recall_ignores_time_words_and_reports(tmp_path):
    store = _store(tmp_path)
    assert wants_recall("như hôm trước, tối ưu train_model thế nào?")
    assert not wants_recall("giải thích hàm train")
    text = recall_text(store, "hôm trước tối ưu train_model thế nào")
    assert "train_model" in text and "OpenAI" not in text        # "hôm" must not match "hôm nay"
    report = recall_report(store, "train_model")
    assert "0 lần gọi LLM" in report and "t1" in report
    assert "Cách dùng" in recall_report(store, "  ")
    assert "Không tìm thấy" in recall_report(store, "kubernetes")


# -- schedules --------------------------------------------------------------------
def test_parse_schedule_args_and_time():
    assert parse_time("7:05") == "07:05" and parse_time("07h30") == "07:30"
    assert parse_time("24:00") is None and parse_time("abc") is None
    assert parse_schedule_args("") == ("list", None)
    assert parse_schedule_args("list") == ("list", None)
    assert parse_schedule_args("del ab12cd") == ("delete", "ab12cd")
    assert parse_schedule_args("07:30 /research tin AI hôm nay") == ("add", ("07:30", "/research tin AI hôm nay"))
    assert parse_schedule_args("07:30")[0] == "help"


def test_schedule_runs_once_a_day_and_skips_long_missed_slots(tmp_path):
    store = ScheduleStore(tmp_path / "schedules.json")
    morning = datetime(2026, 12, 6, 6, 0)
    item = store.add("07:30", "/research tin AI", chat_id=1, user_id=42, now=morning)
    assert store.due(datetime(2026, 12, 6, 7, 0)) == []
    assert [s.id for s in store.due(datetime(2026, 12, 6, 7, 31))] == [item.id]
    assert store.due(datetime(2026, 12, 6, 7, 45)) == []                    # once per day
    assert store.due(datetime(2026, 12, 7, 15, 0)) == []                    # missed by hours: skip
    assert store.due(datetime(2026, 12, 8, 7, 40))[0].id == item.id          # within catch-up window
    late = store.add("05:00", "tin tức", chat_id=1, user_id=42, now=datetime(2026, 12, 8, 9, 0))
    assert all(s.id != late.id for s in store.due(datetime(2026, 12, 8, 9, 1)))   # first run tomorrow
    assert item.id in format_schedules(store.list())
    assert store.remove(item.id) and not store.remove(item.id)


def test_schedule_limits_and_validation(tmp_path):
    store = ScheduleStore(tmp_path / "s.json")
    for minute in range(10):
        store.add(f"08:{minute:02d}", "tin", 1, 42)
    try:
        store.add("09:00", "tin", 1, 42)
    except ValueError as exc:
        assert "Tối đa" in str(exc)
    else:
        raise AssertionError("limit not enforced")
    try:
        ScheduleStore(tmp_path / "t.json").add("7", "tin", 1, 42)
    except ValueError as exc:
        assert "HH:MM" in str(exc)


def test_scheduler_tick_runs_allowed_user_only_and_sends_result(tmp_path):
    store = ScheduleStore(tmp_path / "s.json")
    before = datetime(2026, 12, 6, 6, 0)
    store.add("07:00", "/research tin AI", chat_id=10, user_id=42, now=before)
    store.add("07:00", "/research hack", chat_id=11, user_id=99, now=before)

    class Hub:
        def __init__(self):
            self.ran = []

        def run_scheduled(self, user_id, chat_id, text):
            self.ran.append((user_id, chat_id, text))
            return "báo cáo"

    class Bot:
        def __init__(self):
            self.sent = []

        async def send_message(self, chat_id, text, **kwargs):
            self.sent.append((chat_id, text))

    hub, bot = Hub(), Bot()
    ran = asyncio.run(run_due_schedules(hub, store, bot, 42, now=datetime(2026, 12, 6, 7, 1)))
    assert ran == 1
    assert hub.ran == [(42, 10, "/research tin AI")]
    assert bot.sent and bot.sent[0][0] == 10 and "báo cáo" in bot.sent[0][1]


def test_qa_sends_matching_past_turns_only_when_asked(tmp_path, monkeypatch):
    from unittest.mock import MagicMock, patch

    from hub.agents.qa.node import qa_node

    monkeypatch.chdir(tmp_path)
    (tmp_path / "pyproject.toml").write_text("[project]\nname='sample'\n", encoding="utf-8")
    (tmp_path / "model.py").write_text("def train_model():\n    return 1\n", encoding="utf-8")
    MemoryStore().save_turn("old", "tối ưu train_model thế nào?", "Bật mixed precision cho train_model.", "qa")
    llm = MagicMock()
    llm.invoke.return_value = MagicMock(content="Như lần trước: bật mixed precision.")

    def sent_for(question):
        with patch("hub.agents.qa.node.get_llm", return_value=llm):
            qa_node({"messages": [HumanMessage(question)]})
        return "\n".join(m.content for m in llm.invoke.call_args[0][0])

    assert "mixed precision" in sent_for("như hôm trước, tối ưu train_model ra sao?")
    assert "PAST CONVERSATION" not in sent_for("train_model dùng để làm gì?")
