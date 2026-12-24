"""The PIN and the lock of the Telegram bot: guard.py, the graph's "pin" node, and the real handlers of bot.main()
driven with fake Telegram updates (no network: every Bot API call is answered here)."""
import asyncio
import json
import time

import pytest
from langchain_core.messages import AIMessage
from langgraph.types import interrupt

from hub import act, cancel, guard, quick
from hub.agents.base import AgentSpec
from hub.graph import build_hub
from hub.memory import MemoryStore

PHONE = quick.Context("telegram", chat_id=7, user_id=7)
SCREEN = quick.Context("cli")


@pytest.fixture
def pin():
    guard.set_pin("4821")
    return "4821"


# --------------------------------------------------------------------------- the rules
def test_without_a_pin_nothing_is_asked():
    assert not guard.has_pin() and not guard.blocks(PHONE) and "Chưa đặt mã PIN" in guard.status()
    assert guard.pin_command("", PHONE).startswith("Chưa đặt mã PIN")


def test_only_the_hash_is_stored(pin):
    stored = guard._file().read_text(encoding="utf-8")
    assert "4821" not in stored and set(json.loads(stored)) == {"hash", "salt", "tries", "until"}


@pytest.mark.parametrize("bad", ["", "12", "0000", "1234", "9876", "12ab", "1" * 13, "４８２１"])
def test_weak_pins_are_refused(bad):
    assert guard.bad_pin(bad)


def test_the_right_pin_opens_for_some_hours_only_on_telegram(pin, monkeypatch):
    assert guard.blocks(PHONE) and not guard.blocks(SCREEN) and not guard.blocks(quick.Context("vscode")) and not guard.blocks(None)
    right, said = guard.enter(pin)
    assert right and "Đúng mã PIN" in said and not guard.blocks(PHONE)
    later = time.time() + guard.hours() * 3600 + 1
    monkeypatch.setattr(guard.time, "time", lambda: later)
    assert guard.blocks(PHONE)


def test_wrong_pins_lock_the_bot_until_the_computer_opens_it(pin):
    said = [guard.enter("9999") for _ in range(guard.MAX_TRIES)]
    assert not any(right for right, _ in said) and "còn 4 lần" in said[0][1] and "bot đã khoá" in said[-1][1]
    assert guard.locked() and guard.only_computer()
    assert guard.enter(pin) == (False, said[-1][1].replace("Sai 5 lần: bot đã khoá", "Bot đã khoá vì sai mã PIN 5 lần"))
    guard.pin_command("unlock", SCREEN)
    assert not guard.locked() and guard.enter(pin)[0]


def test_a_right_pin_forgets_the_wrong_ones(pin):
    for _ in range(guard.MAX_TRIES - 1):
        guard.enter("9999")
    assert guard.enter(pin)[0] and "còn 4 lần" in guard.enter("9999")[1]


def test_a_damaged_file_means_locked(pin):
    guard._file().write_text("{", encoding="utf-8")
    assert guard.locked() and guard.only_computer()


def test_the_pin_is_set_on_the_computer_only():
    typed = iter(["4821", "4821"])
    assert "Đã đặt mã PIN" in guard._on_computer(["set"], True, ask=lambda _q: next(typed)) and guard.enter("4821")[0]
    typed = iter(["5931", "5932"])
    assert "không giống nhau" in guard._on_computer(["set"], True, ask=lambda _q: next(typed)) and guard.enter("4821")[0]
    assert "dòng lệnh" in guard.pin_command("set", quick.Context("vscode"))
    guard.pin_command("off", PHONE)                              # from the phone "off" is not a command
    assert guard.has_pin()
    guard.pin_command("off", SCREEN)
    assert not guard.has_pin()


def test_the_lock_stops_the_running_turn(monkeypatch):
    with cancel.turn("việc dài"):
        said = guard.lock_command("", PHONE)
        with pytest.raises(cancel.Stopped):
            cancel.check()
    assert "dừng việc đang chạy" in said and "/pin unlock" in said and "/pin, hoặc" not in said      # no PIN: only the computer
    assert guard.locked()


