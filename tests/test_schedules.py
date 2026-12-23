"""/schedule in plain words: parsing, next runs, claiming between processes, delivery to Telegram and VS Code."""
import asyncio
import io
import json
from datetime import datetime

import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import MemorySaver

from hub import build_hub
from hub.agents.base import AgentSpec
from hub.memory.store import MemoryStore
from hub.schedules import (Inbox, ScheduleStore, WhenError, describe, inbox_for, next_run, parse_when, run_due,
                           schedule_reply, send_telegram, split_when)

SAT = datetime(2026, 12, 12, 16, 30)          # a Saturday afternoon


@pytest.mark.parametrize("text, described, nxt, command", [
    ("07:30 /research tin AI", "mỗi ngày lúc 07:30", datetime(2026, 12, 13, 7, 30), "/research tin AI"),
    ("mỗi thứ 2 lúc 8h /research tin AI tuần này", "mỗi thứ 2 lúc 08:00", datetime(2026, 12, 14, 8, 0),
     "/research tin AI tuần này"),
    ("ngày thường 17h30: tóm tắt việc hôm nay", "ngày thường (thứ 2–6) lúc 17:30", datetime(2026, 12, 14, 17, 30),
     "tóm tắt việc hôm nay"),
    ("t2-t6 8 giờ 30 /qa việc hôm nay", "ngày thường (thứ 2–6) lúc 08:30", datetime(2026, 12, 14, 8, 30),
     "/qa việc hôm nay"),
    ("thứ 2 đến thứ 6 lúc 9 giờ tối /code dọn log", "ngày thường (thứ 2–6) lúc 21:00",
     datetime(2026, 12, 14, 21, 0), "/code dọn log"),
    ("cuối tuần 10h /research phim", "cuối tuần lúc 10:00", datetime(2026, 12, 13, 10, 0), "/research phim"),
    ("chủ nhật 9 rưỡi sáng: dọn dẹp", "mỗi chủ nhật lúc 09:30", datetime(2026, 12, 13, 9, 30), "dọn dẹp"),
    ("thứ 2, thứ 4 9h /qa a", "mỗi thứ 2, thứ 4 lúc 09:00", datetime(2026, 12, 14, 9, 0), "/qa a"),
    ("mỗi 2 tiếng /run test", "mỗi 2 tiếng", datetime(2026, 12, 12, 18, 30), "/run test"),
    ("mỗi 30 phút kiểm tra web", "mỗi 30 phút", datetime(2026, 12, 12, 17, 0), "kiểm tra web"),
    ("mỗi giờ /run test", "cron `0 * * * *`", datetime(2026, 12, 12, 17, 0), "/run test"),
    ("ngày 1 hằng tháng 9h /git status", "ngày 1 hằng tháng lúc 09:00", datetime(2027, 1, 1, 9, 0), "/git status"),
    ("mùng 15 mỗi tháng 8h trả tiền nhà", "ngày 15 hằng tháng lúc 08:00", datetime(2026, 12, 15, 8, 0),
     "trả tiền nhà"),
    ("ngày mai 7h nhắc tôi nộp báo cáo", "một lần lúc 07:00 ngày 13/12/2026", datetime(2026, 12, 13, 7, 0),
     "nhắc tôi nộp báo cáo"),
    ("25/12 9h chúc giáng sinh", "một lần lúc 09:00 ngày 25/12/2026", datetime(2026, 12, 25, 9, 0),
     "chúc giáng sinh"),
    ("0 8 * * 1-5 | /research tin công nghệ", "cron `0 8 * * 1-5`", datetime(2026, 12, 14, 8, 0),
     "/research tin công nghệ"),
    ("mỗi sáng 7h tóm tắt tin AI", "mỗi ngày lúc 07:00", datetime(2026, 12, 13, 7, 0), "tóm tắt tin AI"),
    ("mỗi tối 21h tổng kết", "mỗi ngày lúc 21:00", datetime(2026, 12, 12, 21, 0), "tổng kết"),
    ("mỗi ngày 7h cho tôi: tin tức", "mỗi ngày lúc 07:00", datetime(2026, 12, 13, 7, 0), "tin tức"),
    ("moi ngay 8h tom tat tin", "mỗi ngày lúc 08:00", datetime(2026, 12, 13, 8, 0), "tom tat tin"),
    ("every monday at 9am /research AI news", "mỗi thứ 2 lúc 09:00", datetime(2026, 12, 14, 9, 0),
     "/research AI news"),
    ("8pm daily /research x", "mỗi ngày lúc 20:00", datetime(2026, 12, 12, 20, 0), "/research x"),
])
def test_plain_words_become_a_schedule(text, described, nxt, command):
    rule, cmd = split_when(text, SAT)
    assert (describe(rule), next_run(rule, SAT), cmd) == (described, nxt, command)


