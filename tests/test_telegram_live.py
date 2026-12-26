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
        asked = str(state["messages"][-1].content)
        if "hỏng" in asked and not tele.free.is_set():
            raise RuntimeError("mạng rớt")
        if "viết dài" in asked:
            progress.report("Đang trả lời")
            written = "Có **hai** cách:\n```python\nx = 1"
            progress.draft(written, progress.drafting())
            while not tele.free.wait(0.03):
                cancel.check()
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
    monkeypatch.setattr(status, "SHOW_AFTER", 0.05)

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


def test_the_answer_shows_while_it_is_written_and_stays_until_the_reply_is_there(live):
    async def scenario(tele):
        await tele.say("viết dài")
        shown = await tele.wait("Có <b>hai</b> cách:")
        assert 'class="language-python">x = 1</code></pre> ▍' in shown["text"] and list(tele.buttons(shown)) == ["⏹ Dừng"]
        tele.free.set()
        await tele.wait("trả lời: viết dài")
        await asyncio.sleep(0.2)
        names = [name for name, data in tele.calls if name != "sendChatAction"]
        assert names[-1] == "deleteMessage" and names[-2] == "sendMessage"
    live(scenario)


def test_the_stop_button_stops_its_own_work_only(live):
    async def scenario(tele):
        await tele.say("/code thêm nút xoá")
        first = tele.buttons(await tele.wait("⏳ Chạy test"))["⏹ Dừng"]
        await tele.say("viết dài")
        second = tele.buttons(await tele.wait("Có <b>hai</b> cách:"))["⏹ Dừng"]
        await tele.press(second)
        await tele.wait("⏹ Đang dừng…")
        await tele.wait("⏹ Đã dừng")
        assert cancel.running() and first != second
        tele.free.set()
        await tele.wait("xong: thêm nút xoá")
        await tele.press(first)                                  # an old button does nothing
        await asyncio.sleep(0.2)
        assert "Việc này đã xong." in [d.get("text") for n, d in tele.calls if n == "answerCallbackQuery"]
    live(scenario)


def test_a_failed_request_can_be_tried_again_once(live):
    async def scenario(tele):
        await tele.say("câu này hỏng")
        failed = await tele.wait("mạng rớt")
        again = tele.buttons(failed)["↻ Thử lại"]
        tele.free.set()
        await tele.press(again)
        await tele.wait("trả lời: câu này hỏng")
        await tele.press(again)
        await asyncio.sleep(0.3)
        assert sum("trả lời: câu này hỏng" in str(d["text"]) for d in tele.sent()) == 1
    live(scenario)


def test_trying_again_never_answers_another_question(live):
    """The failed message may have been a "y": with another question on the screen it would approve that one."""
    async def scenario(tele):
        await tele.say("câu này hỏng")
        again = tele.buttons(await tele.wait("mạng rớt"))["↻ Thử lại"]
        tele.free.set()
        await tele.say("/code sửa rồi hỏi tôi")
        await tele.wait("Áp dụng patch?")
        await tele.press(again)
        await asyncio.sleep(0.3)
        assert not any("trả lời: câu này hỏng" in str(d["text"]) for d in tele.sent())
        assert any("Nút này đã cũ" in str(d.get("text")) for n, d in tele.calls if n == "answerCallbackQuery")
    live(scenario)


def test_start_says_what_to_do_in_plain_words(live):
    async def scenario(tele):
        await tele.say("/start")
        hello = await tele.wait("đã sẵn sàng")
        assert "Supervisor" not in hello["text"] and "/project" in str(tele.buttons(hello))
    live(scenario)


# --------------------------------------------------------------------------- old and edited messages
def test_a_message_from_hours_ago_is_asked_about_not_run(live, monkeypatch):
    from hub.interfaces.telegram import bot
    ran = []
    monkeypatch.setattr(bot.TelegramHub, "run_quick", lambda self, _u, _c, text, *_a: ran.append(text) or "đã chạy lệnh")
    monkeypatch.setattr("hub.pc.shutil.which", lambda name, **_k: name)      # a small Linux has no `shutdown`; conftest's forbid() stops it everywhere

    async def scenario(tele):
        old = int(time.time()) - 10 * 3600
        await tele.put({"message": {**tele._message("tắt máy giúp tôi"), "date": old}})
        asked = await tele.wait("còn muốn làm không")
        assert "«tắt máy giúp tôi»" in asked["text"]
        await tele.put({"message": {**tele._message("/may tắt"), "date": old}})
        second = await tele.wait("«/may tắt»")
        await tele.say("bây giờ là mấy giờ rồi bạn")                              # a new one is answered at once
        await tele.wait("trả lời: bây giờ")
        assert ran == [] and not any("trả lời: tắt máy" in str(d["text"]) for d in tele.sent())
        await tele.press(tele.buttons(second)["Bỏ qua"])
        await tele.press(tele.buttons(asked)["▶ Làm đi"])
        await tele.wait("trả lời: tắt máy giúp tôi")
        await tele.press(tele.buttons(asked)["▶ Làm đi"])                          # a second tap does nothing
        await tele.press(tele.buttons(second)["▶ Làm đi"])
        await tele.say("xong rồi nha bạn ơi")
        await tele.wait("trả lời: xong rồi")
        assert ran == [] and sum("trả lời: tắt máy" in str(d["text"]) for d in tele.sent()) == 1
    live(scenario)


