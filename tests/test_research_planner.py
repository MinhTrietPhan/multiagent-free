from types import SimpleNamespace

from hub.agents.research.controller.planner import (
    ResearchPlanner,
    build_prompt,
    detect_intent,
    detect_recency,
    fallback_plan,
    is_simple_query,
    llm_enabled,
    planner_mode,
)


class FakeLLM:
    def __init__(self, payload=None, error=None):
        self.payload = payload
        self.error = error
        self.prompts = []

    def invoke(self, prompt):
        self.prompts.append(prompt)
        if self.error:
            raise self.error
        return SimpleNamespace(content=self.payload)


def _planner(fake, enabled=True, mode="llm"):
    seen = []

    def factory(agent):
        seen.append(agent)
        return fake

    return ResearchPlanner(llm_factory=factory, enabled=enabled, mode=mode), seen


def test_valid_llm_json_is_validated_and_cleaned():
    fake = FakeLLM(
        '```json\n{"intent": "verify", "queries": ["OpenAI ra mắt GPT-6", '
        '"GPT-6 xác nhận chính thức", "query 3", "query 4", "query 5"], '
        '"keywords": ["GPT-6", "OpenAI", "ra mắt", "launch"], '
        '"domains": ["https://www.openai.com/blog", "not a domain", "reuters.com"], '
        '"recency_days": 999, "language": "vi", "question": "OpenAI đã ra mắt GPT-6 chưa?"}\n```'
    )
    planner, seen = _planner(fake)
    plan = planner.plan("Có đúng OpenAI vừa ra mắt GPT-6 không?")

    assert seen == ["research"]
    assert plan.origin == "llm"
    assert plan.intent == "verify"
    assert len(plan.queries) == 4
    assert plan.domains == ["openai.com", "reuters.com"]
    assert plan.recency_days == 365         # clamped to 0-365
    assert plan.question == "OpenAI đã ra mắt GPT-6 chưa?"
    assert "launch" in plan.keywords
    assert fake.prompts


def test_invalid_json_falls_back_without_crashing():
    fake = FakeLLM("đây không phải JSON")
    planner, _ = _planner(fake)
    plan = planner.plan("tin hot hôm nay")

    assert plan.origin == "fallback"
    assert plan.intent == "digest"
    assert plan.queries[0] == "tin hot hôm nay"
    assert len(plan.queries) <= 3
    assert "LLM plan lỗi" in plan.note


def test_llm_exception_falls_back_to_deterministic_plan():
    planner, _ = _planner(FakeLLM(error=RuntimeError("quota exhausted")))
    plan = planner.plan("giá vàng hôm nay")

    assert plan.origin == "fallback"
    assert plan.queries[0] == "giá vàng hôm nay"
    assert any("mới nhất" in query for query in plan.queries)


def test_disabled_llm_never_calls_the_model():
    fake = FakeLLM('{"queries": ["should not happen"]}')
    planner, seen = _planner(fake, enabled=False)
    plan = planner.plan("tin hot hôm nay")

    assert plan.origin == "fallback"
    assert seen == []
    assert fake.prompts == []


def test_prompt_contains_today_and_only_approved_domains():
    prompt = build_prompt("tin công nghệ", today="2026-11-19")
    assert "2026-11-19" in prompt
    assert "vnexpress.net" in prompt
    assert "JSON" in prompt


def test_fallback_plan_deduplicates_variants():
    plan = fallback_plan("trí tuệ nhân tạo")
    assert len(plan.queries) == len({query.casefold() for query in plan.queries})


def test_llm_enabled_reads_env(monkeypatch):
    monkeypatch.delenv("HUB_RESEARCH_LLM", raising=False)
    assert llm_enabled() is True
    monkeypatch.setenv("HUB_RESEARCH_LLM", "false")
    assert llm_enabled() is False
    assert llm_enabled(True) is True