@pytest.mark.parametrize("name", ["screen", "look", "find", "save", "docs", "backup", "auto", "skill", "plugin"])
def test_commands_that_show_or_change_things_ask_first(pin, name):
    command = next(c for c in quick.COMMANDS if c.name == name)
    reply = command.run("gì đó", PHONE)
    assert isinstance(reply, guard.Ask) and reply.again == f"/{name} gì đó"


def test_sentences_and_the_chat_agent_ask_too(pin):
    reply = quick.natural("chụp màn hình", PHONE)
    assert isinstance(reply, guard.Ask) and reply.again == "/screen"
    (result,) = act.run(["/screen"], "chụp màn hình cho tôi", ctx=PHONE)
    assert not result.ran and result.buttons == [[("🔐 Nhập mã PIN", "/screen")]]


@pytest.mark.parametrize("name", ["youtube", "media", "remind", "weather", "status", "stop", "lock"])
def test_everyday_commands_never_ask(name):
    handler = quick._load(next(c for c in quick.COMMANDS if c.name == name).handler)
    assert not hasattr(handler, "__wrapped__")


def test_the_keypad(pin):
    pad, done = guard.Pad(), []
    rows = pad.open(lambda: done.append(1))
    keys = {label: data for row in rows for label, data in row}
    assert set(keys) == set("0123456789") | {"⌫", "OK", "Huỷ"} and all(len(d.encode()) <= 64 for d in keys.values())
    for key in "4829":
        press = pad.press(keys[key])
    assert press.toast == "●●●●" and not press.text
    pad.press(keys["⌫"])
    press = pad.press(keys["1"])
    assert press.toast == "●●●●"
    press = pad.press(keys["OK"])
    assert "Đúng mã PIN" in press.text and press.run is not None
    assert "đã cũ" in pad.press(keys["1"]).text                   # one use
    keys = {label: data for row in pad.open() for label, data in row}
    pad.press(keys["9"])
    wrong = pad.press(keys["OK"])
    assert wrong.alert and "Sai mã PIN" in wrong.toast and not wrong.text


# --------------------------------------------------------------------------- the graph
def _agents(ran):
    def code(state):
        ran.append(state["messages"][-1].content)
        answer = interrupt("CODE AGENT · cần duyệt trước khi sửa\n\nTrả lời: y = áp dụng · n = huỷ") if "sửa" in ran[-1] else ""
        return {"messages": [AIMessage(f"code xong {answer}".strip(), name="code")]}

    def chat(state):
        if "bàn giao" in state["messages"][-1].content:
            return {"handoff": "code"}
        return {"messages": [AIMessage("chào bạn", name="chat")], "handoff": ""}
    return [AgentSpec("code", "sửa code", code), AgentSpec("chat", "trò chuyện", chat)]


def _hub(ran, **kwargs):
    return build_hub(_agents(ran), llm_factory=lambda: (_ for _ in ()).throw(AssertionError("no routing request")), **kwargs)


def test_a_protected_agent_does_not_start_without_the_pin(pin):
    ran = []
    app = _hub(ran)
    ask = {"messages": [("user", "xem code")], "forced": "code"}
    with act.acting(PHONE):
        result = app.invoke(ask, {"configurable": {"thread_id": "a"}})
        assert result["messages"][-1].additional_kwargs == {"hub_pin": "code"} and not ran
        handed = app.invoke({"messages": [("user", "bàn giao")], "forced": "chat"}, {"configurable": {"thread_id": "b"}})
        assert handed["messages"][-1].additional_kwargs == {"hub_pin": "code"} and not ran
        assert "chào" in app.invoke({"messages": [("user", "hi")], "forced": "chat"}, {"configurable": {"thread_id": "c"}})["messages"][-1].content
    with act.acting(SCREEN):
        app.invoke(ask, {"configurable": {"thread_id": "d"}})
    assert ran == ["xem code"]


