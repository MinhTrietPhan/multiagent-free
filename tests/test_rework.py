"""«ngắn hơn», «đổi giọng vui hơn», «chia cho 3 người»: about the answer just given, one small request, nothing else runs."""
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from hub.agents.chat import rework
from hub.agents.chat.graph import build_chat_graph
from hub.registry import AGENTS
from hub.supervisor import make_supervisor

YES = ["Liệt kê ngắn gọn thôi", "ngắn hơn và lịch sự hơn", "đổi giọng vui hơn", "chia cho 3 người thì mỗi người nhiêu", "ngắn gọn thôi", "ngắn lại", "tóm tắt lại đi", "viết lại cho hay hơn", "dịch sang tiếng anh",
       "dịch câu đó sang tiếng nhật", "nói dễ hiểu hơn đi", "dài hơn chút", "thêm emoji", "bỏ emoji đi", "trang trọng hơn", "cho câu khác đi", "nhân 12 tháng thì bao nhiêu", "nói rõ hơn đi", "gạch đầu dòng lại"]
NO = ["từ giờ trả lời ngắn thôi", "viết lại hàm main ngắn hơn", "dịch sang tiếng anh: tôi sẽ đến trễ", "tóm tắt file báo cáo", "chia đôi màn hình", "to hơn", "nhỏ hơn", "sáng hơn", "nhanh hơn", "giá vàng hôm nay",
      "liệt kê các file trong downloads", "chia sẻ file này", "đổi giọng nói của máy", "so sánh ngắn gọn iphone và samsung"]


@pytest.mark.parametrize("text", YES)
def test_about_the_last_answer(text):
    assert rework.wants(text)


@pytest.mark.parametrize("text", NO)
def test_something_else(text):
    assert not rework.wants(text)


def state(question, answer="Giá vàng SJC bán ra 134,5 triệu [1]. " * 30, name="research"):
    return {"messages": [HumanMessage("giá vàng hôm nay"), AIMessage(answer, name=name), HumanMessage(question)]}


def no_llm(*_a, **_k):
    raise AssertionError("no request may be spent on routing")


def test_the_route_is_chat_without_a_handoff():
    out = make_supervisor(AGENTS, no_llm)(state("Liệt kê ngắn gọn thôi"))
    assert out["next"] == "chat" and out["handoff_targets"] == []


def test_right_after_code_work_it_is_about_the_code():
    out = make_supervisor(AGENTS, no_llm)(state("ngắn hơn", name="code"))
    assert out["next"] != "chat" or out["handoff_targets"]


def test_the_model_reads_the_whole_last_answer_and_little_else():
    seen = []
    model = SimpleNamespace(invoke=lambda messages: seen.append(messages) or AIMessage("134,5 triệu"))
    long = "Mở đầu. " + "x " * 2000 + "CUỐI"
    out = build_chat_graph(lambda *_a: model).invoke(state("ngắn hơn", long))
    prompt = "\n".join(m.content for m in seen[0])
    assert out["messages"][-1].content == "134,5 triệu" and "CUỐI" in prompt and len(prompt) < len(long) + 1500 and "```do" not in prompt


def test_with_nothing_said_before_it_is_an_ordinary_message():
    out = make_supervisor(AGENTS, no_llm)({"messages": [HumanMessage("ngắn hơn")]})
    assert out["next"] == "chat" and out["handoff_targets"]


def test_after_a_quick_reply_that_reply_is_the_one():
    from hub import act, activity, quick
    ctx = quick.Context("telegram", 1, 1)
    activity.record(ctx, "250 đô là nhiêu", "💵 250 USD ≈ 6.562.500 ₫")
    with act.acting(ctx):
        assert rework.last_answer(state("chia cho 3 người"))[0].endswith("6.562.500 ₫")
        activity.talked(ctx, activity.time.time() + 1)
        assert rework.last_answer(state("chia cho 3 người"))[1] == "research"


def test_an_answer_without_accents_is_noticed():
    from hub.agents.chat.rework import lost_its_accents
    said = "Chúc mừng sinh nhật mẹ yêu! Con chúc mẹ luôn mạnh khỏe và hạnh phúc."
    assert lost_its_accents(said, "Yeu me qua! Chuc mung sinh nhat nguoi phu nu dep nhat doi con!")
    assert not lost_its_accents(said, "Mẹ yêu ơi, chúc mẹ sinh nhật thật vui!") and not lost_its_accents("I will be late.", "I'll be late.")


@pytest.mark.parametrize("text, ours", [("ý là sao", True), ("là sao vậy", True), ("tôi chưa hiểu", True), ("nghĩa là gì", True), ("giải thích lại đi", True), ("docker nghĩa là gì", False), ("giải thích docker là gì", False),
                                        ("tôi không hiểu bài toán này: 2x+1=5", False), ("từ giờ trả lời ngắn thôi", False)])
def test_explaining_the_last_answer(text, ours):
    from hub.agents.chat import rework
    assert rework.wants(text) is ours


def test_advice_is_given_after_reading_the_forecast():
    from hub.agents.chat.graph import _wants_advice
    assert _wants_advice("có nên giặt đồ không", ["/weather cần thơ"]) and _wants_advice("mai có cần mang áo mưa không", ["/weather"])
    assert not _wants_advice("thời tiết mai thế nào", ["/weather"]) and not _wants_advice("có nên tắt máy không", ["/may tắt"]) and not _wants_advice("có nên không", [])