@pytest.mark.parametrize("text, hint", [
    ("mỗi 2 phút /run test", "tối thiểu"),
    ("mỗi ngày tóm tắt tin", "Thiếu giờ"),
    ("7 tin", "HH:MM"),
    ("hôm nay thứ 2 8h x", "Một lần"),
    ("70 8 * * * /x", "Cron"),
])
def test_unclear_times_explain_what_to_write(text, hint):
    with pytest.raises(WhenError, match=hint):
        split_when(text, SAT)


def test_cron_weekdays_and_both_day_fields():
    assert next_run(parse_when("0 8 * * 0"), SAT) == datetime(2026, 12, 13, 8, 0)          # 0 = Sunday
    assert next_run(parse_when("*/15 9-10 * * *"), SAT) == datetime(2026, 12, 13, 9, 0)
    # day-of-month OR weekday when both are set (classic cron)
    assert next_run(parse_when("0 9 20 * 1"), SAT) == datetime(2026, 12, 14, 9, 0)


def test_a_one_off_runs_once_and_disappears(tmp_path):
    store = ScheduleStore(tmp_path / "schedules.json")
    item = store.add("hôm nay 17h", "/qa nhắc việc", now=SAT)
    assert [s.id for s in store.due(datetime(2026, 12, 12, 17, 1))] == [item.id]
    assert store.list() == []
    with pytest.raises(ValueError, match="đã qua"):
        store.add("hôm nay 8h", "/qa muộn rồi", now=SAT)


def test_interval_keeps_going_without_a_backlog(tmp_path):
    store = ScheduleStore(tmp_path / "schedules.json")
    store.add("mỗi 30 phút", "/run test", now=SAT)                    # next 17:00
    assert len(store.due(datetime(2026, 12, 12, 17, 0))) == 1
    assert store.list()[0].next_run == "2026-12-12T17:30"
    assert store.due(datetime(2026, 12, 12, 23, 0)) == []              # missed for hours: skipped, not 12 runs
    assert store.list()[0].next_run == "2026-12-12T23:30"


def test_old_daily_entries_still_run(tmp_path):
    path = tmp_path / "schedules.json"
    path.write_text(json.dumps([{"id": "old1", "time": "07:30", "command": "/research tin", "chat_id": 5,
                                 "user_id": 42, "last_run": "2026-12-12"}]), encoding="utf-8")
    store = ScheduleStore(path)
    item = store.list()[0]
    assert item.when == "mỗi ngày lúc 07:30"
    assert [s.id for s in store.due(datetime(2026, 12, 13, 7, 31), users={42})] == ["old1"]
    saved = json.loads(path.read_text(encoding="utf-8"))[0]
    assert saved["rule"]["kind"] == "times" and "time" not in saved


def test_jobs_of_other_users_are_left_alone(tmp_path):
    store = ScheduleStore(tmp_path / "schedules.json")
    mine = store.add("8h", "/qa a", chat_id=1, user_id=42, now=SAT)
    other = store.add("8h", "/qa b", chat_id=2, user_id=99, now=SAT)
    assert [s.id for s in store.due(datetime(2026, 12, 13, 8, 1), users={42, 0})] == [mine.id]
    assert {s.id: s.next_run for s in store.list()}[other.id] == "2026-12-13T08:00"


