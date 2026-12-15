"""Spoken replies: what is read aloud, the per-chat switch, the file (a fake voice engine, nothing is sent)."""
import asyncio

import pytest
from hub import quick, speak
from hub.memory.store import MemoryStore

CTX = quick.Context("telegram", 5, 5)


def engine(said, target):
    target.write_bytes(said.encode("utf-8"))


def test_only_readable_text_is_spoken():
    said = speak.spoken("## Kết quả 🎉\n- **Xong** phần [1](https://x.example/a)\n```py\nsecret = 1\n```\n| a | b |\n|---|---|\n"
                        "Xem https://x.example và D:\\a\\b.txt\n\n_1 request · gemini_")
    assert said.startswith("Kết quả. Xong phần 1.") and "đoạn mã" in said
    for left_out in ("secret", "http", "|", "**", "🎉", "request", "D:\\"):
        assert left_out not in said


def test_secrets_are_hidden_and_long_text_is_cut():
    said = speak.spoken("Gửi cho lan.nguyen@congty.vn nhé")
    assert "congty" not in said and "thông tin đã ẩn" in said and "⟦" not in said
    long = speak.spoken("Câu này dài vừa phải thôi. " * 100)
    assert len(long) < speak.MAX_CHARS + 60 and long.endswith("Phần còn lại xem trong tin nhắn.")


def test_voice_modes(monkeypatch):
    monkeypatch.setattr(speak, "available", lambda: True)
    assert speak.mode(5) == "off" and not speak.wanted(5, True)
    assert "Microsoft" in speak.voice_command("auto", CTX)
    assert speak.wanted(5, True) and not speak.wanted(5, False) and not speak.wanted(6, True)
    speak.voice_command("on", CTX)
    assert speak.wanted(5, False)
    assert "Đã tắt" in speak.voice_command("tắt", CTX) and not speak.wanted(5, True)
    assert speak.voice_command("", CTX).buttons and "/voice on" in speak.voice_command("abc", CTX)
    monkeypatch.setattr(speak, "available", lambda: False)
    assert "pip install edge-tts" in speak.voice_command("on", CTX) and speak.mode(5) == "off"


def test_say_text_or_the_last_answer():
    store = MemoryStore()
    ctx = quick.Context("telegram", 5, 5, store=store, thread="t")
    assert "/say" in speak.say_command("", ctx, engine)
    store.save_turn("t", "hỏi", "Câu trả lời gần nhất")
    path = speak.say_command("", ctx, engine).files[0]
    assert path.read_text(encoding="utf-8") == "Câu trả lời gần nhất." and speak.is_speech(path)
    played = []
    speak.say_command("xin chào", quick.Context("cli"), engine, played.append)
    assert len(played) == 1
    assert "Không có chữ" in speak.say_command("|---|", ctx, engine)
    assert "Không tạo được" in speak.say_command("xin chào", ctx, lambda *_a: 1 / 0)
    for _ in range(15):
        speak.make("xin chào", engine)
    assert len(list(speak.folder().glob("*.mp3"))) <= speak.KEEP_FILES


def test_switched_off(monkeypatch):
    monkeypatch.setenv("HUB_TTS", "off")
    assert not speak.available() and "HUB_TTS=off" in speak.say_command("xin chào", CTX)


def test_bot_sends_speech_as_a_voice_message():
    pytest.importorskip("telegram")
    from hub.interfaces.telegram.bot import _send_files
    path = speak.make("xin chào", engine)
    sent = []

    class Message:
        async def reply_voice(self, voice):
            sent.append("voice")

        async def reply_document(self, document, filename):
            sent.append("document")
    asyncio.run(_send_files(Message(), [path]))
    assert sent == ["voice"]