def test_a_late_message_is_not_run_when_the_question_cannot_be_sent(live, monkeypatch):
    from telegram import Message
    from telegram.error import NetworkError

    from hub.interfaces.telegram import delivery
    monkeypatch.setattr(delivery, "PAUSES", (0, 0))
    real = Message.reply_text

    async def reply(self, text, *args, **kwargs):
        if "còn muốn làm không" in text:
            raise NetworkError("mất mạng")
        return await real(self, text, *args, **kwargs)
    monkeypatch.setattr(Message, "reply_text", reply)

    async def scenario(tele):
        await tele.put({"message": {**tele._message("tắt máy giúp tôi"), "date": int(time.time()) - 36000}})
        await tele.say("chào bạn nha hôm nay")
        await tele.wait("trả lời: chào bạn")
        assert not any("trả lời: tắt máy" in str(d["text"]) for d in tele.sent())
    live(scenario)


def test_an_edited_message_is_not_run_again(live):
    async def scenario(tele):
        await tele.put({"edited_message": {**tele._message("đổi câu này thành câu khác"), "edit_date": int(time.time())}})
        await tele.put({"edited_message": {**tele._message("/code sửa lại"), "edit_date": int(time.time())}})
        await tele.say("chào bạn nha hôm nay")
        await tele.wait("trả lời: chào bạn")
        assert tele.code == [] and not any("đổi câu này" in str(d["text"]) for d in tele.sent())
    live(scenario)


def test_a_computer_with_a_wrong_clock_still_answers(live):
    """Telegram's own time of the question shows that the message is new."""
    async def scenario(tele):
        real = tele.request

        async def request(_self, url, method, request_data=None, **kwargs):
            status, body = await real(_self, url, method, request_data, **kwargs)
            answer = json.loads(body)
            if isinstance(answer["result"], dict) and "date" in answer["result"]:
                answer["result"]["date"] = int(time.time()) - 3600                   # this computer is an hour ahead
            return status, json.dumps(answer).encode()
        tele.request = request
        for text in ("câu thứ nhất của tôi", "câu thứ hai của tôi"):
            await tele.put({"message": {**tele._message(text), "date": int(time.time()) - 3600}})
            await tele.wait(f"trả lời: {text}")
        assert sum("còn muốn làm" in str(d["text"]) for d in tele.sent()) == 1          # asked (and taken back) once
        assert any(name == "deleteMessage" for name, _ in tele.calls)
    live(scenario)


# --------------------------------------------------------------------------- buttons that run a command
def _button(tele, data, message_id, age=0):
    return {"callback_query": {"id": "1", "from": {"id": ME, "is_bot": False, "first_name": "t"}, "chat_instance": "1", "data": data,
                               "message": {**tele._message("nút"), "message_id": message_id, "date": int(time.time()) - age}}}


def test_a_command_button_works_once_and_not_days_later(live, monkeypatch):
    from hub.interfaces.telegram import bot
    ran = []
    monkeypatch.setattr(bot.TelegramHub, "run_quick", lambda self, _u, _c, text, *_a: ran.append(text) or "đã chạy lệnh")

    async def scenario(tele):
        for _ in range(3):                                                   # tapped again before the keyboard has gone
            await tele.put(_button(tele, "q|/remind lai abc123 10", 900))
        await tele.wait("đã chạy lệnh")
        await tele.put(_button(tele, "q|/may tắt", 901, age=3 * 3600))
        await tele.put(_button(tele, "q|/remind huytatmay", 902, age=3 * 3600))   # nothing can go wrong with this one
        await tele.put(_button(tele, "q|/may tắt", 903, age=30))
        await asyncio.sleep(0.5)
        assert ran == ["/remind lai abc123 10", "/remind huytatmay", "/may tắt"]
        assert any("cũ" in str(d.get("text")) for n, d in tele.calls if n == "answerCallbackQuery")
    live(scenario)


def test_a_follow_up_knows_what_a_document_or_picture_said(live, monkeypatch):
    from hub.interfaces.telegram import bot
    from hub.memory import MemoryStore
    seen = []

    def chat(state):
        seen.append([str(m.content) for m in state["messages"]])
        return {"messages": [AIMessage("vâng", name="chat")]}
    store = MemoryStore()
    hub = bot.TelegramHub(build_hub([AgentSpec("chat", "c", chat)], checkpointer=MemorySaver()), store, bot.TelegramSessionStore(store.directory))
    hub.run_message(ME, ME, "/chat chào bạn nhé")
    hub.run_exclusive(ME, ME, lambda: "Hợp đồng dài 12 tháng", history=("[tài liệu a.pdf] tóm tắt", "docs"))
    hub.run_message(ME, ME, "/chat ý thứ hai nghĩa là sao")
    assert "Hợp đồng dài 12 tháng" in seen[-1] and seen[-1].count("[tài liệu a.pdf] tóm tắt") == 1
    hub.run_message(ME, ME, "/chat còn gì nữa")
    assert seen[-1].count("Hợp đồng dài 12 tháng") == 1