# --------------------------------------------------------------------------- the bot, with a fake Telegram
class Phone:
    """What the user sees and does in Telegram."""

    def __init__(self, application, loop):
        self.app, self.loop, self.sent, self.toasts, self.deleted, self.number = application, loop, [], [], 0, 0

    async def api(self, endpoint, data=None, **_kwargs):
        data = dict(data or {})
        if endpoint == "getMe":
            return {"id": 1, "is_bot": True, "first_name": "hub", "username": "hub_bot"}
        if endpoint in {"sendMessage", "editMessageText"}:
            self.sent.append((data["text"], data.get("reply_markup")))
            return self.message(data["text"], bot=True)
        if endpoint == "answerCallbackQuery":
            self.toasts.append(data.get("text"))
        if endpoint == "deleteMessage":
            self.deleted += 1
        return True

    def message(self, text, user=7, bot=False):
        self.number += 1
        who = {"id": 1 if bot else user, "is_bot": bot, "first_name": "x"}
        entities = [{"type": "bot_command", "offset": 0, "length": len(text.split()[0])}] if text.startswith("/") else []
        return {"message_id": self.number, "date": int(time.time()), "chat": {"id": 7, "type": "private"}, "from": who, "text": text, "entities": entities}

    def _send(self, **update):
        from telegram import Update
        self.number += 1
        before = len(self.sent)
        self.loop.run_until_complete(self.app.process_update(Update.de_json({"update_id": self.number, **update}, self.app.bot)))
        return [text for text, _ in self.sent[before:]]

    def say(self, text, user=7):
        return self._send(message=self.message(text, user))

    def tap(self, label, user=7):
        rows = next(markup for _, markup in reversed(self.sent) if markup)
        rows = rows if isinstance(rows, dict) else rows.to_dict()
        data = next(b["callback_data"] for row in rows["inline_keyboard"] for b in row if b["text"] == label)
        return self._send(callback_query={"id": "1", "from": {"id": user, "is_bot": False, "first_name": "x"}, "chat_instance": "1",
                                          "data": data, "message": self.message("bàn phím", bot=True)})

    def enter(self, pin):
        for digit in pin:
            self.tap(digit)
        return self.tap("OK")


@pytest.fixture
def phone(monkeypatch, tmp_path):
    pytest.importorskip("telegram.ext")
    import telegram
    from telegram.ext import Application

    from hub.interfaces.telegram import bot, service
    monkeypatch.setenv("HUB_TELEGRAM_BOT_TOKEN", "123:abc")
    monkeypatch.setenv("HUB_TELEGRAM_ALLOWED_USER_ID", "7")
    monkeypatch.setattr(service, "hold_bot_lock", lambda *_a: None)
    monkeypatch.setattr(bot, "has_mcp_servers", lambda: False)
    monkeypatch.setattr(bot, "load_dotenv", lambda *_a, **_k: None)
    ran, built = [], []
    graph = _hub(ran)
    monkeypatch.setattr(bot, "build_hub", lambda: graph)
    monkeypatch.setattr(bot, "AGENTS", _agents(ran))
    monkeypatch.setattr(Application, "run_polling", lambda self, *_a, **_k: built.append(self))
    monkeypatch.setattr(quick, "natural", lambda text, ctx: quick._load("desktop:natural_screen")(text, ctx))
    bot.main()
    loop = asyncio.new_event_loop()
    it = Phone(built[0], loop)
    monkeypatch.setattr(telegram.Bot, "_post", lambda _bot, endpoint, data=None, **k: it.api(endpoint, data, **k))
    loop.run_until_complete(built[0].initialize())
    it.ran, it.graph = ran, graph
    yield it
    loop.run_until_complete(built[0].shutdown())
    loop.close()


def test_the_request_runs_by_itself_after_the_pin(phone, pin):
    asked = phone.say("/code xem thử")[-1]
    assert "Cần mã PIN để dùng /code" in asked and not phone.ran
    said = phone.enter(pin)
    assert "Đúng mã PIN" in said[0] and "code xong" in said[-1] and phone.ran == ["xem thử"]
    assert phone.toasts[:4] == ["●", "●●", "●●●", "●●●●"]
    assert "code xong" in phone.say("/code lần nữa")[-1]            # not asked again


