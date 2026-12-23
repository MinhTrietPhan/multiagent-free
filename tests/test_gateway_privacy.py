"""P1: LLM gateway (redaction, cooldowns, limits, cache, ledger) and private paths."""
import json

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from pydantic import BaseModel

from hub import usage
from hub.model_router import ModelRouter, UsageTracker, cooldown_seconds
from hub.privacy import Redactor, has_placeholder, is_private_path, is_secret_path

# Fake key, assembled at runtime so secret scanners (GitHub push protection) do not flag the source.
GOOGLE_KEY = "AI" + "za" + "SyA" + "1234567890abcdefghijklmnopqrstuv"
SOURCE = f'''API_KEY = "{GOOGLE_KEY}"
password = "hunter2pass"
db = "postgres://admin:s3cr3t@db.local:5432/x"
tokenizer = "bert-base-uncased"
contact: someone@gmail.com, git@github.com:org/repo.git
'''


class Answer(BaseModel):
    text: str
    items: list[str] = []


class FakeModel:
    """Records what it was sent; answers by echoing the first placeholder it saw."""

    def __init__(self, name="gemini-test", reply=None, error=None):
        self.model = name
        self.sent = []
        self.reply = reply
        self.error = error

    def _answer(self, data):
        self.sent.append(data)
        if self.error:
            raise self.error
        text = data if isinstance(data, str) else "\n".join(str(m.content) for m in data)
        return self.reply if self.reply is not None else text

    def invoke(self, data, **kwargs):
        return AIMessage(content=self._answer(data), usage_metadata={"input_tokens": 11, "output_tokens": 7,
                                                                     "total_tokens": 18})

    def with_structured_output(self, schema, include_raw=False):
        model = self

        class Runnable:
            def invoke(self, data, **kwargs):
                text = model._answer(data)
                parsed = schema(text=text, items=[text[:40]])
                raw = AIMessage(content="", usage_metadata={"input_tokens": 20, "output_tokens": 5, "total_tokens": 25})
                return {"raw": raw, "parsed": parsed, "parsing_error": None} if include_raw else parsed
        return Runnable()


# ----------------------------------------------------------------------------- redactor
def test_redactor_hides_secrets_and_restores_them():
    redactor = Redactor(enabled=True)
    out = redactor.redact(SOURCE)
    assert GOOGLE_KEY not in out and "hunter2pass" not in out and "s3cr3t" not in out
    assert "someone@gmail.com" not in out
    assert "bert-base-uncased" in out            # ordinary config values stay readable
    assert "git@github.com" in out               # git remotes are not e-mail addresses
    assert redactor.restore(out) == SOURCE
    assert redactor.counts["KEY"] == 1 and redactor.counts["SECRET"] >= 1


def test_same_value_gets_same_placeholder():
    redactor = Redactor(enabled=True)
    out = redactor.redact(f"a={GOOGLE_KEY}\nb={GOOGLE_KEY}")
    assert out.count("⟦KEY_1⟧") == 2


def test_redaction_can_be_disabled(monkeypatch):
    monkeypatch.setenv("HUB_REDACT", "false")
    assert Redactor().redact(SOURCE) == SOURCE


def test_extra_terms_are_redacted(monkeypatch):
    monkeypatch.setenv("HUB_REDACT_TERMS", "Công ty ABC;Dự án Mật")
    redactor = Redactor()
    out = redactor.redact("Báo cáo cho công ty abc về Dự án Mật")
    assert "abc" not in out.lower() and "Mật" not in out
    assert redactor.restore(out) == "Báo cáo cho công ty abc về Dự án Mật"


def test_home_path_is_redacted(monkeypatch, tmp_path):
    monkeypatch.setenv("HUB_WORKSPACE_ROOTS", str(tmp_path))
    redactor = Redactor()
    text = f"file at {tmp_path / 'proj' / 'a.py'} and C:\\Users\\someone\\x"
    out = redactor.redact(text)
    assert str(tmp_path) not in out and "someone" not in out
    assert redactor.restore(out) == text


# ----------------------------------------------------------------------------- paths
def test_private_paths_from_env_and_hubignore(monkeypatch, tmp_path):
    (tmp_path / ".hubignore").write_text("# comment\ndata/\nnotes/private/**\n*.sqlite\n", encoding="utf-8")
    monkeypatch.setenv("HUB_PRIVATE_GLOBS", "clients/*.csv")
    assert is_private_path("data/raw/x.csv", tmp_path)
    assert is_private_path("notes/private/a.md", tmp_path)
    assert is_private_path("db/app.sqlite", tmp_path)
    assert is_private_path("clients/list.csv", tmp_path)
    assert is_private_path(".env", tmp_path)
    assert not is_private_path("src/data_loader.py", tmp_path)
    assert not is_private_path("notes/public.md", tmp_path)
    assert is_secret_path("config/secrets.yaml") and not is_secret_path("src/secret_utils.py")