def test_a_stale_lock_from_a_crashed_process_is_ignored(tmp_path):
    import os
    import time
    store = ScheduleStore(tmp_path / "schedules.json")
    lock = tmp_path / "schedules.lock"
    lock.write_text("")
    old = time.time() - 120
    os.utime(lock, (old, old))
    assert store.add("8h", "/qa a", now=SAT)
    assert not lock.exists()


def test_run_due_fills_the_vscode_inbox_and_sends_telegram(tmp_path, monkeypatch):
    monkeypatch.setenv("HUB_TELEGRAM_BOT_TOKEN", "123:abc")
    monkeypatch.setenv("HUB_TELEGRAM_ALLOWED_USER_ID", "42")
    store = ScheduleStore(tmp_path / "schedules.json")
    store.add("8h", "/qa tóm tắt", now=SAT)                             # made in the CLI / VS Code: user 0
    sent = []
    ran = run_due(lambda command, item: f"xong: {command}", now=datetime(2026, 12, 13, 8, 0), store=store,
                  telegram=lambda chat, text: sent.append((chat, text)))
    assert ran == 1
    assert sent[0][0] == 0 and "xong: /qa tóm tắt" in sent[0][1]
    items = inbox_for(store).take()
    assert items[0]["text"] == "xong: /qa tóm tắt" and "mỗi ngày lúc 08:00" in items[0]["title"]
    assert inbox_for(store).take() == []                                # shown once


def test_send_telegram_uses_the_bot_api_and_the_allowed_chat(monkeypatch):
    posts = []
    monkeypatch.delenv("HUB_TELEGRAM_BOT_TOKEN", raising=False)
    assert send_telegram(0, "x", post=lambda url, payload: posts.append(payload)) is False
    monkeypatch.setenv("HUB_TELEGRAM_BOT_TOKEN", "123:abc")
    monkeypatch.setenv("HUB_TELEGRAM_ALLOWED_USER_ID", "42")
    assert send_telegram(0, "a" * 5000, post=lambda url, payload: posts.append((url, payload)))
    assert [p[1]["chat_id"] for p in posts] == [42, 42] and posts[0][0].endswith("/bot123:abc/sendMessage")


def test_schedule_command_text(tmp_path, monkeypatch):
    monkeypatch.delenv("HUB_TELEGRAM_BOT_TOKEN", raising=False)
    store = ScheduleStore(tmp_path / "schedules.json")
    reply = schedule_reply("mỗi thứ 2 lúc 8h /research tin AI", store, now=SAT)
    assert "Đã lên lịch" in reply and "mỗi thứ 2 lúc 08:00" in reply and "08:00 thứ 2 14/12" in reply
    assert "VS Code" in reply
    listed = schedule_reply("list", store)
    item_id = store.list()[0].id
    assert item_id in listed and "/research tin AI" in listed
    assert "Thiếu giờ" in schedule_reply("mỗi ngày tóm tắt", store) and "Cách dùng" in schedule_reply("help", store)
    assert schedule_reply(f"del {item_id}", store) == "Đã xoá lịch."


def _echo_app():
    spec = AgentSpec("chat", "chat", lambda state: {"messages": [AIMessage("báo cáo sáng", name="chat")]})
    return build_hub([spec], llm_factory=lambda: (_ for _ in ()).throw(AssertionError("router LLM")),
                     checkpointer=MemorySaver())


