"""The real bot (`main()`: handlers, processor, queue) against a pretend Telegram server: no network, no model."""
import asyncio
import json
import threading
import time

import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import interrupt

from hub import cancel, progress
from hub.agents.base import AgentSpec
from hub.graph import build_hub

pytest.importorskip("telegram.ext")
ME = 77


class Telegram:
    """What the bot sent, and a way to write to it."""

    def __init__(self):
        self.calls, self.ids, self.app = [], 100, None
        self.free, self.code = threading.Event(), []

    async def request(self, _self, url, method, request_data=None, **_):
        name = url.rsplit("/", 1)[-1]
        data = dict(request_data.parameters) if request_data else {}
        self.calls.append((name, data))
        user = {"id": 1, "is_bot": True, "first_name": "hub", "username": "hub_bot"}
        result = user if name == "getMe" else True
        if name in {"sendMessage", "editMessageText", "editMessageReplyMarkup"}:
            self.ids += 1
            result = {"message_id": self.ids, "date": 0, "chat": {"id": ME, "type": "private"}, "text": str(data.get("text", ""))}
        return 200, json.dumps({"ok": True, "result": result}).encode()

    async def put(self, body):
        from telegram import Update
        self.ids += 1
        await self.app.update_queue.put(Update.de_json({"update_id": self.ids, **body}, self.app.bot))
        return self.ids

    def _message(self, text):
        entity = [{"type": "bot_command", "offset": 0, "length": len(text.split()[0])}] if text.startswith("/") else []
        return {"message_id": self.ids + 1, "date": int(time.time()), "chat": {"id": ME, "type": "private"},
                "from": {"id": ME, "is_bot": False, "first_name": "t"}, "text": text, "entities": entity}

    async def say(self, text):
        return await self.put({"message": self._message(text)})

    async def press(self, data):
        await self.put({"callback_query": {"id": "1", "from": {"id": ME, "is_bot": False, "first_name": "t"}, "chat_instance": "1",
                                           "data": data, "message": self._message("nút")}})

    def sent(self):
        return [d for n, d in self.calls if n in {"sendMessage", "editMessageText"} and not str(d.get("text")).startswith("⏳ Đang xử lý")]

    async def wait(self, words, seconds=8):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if found := next((d for d in self.sent() if words in str(d["text"])), None):
                return found
            await asyncio.sleep(0.03)
        raise AssertionError(f"không thấy «{words}» trong {[d['text'] for d in self.sent()]}")

    def buttons(self, message):
        markup = message["reply_markup"]
        markup = json.loads(markup) if isinstance(markup, str) else markup
        return {b["text"]: b["callback_data"] for row in markup["inline_keyboard"] for b in row}


