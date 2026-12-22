"""Failed and empty model answers: kept in the ledger, and an empty one asks the next model once."""
import sqlite3

import pytest
from langchain_core.messages import AIMessage

from hub import usage
from hub.interfaces.telegram import service
from hub.model_router import ModelRouter, UsageTracker


class Model:
    def __init__(self, name, answer):
        self.model, self.answer, self.asked = name, answer, 0

    def invoke(self, _data, **_kw):
        self.asked += 1
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer if isinstance(self.answer, AIMessage) else AIMessage(self.answer)


def ask(*models, agent="chat"):
    return ModelRouter(list(models), tracker=UsageTracker(), agent=agent).invoke("chào")


def test_a_failure_is_kept_with_its_reason_and_without_secrets():
    key = "AIza" + "Sy8dK3nQ7vXz1LmP0rTb5WcYe2HgJ4uAoF9"
    assert ask(Model("a", RuntimeError(f"503 high demand key={key}")), Model("b", "xin chào")).content == "xin chào"
    (row,) = usage.UsageLedger().problems()
    assert (row["model"], row["ok"]) == ("a", 0) and row["problem"].startswith("Gemini đang quá tải · RuntimeError")
    assert key not in row["problem"]
    assert usage.UsageLedger().requests_today("a") == 0
    assert "a " in usage.usage_report("errors") and "/usage errors" in usage.usage_report()


def test_an_error_that_ends_the_call_is_kept_too():
    with pytest.raises(ValueError):
        ask(Model("a", ValueError("bad schema")), Model("b", "x"))
    assert "bad schema" in usage.UsageLedger().problems()[0]["problem"]


def test_an_empty_answer_asks_the_next_model():
    first, second = Model("a", "  "), Model("b", "đây")
    assert ask(first, second).content == "đây"
    assert usage.UsageLedger().problems()[0]["problem"] == "trả lời rỗng"
    assert usage.UsageLedger().requests_today("a") == 1            # the request was spent


def test_only_one_more_model_is_asked():
    models = [Model("a", ""), Model("b", ""), Model("c", "đây")]
    assert ask(*models).content == ""
    assert [m.asked for m in models] == [1, 1, 0]


def test_empty_then_failed_gives_the_empty_answer_back():
    assert ask(Model("a", ""), Model("b", RuntimeError("503"))).content == ""


def test_an_empty_answer_is_not_cached():
    assert ask(Model("a", ""), agent="research").content == ""
    assert ask(Model("a", "đây"), agent="research").content == "đây"


def test_a_tool_call_without_text_is_an_answer():
    call = AIMessage("", tool_calls=[{"name": "t", "args": {}, "id": "1"}])
    second = Model("b", "x")
    assert ask(Model("a", call), second).tool_calls and second.asked == 0


def test_an_older_ledger_gets_the_new_columns(tmp_path):
    path = tmp_path / "usage.sqlite3"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE calls (id INTEGER PRIMARY KEY, ts REAL NOT NULL, day TEXT NOT NULL, agent TEXT, model TEXT, "
                   "input_tokens INTEGER, output_tokens INTEGER, cached INTEGER DEFAULT 0, ok INTEGER DEFAULT 1)")
        db.execute("INSERT INTO calls(ts, day, model) VALUES (1, ?, 'cũ')", (usage.quota_day(),))
    db.close()
    ledger = usage.UsageLedger(path)
    assert ledger.problems() == []
    ledger.record("chat", "m", 0, 0, ok=False, seconds=1.5, problem="x")
    assert [r["seconds"] for r in ledger.problems()] == [1.5]


def test_logs_of_the_last_five_runs_stay(tmp_path):
    log = tmp_path / "telegram.log"
    for n in range(8):
        log.write_text(str(n), encoding="utf-8")
        service._rotate(log)
    assert [log.with_suffix(f".log.{n}").read_text(encoding="utf-8") for n in range(1, 6)] == list("76543")
    assert len(list(tmp_path.iterdir())) == 5
