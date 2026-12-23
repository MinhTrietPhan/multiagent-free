"""Markdown for Telegram: a wrong tag makes Telegram refuse the whole message."""
import pytest

from hub.interfaces.telegram import status
from hub.interfaces.telegram.status import Draft, ProgressRelay
from hub.interfaces.telegram.text import _nested, render_telegram_html, split_telegram_text


@pytest.mark.parametrize("text, wanted", [
    ("nhận `*args`, `**kw` và `a_b_`", "nhận <code>*args</code>, <code>**kw</code> và <code>a_b_</code>"),
    ("**đậm `x*y` hết**", "<b>đậm <code>x*y</code> hết</b>"),
    ("_(chưa làm my_file.py)_", "<i>(chưa làm my_file.py)</i>"),
    ("tệp my_new_file.py, __init__.py, 2 * 3 * 4", "tệp my_new_file.py, __init__.py, 2 * 3 * 4"),
    ("~~bỏ~~ a < b", "<s>bỏ</s> a &lt; b"),
    ("[**mục** `a`](https://x.vn/a_b_?q=1&r=2)", '<a href="https://x.vn/a_b_?q=1&amp;r=2"><b>mục</b> <code>a</code></a>'),
    ("https://x.vn/_a_/*b*", "https://x.vn/_a_/*b*"),
    ("- a\n  - b\n    1. c\n- [ ] d\n- [x] e", "• a\n   ◦ b\n      1. c\n☐ d\n☑ e"),
    ("> một\n> **hai**\nba", "<blockquote>một\n<b>hai</b></blockquote>\nba"),
    ("a\n---\nb", "a\n──────\nb"),
    ("### **Kết quả**", "<b>Kết quả</b>"),
])
def test_markdown(text, wanted):
    assert render_telegram_html(text) == wanted


@pytest.mark.parametrize("text", ["**a *b** c*", "*a **b* c**", "~~a **b~~ c**", "[a **b](https://x.vn) c**", "**[a** b](https://x.vn)",
                                  "`a **b` c**", "> **a\n> b**", '[a](https://x.vn/"onclick=)', "| **a | b** |\n|---|---|\n| `c | d` |", "\x000\x00 `a`"])
def test_tags_never_cross(text):
    out = render_telegram_html(text)
    assert _nested(out) and "\x00" not in out


def test_a_long_code_block_stays_a_code_block_in_the_next_message():
    code = "\n".join(f"    x{i} = {i}" for i in range(60))
    parts = split_telegram_text(f"Code:\n```python\n{code}\n```\nHết **rồi**.", 200)
    shown = [render_telegram_html(part) for part in parts]
    assert len(parts) > 3 and all(len(part) <= 200 for part in parts)
    assert all(text.count('<pre><code class="language-python">') == text.count("</code></pre>") == 1 for text in shown[:-1])
    assert shown[-1].endswith("Hết <b>rồi</b>.") and "```" not in "".join(shown)
    assert [line for part in parts for line in part.split("\n") if " = " in line] == code.split("\n")           # nothing lost, indentation kept


def test_a_code_block_that_starts_late_moves_as_a_whole():
    parts = split_telegram_text("a " * 80 + "\n```\n" + "x = 1\n" * 15 + "```", 200)
    assert len(parts) == 2 and "```" not in parts[0] and parts[1].count("```") == 2


def test_the_answer_being_written_is_edited_calmly():
    now = [0.0]
    relay = ProgressRelay(clock=lambda: now[0])
    relay("Đang trả lời")
    now[0] = 0.8
    assert relay.first() == "⏳ Đang trả lời · 0s"
    relay.draft("Có hai")
    now[0] = 1.5
    assert relay.due() is None
    now[0] = 2.4
    assert relay.due() == "Có hai"
    now[0] = 60
    assert relay.due() is None                                    # nothing new: no edit only to move a clock nobody sees
    relay.draft("")
    assert relay.due().startswith("⏳ Đang trả lời")               # taken back
    relay.draft("dòng\n" * 2000)
    now[0] = 70
    long = relay.due()
    assert isinstance(long, Draft) and len(long) <= status.DRAFT_LENGTH + 5 and long.endswith("…")
    relay.pause(30)
    relay.draft("mới")
    now[0] = 90
    assert relay.due() is None                                    # Telegram asked for a break
    relay.stop()
    assert relay.text() == status.STOPPING


def test_stop_pressed_before_the_work_began():
    from hub import cancel
    relay = ProgressRelay()
    relay.stop()
    with cancel.turn("việc") as turn:
        relay("Bước đầu")
        assert turn.flag.is_set()