@pytest.fixture
def live(monkeypatch, tmp_path):
    from telegram.ext import Application
    from telegram.request import HTTPXRequest

    from hub import guard
    from hub.agents.code import hints
    from hub.interfaces.telegram import bot, service, status
    tele = Telegram()

    def code(state):
        asked = str(state["messages"][-1].content)
        tele.code.append(asked)
        hints.start_run()
        progress.report("Chạy test")
        while not tele.free.wait(0.03):
            cancel.check()
        tele.hints = hints.take_hints()
        hints.end_run()
        if "hỏi" in asked and interrupt("Áp dụng patch? (y/n)") != "y":
            return {"messages": [AIMessage("Đã huỷ", name="code")]}
        return {"messages": [AIMessage(f"xong: {asked}", name="code")]}

    def chat(state):
        return {"messages": [AIMessage(f"trả lời: {state['messages'][-1].content}", name="chat")]}
    monkeypatch.setenv("HUB_TELEGRAM_BOT_TOKEN", "1:test")
    monkeypatch.setenv("HUB_TELEGRAM_ALLOWED_USER_ID", str(ME))
    monkeypatch.setattr(HTTPXRequest, "do_request", lambda self, *a, **k: tele.request(self, *a, **k))
    monkeypatch.setattr(bot, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setattr(service, "hold_bot_lock", lambda: None)
    monkeypatch.setattr(service, "quiet_logs", lambda _token: None)
    monkeypatch.setattr(bot, "has_mcp_servers", lambda: False)
    monkeypatch.setattr(bot, "build_hub", lambda: build_hub([AgentSpec("chat", "c", chat), AgentSpec("code", "c", code)], checkpointer=MemorySaver()))
    monkeypatch.setattr(guard, "hint", lambda: "")
    monkeypatch.setattr(status, "EDIT_INTERVAL", 0.05)
    monkeypatch.setattr(status.run_with_status, "__kwdefaults__", {"relay": None, "interval": 0.05})

    def play(scenario):
        def run_polling(app, **_):
            async def main():
                tele.app = app
                async with app:
                    await app.start()
                    try:
                        await asyncio.wait_for(scenario(tele), 40)
                    finally:
                        tele.free.set()
                        await app.stop()
            asyncio.run(main())
        monkeypatch.setattr(Application, "run_polling", run_polling)
        bot.main()
        return tele
    return play


def test_chat_goes_on_while_code_works_and_the_next_work_waits(live):
    async def scenario(tele):
        first = await tele.say("/code thêm nút xoá")
        await tele.say("thủ đô nước Pháp là gì")
        began = time.monotonic()
        await tele.wait("trả lời: thủ đô nước Pháp là gì")
        assert time.monotonic() - began < 5 and tele.code == ["thêm nút xoá"]
        await tele.say("/code đổi màu nền")
        await tele.say("/code thêm nhạc")
        await tele.wait("Đã xếp hàng «đổi màu nền»")
        second = await tele.wait("Đã xếp hàng «thêm nhạc», sau 1 việc khác")
        await tele.say("xong chưa")
        await tele.wait("Đang xếp hàng: «đổi màu nền», «thêm nhạc»")
        await tele.press(tele.buttons(second)["✖ Bỏ việc này"])
        await tele.wait("Đã bỏ «thêm nhạc»")
        assert tele.code == ["thêm nút xoá"]
        tele.free.set()
        done = await tele.wait("xong: thêm nút xoá")
        assert str(first) in str(done.get("reply_parameters"))          # quotes what it answers: other messages stand in between
        await tele.wait("xong: đổi màu nền")
        assert tele.code == ["thêm nút xoá", "đổi màu nền"]
    live(scenario)


def test_a_queued_message_can_join_the_running_work(live):
    async def scenario(tele):
        await tele.say("/code thêm nút xoá")
        await tele.say("/code nút màu đỏ")
        queued = await tele.wait("Đã xếp hàng «nút màu đỏ»")
        await tele.press(tele.buttons(queued)["💡 Đưa luôn vào việc đang làm"])
        await tele.wait("Đã gửi gợi ý")
        tele.free.set()
        await tele.wait("xong: thêm nút xoá")
        await asyncio.sleep(0.3)
        assert tele.hints == ["nút màu đỏ"] and tele.code == ["thêm nút xoá"]
    live(scenario)


def test_the_queue_waits_for_the_answer_to_a_question(live):
    async def scenario(tele):
        await tele.say("/code sửa rồi hỏi tôi")
        await tele.say("/code đổi màu")
        await tele.wait("Đã xếp hàng «đổi màu»")
        tele.free.set()
        assert "làm tiếp: «đổi màu»" in (await tele.wait("Áp dụng patch?"))["text"]
        await asyncio.sleep(0.4)
        assert tele.code == ["sửa rồi hỏi tôi"]
        await tele.say("y")
        await tele.wait("xong: sửa rồi hỏi tôi")
        await tele.wait("xong: đổi màu")
    live(scenario)


def test_the_keypad_survives_a_full_queue(live):
    """The PIN ran out while the agent worked: its question needs the keypad, also when something waits in line."""
    from hub import guard

    async def scenario(tele):
        guard.set_pin("4821")
        guard._save(until=time.time() + 600)
        await tele.say("/code sửa rồi hỏi tôi")
        await tele.say("/code đổi màu")
        await tele.wait("Đã xếp hàng «đổi màu»")
        guard._save(until=0)
        tele.free.set()
        await tele.wait("Áp dụng patch?")
        await tele.say("y")
        asked = await tele.wait("Cần mã PIN")
        assert len(tele.buttons(asked)) >= 10 and tele.code == ["sửa rồi hỏi tôi"]
    live(scenario)


def test_stop_and_reset(live):
    async def scenario(tele):
        await tele.say("/code thêm nút xoá")
        await tele.say("/reset")
        await tele.wait("Đã xếp hàng «/reset»")
        await tele.say("dừng")
        assert "Đã bỏ 1 việc đang xếp hàng" in (await tele.wait("Đang dừng"))["text"]
        await tele.wait("⏹ Đã dừng")
        await tele.say("/reset")
        await tele.wait("Đã bắt đầu hội thoại mới")
    live(scenario)
