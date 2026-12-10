import asyncio
import json
from datetime import datetime, timezone
from uuid import uuid4

import pytest

from unified_chat.budgets import RequestBudget
from unified_chat.config import UnifiedConfig
from unified_chat.contracts import RequestContext, TimeScope
from unified_chat.intake import IntakeAgent, IntakeDecision
from unified_chat.llm import UnifiedYuktaLLM


def test_intake_research_keeps_slash_nouns_and_agent_resolved_time():
    now = datetime(2026, 10, 6, 15, tzinfo=timezone.utc)
    query = "Chinese military aircraft/PLAAF aircraft visiting Pakistan since Aug 2026"
    context = RequestContext(owner_id="1", submitted_query=query, mode="hybrid",
                             request_id=uuid4(), as_of=now,
                             scope=TimeScope(as_of=now, strict=False, mode="intake_pending"), deadline=10**12)
    prompts = []

    def model(prompt, tokens):
        prompts.append(prompt)
        return json.dumps({"action": "retrieve", "start_utc": "2026-07-31T18:30:00Z",
                           "end_utc": now.isoformat(), "strict": True, "time_mode": "since"})

    llm = UnifiedYuktaLLM(config=UnifiedConfig(enabled=True), offline_call=model)
    budget = RequestBudget()
    decision = asyncio.run(IntakeAgent(llm).assess(context, [], budget))
    assert decision.scope(now).start_utc == datetime(2026, 7, 31, 18, 30, tzinfo=timezone.utc)
    assert query in prompts[0]
    assert budget.model_attempts == 1
    assert budget.reserved_output_tokens == 400


def test_intake_requires_agent_written_answers_and_rejects_future_bounds():
    with pytest.raises(ValueError):
        IntakeDecision(action="clarify")
    as_of = datetime(2026, 10, 6, tzinfo=timezone.utc)
    decision = IntakeDecision(action="retrieve", start_utc=datetime(2027, 1, 1, tzinfo=timezone.utc))
    with pytest.raises(ValueError):
        decision.scope(as_of)


def test_intake_clamps_end_after_as_of_but_still_rejects_future_start():
    as_of = datetime(2026, 10, 6, 10, tzinfo=timezone.utc)
    month_end = datetime(2026, 10, 31, tzinfo=timezone.utc)
    clamped = IntakeDecision(
        action="retrieve", start_utc=datetime(2026, 10, 1, tzinfo=timezone.utc),
        end_utc=month_end, strict=True,
    ).scope(as_of)
    assert clamped.end_utc == as_of
    assert clamped.start_utc == datetime(2026, 10, 1, tzinfo=timezone.utc)
    # end-only future bound is clamped too; an end at/before as_of is untouched
    assert IntakeDecision(action="retrieve", end_utc=month_end).scope(as_of).end_utc == as_of
    earlier = datetime(2026, 10, 5, tzinfo=timezone.utc)
    assert IntakeDecision(action="retrieve", end_utc=earlier).scope(as_of).end_utc == earlier
    with pytest.raises(ValueError):  # start >= as_of
        IntakeDecision(action="retrieve", start_utc=as_of, end_utc=month_end).scope(as_of)
    with pytest.raises(ValueError):  # start >= clamped end
        IntakeDecision(
            action="retrieve", start_utc=datetime(2026, 10, 7, tzinfo=timezone.utc),
            end_utc=month_end,
        ).scope(as_of)


def test_intake_assess_survives_month_end_bound():
    now = datetime(2026, 10, 6, 15, tzinfo=timezone.utc)
    context = RequestContext(owner_id="1", submitted_query="events this month", mode="news",
                             request_id=uuid4(), as_of=now,
                             scope=TimeScope(as_of=now, strict=False, mode="intake_pending"), deadline=10**12)

    def model(prompt, tokens):
        return json.dumps({"action": "retrieve", "start_utc": "2026-10-01T00:00:00Z",
                           "end_utc": "2026-10-31T23:59:59Z", "strict": True, "time_mode": "explicit_range"})

    llm = UnifiedYuktaLLM(config=UnifiedConfig(enabled=True), offline_call=model)
    decision = asyncio.run(IntakeAgent(llm).assess(context, [], RequestBudget()))
    assert decision.scope(now).end_utc == now


def test_latest_request_with_start_at_as_of_uses_recent_window():
    # Live 2026-10-07: "which latest news are trending ... jammu and kashmir" -> the model set
    # start_utc == as_of (an empty window) and the turn failed with 502.
    import asyncio
    from datetime import datetime, timedelta, timezone
    from unified_chat.intake import IntakeAgent, IntakeDecision

    as_of = datetime(2026, 10, 7, 9, 44, 44, tzinfo=timezone.utc)

    class Cfg:
        recent_window_days = 90

    class LLM:
        config = Cfg()

        async def complete_json(self, prompt, schema, **kw):
            return IntakeDecision.model_validate_json(
                '{"action":"retrieve","start_utc":"2026-10-07T09:44:44Z","end_utc":"2026-10-07T09:44:44Z",'
                '"strict":false,"allow_day_precision":false,"time_mode":"default_recent"}')

    class Ctx:
        submitted_query = "which latest news are trending about jammu and kashmir"
        as_of = datetime(2026, 10, 7, 9, 44, 44, tzinfo=timezone.utc)

        class mode:
            value = "hybrid"

    decision = asyncio.run(IntakeAgent(LLM()).assess(context=Ctx(), memory=[], budget=None))
    scope = decision.scope(as_of)
    assert scope.start_utc == as_of - timedelta(days=90) and scope.end_utc is None and not scope.strict