def test_qa_tools_never_read_or_search_secret_files(tmp_path):
    from hub.agents.qa.tools import read_file_content
    from hub.tools.builtin import search_project
    (tmp_path / ".env").write_text(f"GOOGLE_API_KEY={GOOGLE_KEY}\n", encoding="utf-8")
    (tmp_path / ".hubignore").write_text("private/\n", encoding="utf-8")
    (tmp_path / "private").mkdir()
    (tmp_path / "private" / "plan.md").write_text("GOOGLE_API_KEY plan\n", encoding="utf-8")
    (tmp_path / "app.py").write_text("import os\nKEY = os.getenv('GOOGLE_API_KEY')\n", encoding="utf-8")
    assert read_file_content(str(tmp_path), ".env") is None
    assert read_file_content(str(tmp_path), "private/plan.md") is None
    hits = search_project(str(tmp_path), "GOOGLE_API_KEY")
    assert "app.py" in hits and ".env" not in hits and "private/" not in hits and GOOGLE_KEY not in hits


# ----------------------------------------------------------------------------- gateway
def test_gateway_redacts_prompt_and_restores_text_answer():
    model = FakeModel()
    router = ModelRouter([model], tracker=UsageTracker(), agent="qa")
    result = router.invoke([SystemMessage("rules"), HumanMessage(SOURCE)])
    sent = "\n".join(str(m.content) for m in model.sent[0])
    assert GOOGLE_KEY not in sent and "hunter2pass" not in sent
    assert GOOGLE_KEY in result.content            # the echo comes back restored
    assert not has_placeholder(result.content)


def test_gateway_restores_structured_answer_and_counts_tokens():
    model = FakeModel()
    tracker = UsageTracker()
    router = ModelRouter([model], tracker=tracker, agent="code")
    result = router.with_structured_output(Answer).invoke(f"key {GOOGLE_KEY}")
    assert GOOGLE_KEY not in model.sent[0]
    assert result.text == f"key {GOOGLE_KEY}" and result.items[0].startswith("key AIza")
    assert tracker.turn_calls == 1 and tracker.turn_input_tokens == 20 and tracker.turn_output_tokens == 5
    assert "1 lần gọi" in tracker.turn_summary()


def test_ledger_and_egress_log_never_store_secrets(monkeypatch):
    monkeypatch.setenv("HUB_EGRESS_LOG_FULL", "true")
    router = ModelRouter([FakeModel(reply="ok")], tracker=UsageTracker(), agent="qa")
    router.invoke(SOURCE)
    entries = usage.read_egress()
    assert entries and entries[-1]["agent"] == "qa" and entries[-1]["redactions"]["KEY"] == 1
    assert GOOGLE_KEY not in json.dumps(entries)
    rows = usage.UsageLedger().summary()
    assert rows and rows[0][0] == "qa" and rows[0][2] == 1
    assert "qa" in usage.usage_report()
    assert "KEY×1" in usage.privacy_report()


def test_research_answers_are_cached():
    model = FakeModel(reply='{"intent": "digest"}')
    router = ModelRouter([model], tracker=UsageTracker(), agent="research")
    first = router.invoke("plan: tin AI hôm nay")
    second = router.invoke("plan: tin AI hôm nay")
    assert first.content == second.content and len(model.sent) == 1
    router.invoke("plan: khác")
    assert len(model.sent) == 2


def test_code_answers_are_not_cached():
    model = FakeModel(reply="x")
    router = ModelRouter([model], tracker=UsageTracker(), agent="code")
    router.invoke("same")
    router.invoke("same")
    assert len(model.sent) == 2


# ----------------------------------------------------------------------------- cooldowns & limits
def test_cooldowns_follow_gemini_hints():
    per_minute = RuntimeError("429 RESOURCE_EXHAUSTED. Please retry in 41.53s. quota_id: GenerateRequestsPerMinutePerProjectPerModel-FreeTier")
    per_day = RuntimeError("429 RESOURCE_EXHAUSTED quota_id: GenerateRequestsPerDayPerProjectPerModel-FreeTier retry_delay { seconds: 30 }")
    assert 40 <= cooldown_seconds(per_minute) <= 45
    assert cooldown_seconds(per_day) >= 60
    assert cooldown_seconds(RuntimeError("429 quota exceeded")) == 60
    assert cooldown_seconds(RuntimeError("503 service unavailable")) == 300          # overloaded: minutes, not seconds
    assert cooldown_seconds(RuntimeError("500 internal error")) == 30


def test_rate_minute_error_fails_over_without_hour_lock():
    tracker = UsageTracker()
    first = FakeModel("gemini-a", error=RuntimeError("429 RESOURCE_EXHAUSTED Please retry in 20s"))
    second = FakeModel("gemini-b", reply="ok")
    router = ModelRouter([first, second], tracker=tracker, agent="qa")
    assert router.invoke("hi").content == "ok"
    assert 0 < tracker.cooldown_left("gemini-a") <= 25


