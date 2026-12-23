"""What the user asked to remember reaches the agents, is saved when they say so, and can be taken back."""
from __future__ import annotations

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from hub import act, quick
from hub.memory.about import block, memory_command, natural
from hub.memory.store import MemoryStore


@pytest.fixture
def ctx(tmp_path, monkeypatch):
    monkeypatch.setenv("HUB_DATA_DIR", str(tmp_path / "data"))
    return quick.Context("telegram", 5, 5, store=MemoryStore(), extra={})


def test_remember_is_saved_at_once_and_taken_back(ctx):
    reply = quick.natural("nhớ là tôi thích câu trả lời ngắn", ctx)
    assert "Đã nhớ: «Tôi thích câu trả lời ngắn»" in reply and "ngắn" in ctx.store.read_user_memory()
    assert "đã nhớ rồi" in natural("Nhớ là tôi thích câu trả lời ngắn.", ctx)
    memory_command("thêm tôi dùng Windows", ctx)
    assert "2. Tôi dùng Windows" in quick.natural("bạn nhớ gì về tôi?", ctx)
    undo = next(command for row in reply.buttons for label, command in row if "Quên" in label)
    assert "Đã quên" in quick.find(undo)[0].run(undo.partition(" ")[2], ctx)
    assert memory_command("", ctx).count("\n") == 2 and "Windows" in ctx.store.read_user_memory()
    assert "chưa quên gì" in memory_command("quên pizza", ctx)


@pytest.mark.parametrize("text", ["nhớ lưu file nhé", "nhớ là gì?", "bạn nhớ là hôm qua mình làm gì không", "tôi nhớ nhà quá",
                                  "nhớ là dự án này dùng pnpm", "nhắc tôi nhớ là 5h họp"])
def test_other_sentences_with_nho_are_left_alone(ctx, text):
    assert natural(text, ctx) is None and not ctx.store.read_user_memory()


def test_secrets_are_not_kept_and_groups_see_nothing(ctx):
    assert "không lưu" in natural("nhớ là mật khẩu wifi nhà tôi là meocon99", ctx)
    assert not ctx.store.read_user_memory()
    ctx.store.append_user_memory("Tôi thích trà")
    group = quick.Context("telegram", -100, 5, store=ctx.store, extra={})
    assert quick.natural("bạn nhớ gì về tôi", group) is None
    assert "chat riêng" in quick.find("/memory")[0].run("", group)
    assert block("x", ctx.store, group=True) == "" and "trà" in block("x", ctx.store)


def test_the_chat_agent_and_the_code_agent_read_it(ctx, tmp_path):
    from hub.agents.chat.graph import build_chat_graph
    from hub.agents.code.tools import _remembered
    ctx.store.append_user_memory("Gọi tôi là sếp")
    ctx.store.save_turn("old", "quán phở ngon ở phố cổ là quán nào", "Quán Phở Thìn", "chat")
    asked = []

    class Model:
        def invoke(self, messages):
            asked.append("\n".join(str(m.content) for m in messages))
            return AIMessage("Dạ sếp.")
    with act.acting(ctx):
        build_chat_graph(lambda _key: Model(), tools_provider=dict).invoke({"messages": [HumanMessage("quán phở hôm trước tôi hỏi là quán nào")]})
        assert "Gọi tôi là sếp" in _remembered(tmp_path, "thêm nút")
    assert "Gọi tôi là sếp" in asked[0] and "Phở Thìn" in asked[0]


def test_an_old_undo_button_never_takes_another_line(ctx):
    natural("nhớ là tôi thích trà", ctx)
    said = natural("nhớ là tôi dùng Python", ctx)
    undo = next(command for row in said.buttons for label, command in row if "Quên" in label)
    memory_command("quên 1", ctx)
    memory_command("thêm con tôi tên Bi", ctx)                       # now line 2, the place the button was made for
    press = lambda: quick.find(undo)[0].run(undo.partition(" ")[2], ctx)  # noqa: E731
    assert "Đã quên: «Tôi dùng Python»" in press()
    assert "không còn" in press() and "Bi" in ctx.store.read_user_memory()