def test_vscode_backend_runs_due_jobs_and_hands_results_to_the_panel(tmp_path, monkeypatch):
    from hub.interfaces.vscode.server import Server
    from hub.interfaces.vscode.session import HubSession
    monkeypatch.setenv("HUB_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("HUB_TELEGRAM_BOT_TOKEN", raising=False)
    store = MemoryStore(tmp_path / "data" / "hub.sqlite3")
    session = HubSession(app=_echo_app(), store=store)
    jobs = ScheduleStore(store.directory / "schedules.json")
    jobs.add("8h", "/chat tóm tắt", now=SAT)
    out = io.StringIO()
    server = Server(out, session)
    assert server.run_schedules(now=datetime(2026, 12, 13, 8, 0)) == 1
    assert out.getvalue() == ""                                         # nothing written to the protocol channel
    server.handle({"id": 3, "method": "schedules.inbox", "params": {"chat": "c1"}})
    result = json.loads(out.getvalue().splitlines()[0])
    assert result["items"][0]["text"] == "báo cáo sáng"
    assert session.history("c1")[-1]["content"] == "báo cáo sáng"       # kept in the chat history


def test_telegram_tick_runs_local_jobs_and_keeps_a_copy_for_vscode(tmp_path):
    from hub.interfaces.telegram.bot import run_due_schedules
    store = ScheduleStore(tmp_path / "schedules.json")
    store.add("8h", "/qa tin", now=SAT)                                  # user 0: made in the CLI

    class Hub:
        def run_scheduled(self, user_id, chat_id, text):
            return f"kết quả {user_id}/{chat_id}"

    class Bot:
        sent = []

        async def send_message(self, chat_id, text, **kwargs):
            self.sent.append((chat_id, text))

    ran = asyncio.run(run_due_schedules(Hub(), store, Bot(), 42, now=datetime(2026, 12, 13, 8, 0)))
    assert ran == 1 and Bot.sent[0][0] == 42 and "kết quả 42/42" in Bot.sent[0][1]
    assert Inbox(tmp_path / "schedule_inbox.json").take()[0]["text"] == "kết quả 42/42"


# --------------------------------------------------------------------------- missed runs, a damaged file
def test_a_missed_single_run_is_told_a_missed_daily_one_is_not(tmp_path):
    store, sent = ScheduleStore(tmp_path / "s.json"), []
    store.add({"kind": "at", "at": "2026-12-12T17:00:00"}, "/research giá vàng", 5, 0, SAT)
    store.add("mỗi ngày 17h", "/research tin", 5, 0, SAT)
    ran = run_due(lambda command, _item: command, now=datetime(2026, 12, 12, 19, 0), store=store,
                  telegram=lambda chat, text, **_: sent.append(text), users={0})
    assert ran == 0 and len(sent) == 1 and "/research giá vàng" in sent[0] and "17:00" in sent[0]
    assert len(inbox_for(store).take()) == 1 and [i.command for i in store.list()] == ["/research tin"]


def test_a_damaged_file_is_kept_and_reported_not_overwritten(tmp_path):
    path = tmp_path / "s.json"
    path.write_text('[{"id": "abc123", "command": "/research tin"', encoding="utf-8")
    store = ScheduleStore(path)
    assert store.list() == [] and path.exists()                                     # looking changes nothing
    answer = schedule_reply("8h /research tin", store, now=SAT)
    [kept] = tmp_path.glob("s.hong-*.json")
    assert kept.name in answer and "abc123" in kept.read_text(encoding="utf-8")
    assert "Đã lên lịch" in schedule_reply("8h /research tin", store, now=SAT)       # and it goes on
    assert len(store.list()) == 1 and len(list(tmp_path.glob("s.hong-*.json"))) == 1


def test_a_file_that_cannot_be_read_now_is_not_replaced(tmp_path, monkeypatch):
    from pathlib import Path
    store = ScheduleStore(tmp_path / "s.json")
    store.add("mỗi ngày 17h", "/research tin", now=SAT)
    real = Path.read_text

    def held(self, *args, **kwargs):
        if self.name == "s.json":
            raise PermissionError("in use")
        return real(self, *args, **kwargs)
    monkeypatch.setattr(Path, "read_text", held)
    with pytest.raises(OSError):
        store.add("mỗi ngày 18h", "/research khác", now=SAT)
    monkeypatch.setattr(Path, "read_text", real)
    assert [i.command for i in store.list()] == ["/research tin"]