def test_the_refused_request_is_not_twice_in_the_conversation(phone, pin):
    phone.say("/code xem thử")
    phone.enter(pin)
    from hub.interfaces.telegram.bot import TelegramSessionStore
    thread = TelegramSessionStore(MemoryStore().directory).get_thread("7:7")
    assert [m["content"] for m in MemoryStore().load_history(thread) if m["role"] == "user"] == ["xem thử"]
    kept = phone.graph.get_state({"configurable": {"thread_id": thread}}).values["messages"]
    assert [m.content for m in kept] == ["xem thử", "code xong"]


def test_a_patch_waiting_for_an_answer_needs_the_pin_but_no_does_not(phone, pin, monkeypatch):
    phone.say("/code sửa lỗi")
    phone.enter(pin)
    guard._save(until=0)                                       # hours later, somebody else holds the phone
    assert "Cần mã PIN trước khi trả lời" in phone.say("y")[-1]
    assert "code xong y" in phone.enter(pin)[-1]
    phone.say("/code sửa nữa")
    guard._save(until=0)
    assert "code xong n" in phone.say("n")[-1]


def test_a_sentence_for_the_screen_asks(phone, pin, monkeypatch):
    monkeypatch.setattr("hub.desktop.take_screenshot", lambda *_a: pytest.fail("no screenshot without the PIN"))
    assert "Cần mã PIN" in phone.say("chụp màn hình")[-1]
    assert "Cần mã PIN để chạy: /undo" in phone.say("/undo")[-1]
    assert "gửi lại lệnh này" in phone.sent[-1][0]
    assert "Đã huỷ" in phone.tap("Huỷ")[-1]


def test_locked_means_silent_until_the_pin(phone, pin):
    assert "Đã khoá bot" in phone.say("khoá bot")[-1]
    for text in ("/chat xin chào", "/code xem", "/help", "y"):
        said = phone.say(text)
        assert len(said) == 1 and "Nhập mã PIN" in said[0]
    assert not phone.ran
    assert "Đúng mã PIN" in phone.enter(pin)[-1] and "chào bạn" in phone.say("/chat xin chào")[-1]


def test_five_wrong_pins_and_the_phone_cannot_open_it_any_more(phone, pin):
    phone.say("/code xem thử")
    for _ in range(guard.MAX_TRIES):
        said = phone.enter("9999")
    assert "bot đã khoá" in said[-1] and "/pin unlock" in phone.say("/pin")[-1] and not phone.ran


def test_a_pin_typed_into_the_chat_is_deleted(phone, pin):
    said = phone.say("/pin 4821")
    assert phone.deleted == 1 and "bấm OK" in said[-1] and guard.blocks(PHONE)


def test_somebody_else_gets_nothing_not_even_the_keypad(phone, pin):
    phone.say("/code xem thử")
    assert phone.tap("4", user=8) == [] and phone.toasts[-1] is None and phone.say("/lock", user=8) == [] and not guard.locked()


def test_without_a_pin_the_bot_works_and_says_once_that_one_would_help(phone):
    assert "Nên đặt mã PIN" in phone.say("/code xem thử")[-1] and "mã PIN" not in phone.say("/code xem thử")[-1]


def test_the_lock_does_not_wait_behind_a_running_turn():
    from types import SimpleNamespace

    from hub.interfaces.telegram.bot import is_hint_update
    for text in ("/lock", "khoá bot", "Khóa bot ngay!"):
        assert is_hint_update(SimpleNamespace(effective_message=SimpleNamespace(text=text)))
    assert not is_hint_update(SimpleNamespace(effective_message=SimpleNamespace(text="khoá máy")))


def test_doctor_tells(monkeypatch, pin):
    from hub.doctor import check_telegram
    monkeypatch.setenv("HUB_TELEGRAM_BOT_TOKEN", "1:a")
    monkeypatch.setenv("HUB_TELEGRAM_ALLOWED_USER_ID", "7")
    assert "Có mã PIN" in check_telegram()[-1][1]
    guard.pin_command("off", SCREEN)
    assert "chưa có mã PIN" in check_telegram()[-1][1]
