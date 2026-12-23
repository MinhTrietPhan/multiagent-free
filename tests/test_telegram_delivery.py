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