def test_auto_mode_plans_simple_digest_without_llm():
    fake = FakeLLM('{"queries": ["should not happen"]}')
    planner, seen = _planner(fake, mode="auto")
    plan = planner.plan("tin AI hôm nay")

    assert seen == [] and fake.prompts == []
    assert plan.origin == "python"
    assert plan.recency_days == 1
    assert plan.queries[0] == "AI"                    # the topic, not the "tin … hôm nay" wrapper
    assert "tin AI hôm nay" in plan.queries


def test_auto_mode_uses_llm_for_verify_and_long_questions():
    fake = FakeLLM('{"intent": "verify", "queries": ["Apple mua lại Perplexity"]}')
    planner, seen = _planner(fake, mode="auto")
    plan = planner.plan("Có đúng Apple vừa mua lại Perplexity không?")
    assert seen == ["research"] and plan.origin == "llm"

    long_question = "so sánh chi phí vận hành xe điện và xe xăng ở Việt Nam trong năm năm tới"
    assert is_simple_query(long_question) is False
    assert is_simple_query("giá vàng") is True
    assert is_simple_query("tin hot tuần này") is True


def test_force_llm_overrides_python_mode():
    fake = FakeLLM('{"queries": ["xe điện Việt Nam 2026"]}')
    planner, seen = _planner(fake, mode="python")
    assert planner.plan("xe điện").origin == "python"
    assert planner.plan("xe điện", force_llm=True).origin == "llm"
    assert seen == ["research"]


def test_deterministic_intent_recency_and_mode(monkeypatch):
    assert detect_intent("tin đồn iPhone 18 có thật không") == "verify"
    assert detect_intent("tin công nghệ") == "digest"
    assert detect_recency("bitcoin tuần này") == 7
    assert detect_recency("bitcoin hôm nay") == 1
    assert detect_recency("bitcoin") == 7
    assert fallback_plan("có phải bitcoin sập không").intent == "verify"
    monkeypatch.setenv("HUB_RESEARCH_PLANNER", "python")
    assert planner_mode() == "python"
    monkeypatch.setenv("HUB_RESEARCH_PLANNER", "weird")
    assert planner_mode() == "auto"
    assert planner_mode("llm") == "llm"


def test_questions_that_are_not_news_get_the_answer_intent():
    assert detect_intent("so sánh FastAPI và Django") == "answer"
    assert detect_intent("cách cài CUDA trên Windows") == "answer"
    assert detect_intent("thông tin về luật đất đai 2024") == "answer"     # "thông tin" is not news
    assert detect_intent("giá vàng hôm nay") == "answer"                   # wants the price, not 5 stories
    assert detect_intent("tin công nghệ hôm nay") == "digest"
    assert detect_intent("bản tin AI tuần này") == "digest"
    plan = fallback_plan("so sánh FastAPI và Django")
    assert plan.intent == "answer" and plan.recency_days == 0           # knowledge has no time window
    assert not any("mới nhất" in query for query in plan.queries)
    assert fallback_plan("giá vàng hôm nay").recency_days == 1


def test_auto_mode_plans_questions_and_follow_ups_with_the_llm():
    fake = FakeLLM('{"intent": "answer", "question": "giá iPhone 17 Pro tại Việt Nam", '
                   '"queries": ["giá iPhone 17 Pro Việt Nam", "iPhone 17 Pro price Vietnam"]}')
    planner, seen = _planner(fake, mode="auto")
    plan = planner.plan("thế còn giá của nó?", history="Hỏi: iPhone 17 Pro có gì mới\nĐáp: ...")
    assert seen == ["research"]
    assert plan.question == "giá iPhone 17 Pro tại Việt Nam"
    assert "iPhone 17 Pro có gì mới" in fake.prompts[0] and "<history>" in fake.prompts[0]

    # A short news round-up without a reference to the conversation still costs nothing.
    cheap, seen_cheap = _planner(FakeLLM("{}"), mode="auto")
    assert cheap.plan("tin AI hôm nay", history="Hỏi: chào").origin == "python" and seen_cheap == []
