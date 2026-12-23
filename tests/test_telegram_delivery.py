"""Reminders and results of scheduled runs reach Telegram although the network drops: nothing is lost, nothing is said twice."""
import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

pytest.importorskip("telegram.ext")
from telegram.error import BadRequest, NetworkError, RetryAfter, TimedOut

from hub import background, guard, quick
from hub.interfaces.telegram import bot, delivery
from hub.memory import MemoryStore
from hub.schedules import inbox_for

ME = 42


@pytest.fixture(autouse=True)
def quick_pauses(monkeypatch, tmp_path):
    monkeypatch.setenv("HUB_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(delivery, "PAUSES", (0, 0))


class Bot:
    """Telegram behind a network that fails the next ``errors`` calls."""

    def __init__(self, *errors):
        self.errors, self.sent, self.files = list(errors), [], []

    async def _call(self):
        if self.errors and (error := self.errors.pop(0)):
            raise error

    async def send_message(self, chat_id, text, **_):
        await self._call()
        self.sent.append(text)

    async def send_document(self, chat_id, document, filename):
        await self._call()
        self.files.append(filename)

    async def get_me(self):
        await self._call()


def handlers(tmp_path):
    hub = SimpleNamespace(agent_names=["chat"], ready=lambda *_: True)
    return bot.BotHandlers(hub, MemoryStore(), ME)


def texts(boxed):
    return [row["text"] for row in boxed.take()]


def test_a_short_drop_is_tried_again():
    async def main(*errors):
        there = Bot(*errors)
        await bot._send_to_chat(there, ME, "chào")
        return there.sent
    assert asyncio.run(main(NetworkError("x"), TimedOut())) == ["chào"]
    assert asyncio.run(main(RetryAfter(0))) == ["chào"]
    assert asyncio.run(main(BadRequest("can't parse entities"))) == ["chào"]                # plain text instead, as before
    with pytest.raises(NetworkError):
        asyncio.run(main(*[NetworkError("x")] * 3))
    with pytest.raises(RetryAfter):                                                        # ten minutes: not while others wait
        asyncio.run(main(RetryAfter(600)))


def test_reminders_wait_for_the_network_in_order(tmp_path):
    h = handlers(tmp_path)
    h.outbox.add([background.Event("Nhắc", "uống thuốc"), background.Event("Nhắc", "đón con")])
    assert texts(inbox_for(h.schedules)) == ["uống thuốc", "đón con"]                       # a copy exists before anything is sent
    offline, online = Bot(*[NetworkError("x")] * 3), Bot()
    asyncio.run(h.outbox.flush(lambda e: h.deliver_event(offline, e)))
    assert offline.sent == [] and len(h.outbox.events) == 2
    h.outbox.events[0].made -= timedelta(hours=1)
    asyncio.run(h.outbox.flush(lambda e: h.deliver_event(online, e)))
    assert online.sent[1] == "đón con" and "uống thuốc" in online.sent[0] and "mất mạng" in online.sent[0]
    assert h.outbox.events == [] and texts(inbox_for(h.schedules)) == []                    # no second copy


def test_one_message_telegram_refuses_does_not_block_the_others(tmp_path):
    h = handlers(tmp_path)
    h.outbox.add([background.Event("Nhắc", "một"), background.Event("Nhắc", "hai")])
    there = Bot(BadRequest("chat not found"), BadRequest("chat not found"))
    asyncio.run(h.outbox.flush(lambda e: h.deliver_event(there, e)))
    assert there.sent == ["hai"] and h.outbox.events == []


def test_a_file_that_cannot_be_sent_does_not_repeat_the_text(tmp_path):
    picture = tmp_path / "a.png"
    picture.write_bytes(b"x")
    h = handlers(tmp_path)
    h.outbox.add([background.Event("Báo", quick.Reply("xong", files=[picture]))])
    there = Bot(None, NetworkError("x"))
    for _ in range(2):
        asyncio.run(h.outbox.flush(lambda e: h.deliver_event(there, e)))
    assert there.sent == ["xong"]


def test_every_due_schedule_runs_although_a_result_cannot_be_sent(tmp_path):
    h, now, ran = handlers(tmp_path), datetime.now(), []
    for command in ("/a một", "/b hai", "/c ba"):
        h.schedules.add({"kind": "at", "at": (now + timedelta(seconds=1)).isoformat(timespec="seconds")}, command, ME, ME, now)
    hub = SimpleNamespace(run_scheduled=lambda _u, _c, command: ran.append(command) or f"kết quả {command}")
    there = Bot(*[NetworkError("x")] * 3)
    assert asyncio.run(bot.run_due_schedules(hub, h.schedules, there, ME, now + timedelta(seconds=5), outbox=h.outbox)) == 3
    assert ran == ["/a một", "/b hai", "/c ba"] and len(there.sent) == 2
    asyncio.run(h.outbox.flush(lambda e: h.deliver_event(there, e)))
    assert "kết quả /a một" in there.sent[2] and len(texts(inbox_for(h.schedules))) == 3


def test_a_due_job_waits_a_few_minutes_for_the_network(tmp_path, monkeypatch):
    h, now = handlers(tmp_path), datetime.now()
    assert not asyncio.run(h.wait_for_network(Bot(NetworkError("x"))))                      # nothing is due: no look at all
    h.schedules.add({"kind": "at", "at": (now + timedelta(seconds=1)).isoformat(timespec="seconds")}, "/research tin", ME, ME, now)
    soon = now + timedelta(seconds=30)
    assert asyncio.run(h.wait_for_network(Bot(NetworkError("x")), soon))
    assert not asyncio.run(h.wait_for_network(Bot(), soon))
    assert not asyncio.run(h.wait_for_network(Bot(NetworkError("x")), now + timedelta(minutes=29)))    # soon too old to run at all
    monkeypatch.setattr(bot, "NETWORK_WAIT", 0)
    assert not asyncio.run(h.wait_for_network(Bot(NetworkError("x")), soon))


def test_the_loop_keeps_what_comes_up_while_the_bot_is_locked(tmp_path, monkeypatch):
    h, there, found = handlers(tmp_path), Bot(), [[background.Event("Nhắc", "uống thuốc")]]
    monkeypatch.setattr(background, "TICK", 0.01)
    monkeypatch.setattr(background, "collect", lambda: found.pop() if found else [])
    locked = [True]
    monkeypatch.setattr(guard, "locked", lambda: locked[0])

    async def main():
        loop = asyncio.ensure_future(h.background_loop(SimpleNamespace(bot=there)))
        await asyncio.sleep(0.2)
        assert there.sent == []
        locked[0] = False
        await asyncio.sleep(0.2)
        loop.cancel()
    asyncio.run(main())
    assert there.sent == ["uống thuốc"]


# --------------------------------------------------------------------------- answers, restarts, a locked bot
class Message:
    """The user's message: what the bot answers goes through the same network."""

    def __init__(self, there):
        self.there, self.message_id, self.text, self.voice, self.photos = there, 5, "x", None, []
        self.chat = SimpleNamespace(send_action=self._nothing)

    async def _nothing(self, *_a, **_k):
        pass

    async def reply_text(self, text, **more):
        await self.there._call()
        self.there.sent.append(text)
        self.there.markup = more.get("reply_markup")
        return SimpleNamespace(delete=self._nothing, edit_text=self._nothing)

    async def reply_document(self, document, filename):
        await self.there._call()
        self.there.files.append(filename)


def asked(there):
    message = Message(there)
    return SimpleNamespace(effective_message=message, effective_user=SimpleNamespace(id=ME), effective_chat=SimpleNamespace(id=ME), callback_query=None)


def answering(tmp_path, question=""):
    h = handlers(tmp_path)
    h.hub.waiting_question = lambda *_: question
    h.hub.take_memory_offer = lambda *_: None
    return h


def test_an_answer_that_cannot_be_sent_comes_later_and_the_queue_goes_on(tmp_path):
    h, there, ran = answering(tmp_path), Bot(*[TimedOut()] * 3), []

    async def main():
        async def next_job():
            ran.append("việc sau")
        h.line.add("việc sau", (ME, ME), next_job)
        await h.answer_with_status(asked(there), lambda _progress: "đáp án là 42")
    asyncio.run(main())
    assert ran == ["việc sau"] and there.sent == []
    asyncio.run(h.outbox.flush(lambda e: h.deliver_event(there, e)))
    assert len(there.sent) == 1 and "đáp án là 42" in there.sent[0] and texts(inbox_for(h.schedules)) == []


def test_only_the_missing_parts_and_files_of_an_answer_are_sent_later(tmp_path):
    table = tmp_path / "bang.csv"
    table.write_text("a")
    parts = [letter * 3000 for letter in "abc"]
    h, there = answering(tmp_path), Bot(None, RetryAfter(600))
    asyncio.run(h.send_reply(asked(there), quick.Reply("\n\n".join(parts), files=[table], buttons=[[("Mở", "/x")]])))
    assert len(there.sent) == 1 and "a" * 3000 in there.sent[0] and there.files == []
    asyncio.run(h.outbox.flush(lambda e: h.deliver_event(there, e)))
    assert len(there.sent) == 1                                                             # Telegram asked for ten minutes
    h.outbox.quiet_until = 0
    asyncio.run(h.outbox.flush(lambda e: h.deliver_event(there, e)))
    assert ["a" * 3000 in s for s in there.sent] == [True, False, False] and "c" * 3000 in there.sent[2] and there.files == ["bang.csv"]


def test_a_question_that_comes_late_still_has_its_buttons(tmp_path):
    ask = "Diff:\n+ x\ny = áp dụng, n = huỷ"
    h, seen = answering(tmp_path, ask), []
    there = Bot(*[NetworkError("x")] * 3)
    asyncio.run(h.send_reply(asked(there), ask, h.question_markup(ask)))

    async def send_message(chat_id, text, reply_markup=None, **_):
        seen.append(reply_markup)
    asyncio.run(h.outbox.flush(lambda e: h.deliver_event(SimpleNamespace(send_message=send_message), e)))
    assert seen[0] is not None and "a|" in str(seen[0].to_dict())


def test_what_waits_survives_a_restart(tmp_path):
    first = handlers(tmp_path)
    picture = tmp_path / "a.png"
    picture.write_bytes(b"x")
    made = datetime.now() - timedelta(hours=2)
    first.outbox.add([background.Event("Nhắc", quick.Reply("uống thuốc", files=[picture], buttons=[[("Xong", "/remind xong")]]), 7, made)])
    second, there, seen = handlers(tmp_path), Bot(), []
    [event] = second.outbox.events
    assert (event.chat_id, event.made, event.text.buttons) == (7, made, [[("Xong", "/remind xong")]])
    asyncio.run(second.outbox.flush(lambda e: seen.append(e.title) or second.deliver_event(there, e)))
    assert there.files == ["a.png"] and "uống thuốc" in there.sent[0] and handlers(tmp_path).outbox.events == []
    assert texts(inbox_for(second.schedules)) == [f"uống thuốc\n\n📎 `{picture}`"]                 # still one copy


def test_a_damaged_outbox_does_not_stop_the_bot(tmp_path):
    (tmp_path / "telegram_outbox.json").write_text('[{"title": 3}, "x"', encoding="utf-8")
    assert handlers(tmp_path).outbox.events == []


def test_what_came_up_while_locked_says_so(tmp_path):
    h, there = handlers(tmp_path), Bot()
    h.outbox.add([background.Event("Nhắc", "uống thuốc", made=datetime.now() - timedelta(hours=1))])
    h.outbox.hold("bot đang khoá")
    asyncio.run(h.outbox.flush(lambda e: h.deliver_event(there, e)))
    assert "bot đang khoá" in there.sent[0] and "mất mạng" not in there.sent[0]


def test_schedules_wait_until_the_bot_is_unlocked(tmp_path, monkeypatch):
    h, start, ran = handlers(tmp_path), datetime(2026, 12, 23, 8, 0), []
    h.schedules.add({"kind": "at", "at": "2026-12-23T08:10:00"}, "/research tin", ME, ME, start)
    h.hub.run_scheduled = lambda _u, _c, command: ran.append(command) or "kết quả"
    locked, there = [True], Bot()
    monkeypatch.setattr(guard, "locked", lambda: locked[0])
    asyncio.run(h.look_at_schedules(there, start))
    asyncio.run(h.look_at_schedules(there, start + timedelta(minutes=50)))
    assert ran == []
    locked[0] = False
    asyncio.run(h.look_at_schedules(there, start + timedelta(minutes=55)))                    # 45 minutes late, 30 are allowed
    assert ran == ["/research tin"] and "kết quả" in there.sent[0]


def test_a_missed_schedule_is_reported_once(tmp_path):
    h, start, there = handlers(tmp_path), datetime(2026, 12, 23, 8, 0), Bot()
    h.schedules.add({"kind": "at", "at": "2026-12-23T08:10:00"}, "/research tin", ME, ME, start)
    for minutes in (120, 121):
        asyncio.run(h.look_at_schedules(there, start + timedelta(minutes=minutes)))
    assert len(there.sent) == 1 and "/research tin" in there.sent[0] and "08:10" in there.sent[0]
    assert len(texts(inbox_for(h.schedules))) == 1