def test_limits_parse_and_rpm_wait():
    limits = usage.parse_limits("gemini-a:2rpm,100tpm,5rpd; gemini-b:10rpm")
    assert limits["gemini-a"] == usage.Limit(rpm=2, tpm=100, rpd=5)
    assert limits["gemini-b"].rpm == 10
    limiter = usage.RateLimiter(limits)
    assert limiter.wait_seconds("gemini-a", 10) == 0
    limiter.record("gemini-a", 10)
    limiter.record("gemini-a", 10)
    assert limiter.wait_seconds("gemini-a", 10) > 50          # 3rd request in the same minute
    assert usage.RateLimiter(limits).wait_seconds("gemini-a", 500) > 0  # bigger than TPM
    assert limiter.wait_seconds("unknown-model", 10) == 0      # no configured limit: never block


def test_daily_limit_skips_model(monkeypatch):
    monkeypatch.setenv("HUB_LIMITS", "gemini-a:1rpd")
    usage.UsageLedger().record("qa", "gemini-a", 5, 5)
    tracker = UsageTracker()
    first, second = FakeModel("gemini-a", reply="a"), FakeModel("gemini-b", reply="b")
    router = ModelRouter([first, second], tracker=tracker, agent="qa")
    assert router.invoke("hi").content == "b" and not first.sent
    assert tracker.is_cooling("gemini-a")


def test_all_models_cooling_gives_clear_error():
    tracker = UsageTracker()
    tracker.park("gemini-a", 100, "test")
    router = ModelRouter([FakeModel("gemini-a")], tracker=tracker)
    with pytest.raises(RuntimeError, match="đang nghỉ"):
        router.invoke("hi")


# ----------------------------------------------------------------------------- memory selection
def test_relevant_memory_keeps_only_related_entries():
    from hub.memory.store import relevant_memory
    notes = "\n".join(f"- ghi chú số {i} về chủ đề khác" for i in range(80)) + "\n- dùng pytest cho dự án bearing"
    picked = relevant_memory(notes, "chạy pytest cho bearing", budget=300)
    assert "pytest cho dự án bearing" in picked and len(picked) <= 300
    assert relevant_memory("- ngắn", "x", budget=300) == "- ngắn"


# ----------------------------------------------------------------------------- passwords without quotes
@pytest.mark.parametrize("text,secret", [
    ("Server=db1;Database=shop;User Id=sa;Password=Abc@12345;Encrypt=true", "Abc@12345"),
    ("Server=db1;Pwd=Ab#cd,12)x;Encrypt=true", "Ab#cd,12)x"),
    ("Server=db1;Password=onlyletters;", "onlyletters"),
    ("db:\n  user: app\n  password: hunter22xx\n  port: 5432", "hunter22xx"),
    ("  password: justwords", "justwords"),
    ("- api_key: k3y-of-mine  # test", "k3y-of-mine"),
    ("DB_PASSWORD=Abc12345 # prod", "Abc12345"),
    ("DB_PASSWORD=Ab#12345", "Ab#12345"),
    ("chạy với password=meocon99, rồi thử lại", "meocon99"),
    ("mật khẩu: meocon99 nhé", "meocon99"),
    ("curl 'https://example.com/a?token=abc123def&x=1'", "abc123def"),
])
def test_an_unquoted_password_is_hidden(text, secret):
    redactor = Redactor()
    safe = redactor.redact(text)
    assert secret not in safe and redactor.restore(safe) == text
    for kept in ("Server=db1", "port: 5432", "Encrypt=true", "# prod", "rồi thử lại"):
        assert kept not in text or kept in safe


@pytest.mark.parametrize("code", [
    "def login(user: str, password: string) -> Token:", "  password: string;", "token: Optional[str] = None", "    token: SecretStr", "  password: String",
    "client = Client(api_key=os.environ['KEY1'], secret=settings.secret2)", "token = tokens[0] if tokens else make_token2()", "if password == other1.password2:",
    "password: ${DB_PASSWORD}", "secret: ./keys/file1.pem", "Password must be 12345678 long", "access token: invalid signature", "token => token1x", "max_tokens=4096000",
])
def test_code_about_passwords_is_left_as_it_is(code):
    assert Redactor().redact(code + "\nx = 1") == code + "\nx = 1"


def test_hiding_a_value_keeps_the_lines_after_it():
    text = "import x\ntoken = load_from(x)  \n\n\npassword: hunter22xx\n\nDB_PASSWORD=Abc12345\n\n\nprint(1)\n"
    redactor = Redactor()
    safe = redactor.redact(text)
    assert safe.count("\n") == text.count("\n") and redactor.restore(safe) == text


@pytest.mark.parametrize("text", ["Server=a;Password=Ab(cd12;x=1", "password: Ab(cd[12"])
def test_a_password_with_a_bracket_is_not_taken_for_code(text):
    assert "cd" not in Redactor().redact(text)
