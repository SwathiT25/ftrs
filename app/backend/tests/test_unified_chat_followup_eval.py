"""Follow-up evaluation set for unified chat conversation state (T1).

fixtures/unified_chat_followups.jsonl holds real follow-up turns from unified_chat_turns (05-21/10/2026),
de-identified: no session/turn/owner ids, no source content (titles, text, URLs), only the user's own
questions, the mode, the turn status and how many items were returned. Each case records what the current
pipeline did (``baseline``) and what the conversation-state resolver should do (``expected``).

``score()`` is the harness: it compares any resolver's predictions with ``expected``. The baseline is scored
from its recorded behaviour, so it is reproducible offline; the new resolver is scored the same way in T7.
"""
import json
import re
from collections import Counter
from pathlib import Path

FIXTURE = Path(__file__).parent / "fixtures" / "unified_chat_followups.jsonl"

CATEGORIES = {"continuation", "refinement", "pronoun", "topic_switch", "partial_resume", "answer_from_ledger"}
ACTIONS = {"new", "refine", "continue", "expand", "answer_from_ledger", "clarify"}
BEHAVIOURS = {"clarified", "resolved", "lost_reference", "re_searched", "merged_goals", "new_search"}

# What each recorded baseline behaviour amounts to as a resolver action. "resolved" means the planner rewrote
# the follow-up correctly but still re-planned from scratch, so it matches refine/expand/new by outcome;
# "re_searched" ran a fresh search where the expected action needed none (or a resume).
_BASELINE_AS_ACTION = {"clarified": "clarify", "lost_reference": "new", "re_searched": "new",
                       "merged_goals": "new", "new_search": "new"}

_UUID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I)
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
_URL = re.compile(r"https?://|www\.", re.I)


def load_cases():
    return [json.loads(line) for line in FIXTURE.read_text(encoding="utf-8").splitlines() if line.strip()]


def baseline_predictions(cases):
    out = {}
    for case in cases:
        behaviour = case["baseline"]["behaviour"]
        # A correct rewrite is credited with the expected action; everything else maps to what actually ran.
        out[case["id"]] = case["expected"]["action"] if behaviour == "resolved" else _BASELINE_AS_ACTION[behaviour]
    return out


def score(cases, predictions):
    """{category: (correct, total)} plus "all"; a prediction is an action name, or a dict with "action"."""
    per = Counter()
    hit = Counter()
    for case in cases:
        pred = predictions.get(case["id"])
        action = pred.get("action") if isinstance(pred, dict) else pred
        expected = case["expected"]
        ok = action == expected["action"]
        # Structured predictions must also match every reference/payload the case pins: goal, diff, source.
        if ok and isinstance(pred, dict):
            ok = all(pred.get(key) == expected[key] for key in ("goal", "diff", "source") if key in expected)
        for key in (case["category"], "all"):
            per[key] += 1
            hit[key] += ok
    return {key: (hit[key], per[key]) for key in per}


def test_every_required_category_is_covered():
    seen = Counter(case["category"] for case in load_cases())
    assert set(seen) == CATEGORIES
    assert all(n >= 1 for n in seen.values())


def test_cases_are_well_formed():
    cases = load_cases()
    assert len({c["id"] for c in cases}) == len(cases)
    for case in cases:
        assert case["turns"], case["id"]
        assert case["expected"]["action"] in ACTIONS, case["id"]
        assert case["baseline"]["behaviour"] in BEHAVIOURS, case["id"]
        goal = case["expected"].get("goal")
        if goal is not None:  # goals point at an earlier turn: t1..tN
            assert re.fullmatch(r"t\d+", goal) and 1 <= int(goal[1:]) <= len(case["turns"]), case["id"]
        for turn in case["turns"]:
            assert set(turn) == {"query", "mode", "status", "returned"}, case["id"]
            assert turn["mode"] in {"news", "social", "hybrid"}, case["id"]


def test_fixture_holds_no_identifiers_or_source_content():
    raw = FIXTURE.read_text(encoding="utf-8")
    assert not _UUID.search(raw)
    assert not _EMAIL.search(raw)
    assert not _URL.search(raw)
    for case in load_cases():
        # Only the user's own words, statuses and counts: no answers, citations, titles or topics.
        for banned in ("answer", "citations", "dialogue_topics", "title", "owner", "session"):
            assert banned not in json.dumps(case["turns"]) and banned not in case["expected"], (case["id"], banned)


def test_baseline_is_reproducible():
    cases = load_cases()
    first = score(cases, baseline_predictions(cases))
    assert first == score(cases, baseline_predictions(cases))
    # Recorded 21/10/2026 from the live pipeline (intake -> planner, memory of questions only).
    assert first["all"] == (7, 16)
    assert first["continuation"] == (0, 2)
    assert first["answer_from_ledger"] == (0, 3)
    assert first["partial_resume"] == (0, 1)


def test_harness_rejects_a_wrong_diff_or_source():
    cases = [c for c in load_cases() if "diff" in c["expected"] or "source" in c["expected"]]
    assert cases
    wrong = {}
    for c in cases:
        pred = dict(c["expected"])
        if "diff" in pred:
            pred["diff"] = {"entity": "something else"}
        if "source" in pred:
            pred["source"] = "news"
        wrong[c["id"]] = pred
    assert score(cases, wrong)["all"] == (0, len(cases))


def test_fixture_redacts_account_handles():
    handles = set(re.findall(r"@(\w+)", FIXTURE.read_text(encoding="utf-8")))
    assert handles and all(re.fullmatch(r"handle_[a-j]", h) for h in handles)


def test_harness_scores_a_perfect_resolver_fully():
    cases = load_cases()
    perfect = {c["id"]: dict(c["expected"]) for c in cases}
    result = score(cases, perfect)
    assert result["all"] == (len(cases), len(cases))


# ---------------------------------------------------------------- T7: the new resolver path on the fixture

def _state_from_turns(turns):
    """A conversation state built through update_state from a case's prior turns (ids and counts only)."""
    from unified_chat.conversation_state import BranchUpdate, ItemRef, update_state

    state = None
    for index, turn in enumerate(turns, start=1):
        source = "news" if turn["mode"] == "news" else "social"
        if turn["status"] == "clarification_required":
            state = update_state(state, turn_index=index, standalone_query=f"turn {index}", mode=turn["mode"],
                                 sources=(source,), outcome="clarify")
            continue
        branches = [BranchUpdate(source=source, matched=turn["returned"], has_more=turn["status"] == "partial",
                                 cursor="c" if turn["status"] == "partial" else None,
                                 items=tuple(ItemRef(item_id=f"{source}:t{index}i{i}") for i in range(turn["returned"])))]
        state = update_state(state, turn_index=index, standalone_query=f"turn {index}", mode=turn["mode"],
                             sources=(source,), branches=branches)
    return state


def _resolve_with_fake_llm(case, output, mode=None):
    import asyncio
    from datetime import datetime, timezone
    from uuid import uuid4

    from unified_chat.budgets import RequestBudget
    from unified_chat.config import UnifiedConfig
    from unified_chat.contracts import RequestContext, TimeScope
    from unified_chat.conversation_state import model_summary
    from unified_chat.intake import IntakeAgent
    from unified_chat.llm import UnifiedYuktaLLM

    now = datetime(2026, 10, 21, 10, tzinfo=timezone.utc)
    context = RequestContext(owner_id="1", submitted_query=case["followup"]["query"], mode=mode or case["followup"]["mode"],
                             request_id=uuid4(), as_of=now, scope=TimeScope(as_of=now, strict=False, mode="intake_pending"),
                             deadline=10**12)
    calls = []

    def model(prompt, tokens):
        calls.append(prompt)
        return json.dumps(output)

    summary = model_summary(_state_from_turns(case["turns"]))
    agent = IntakeAgent(UnifiedYuktaLLM(config=UnifiedConfig(enabled=True), offline_call=model))
    decision = asyncio.run(agent.assess(context, [], RequestBudget(), state_summary=summary))
    assert len(calls) == 1  # the resolver is the existing intake call
    return decision


def _prediction(decision):
    """What the resolver decided, in the harness's terms (goals are named t<turn>; goal g<n> is turn n)."""
    action = "clarify" if decision.action == "clarify" else (decision.followup_action or "new")
    pred = {"action": action}
    if decision.goal_id:
        pred["goal"] = "t" + decision.goal_id[1:]
        pred["diff"] = decision.diff
    if decision.expand_source:
        pred["source"] = decision.expand_source
    return pred


def _model_output(expected):
    out = {"action": "retrieve", "time_mode": "open", "followup_action": expected["action"]}
    if "goal" in expected:
        out["goal_id"] = "g" + expected["goal"][1:]
    if "diff" in expected:
        out["diff"] = expected["diff"]
    if "source" in expected:
        out["expand_source"] = expected["source"]
    return out


def test_resolver_accepts_the_expected_structured_action_for_every_fixture_case():
    cases = load_cases()
    predictions = {}
    for case in cases:
        expected = case["expected"]
        pred = _prediction(_resolve_with_fake_llm(case, _model_output(expected)))
        # score() compares diff/source only where the case pins them
        predictions[case["id"]] = {k: v for k, v in pred.items() if k in ("action", "goal", "diff", "source")
                                   and (k in expected or k == "action")}
    result = score(cases, predictions)
    assert result["all"] == (len(cases), len(cases)), result
    assert all(done == total for done, total in result.values())


def test_resolver_maps_invalid_references_instead_of_executing_them():
    from unified_chat.followups import SOURCE_NOT_AVAILABLE, UNRESOLVED_REFERENCE

    by_id = {c["id"]: c for c in load_cases()}
    # continue / ledger on a goal that does not exist -> fixed clarification, never a search on a guess
    for case_id, action in (("cont-01", "continue"), ("led-01", "answer_from_ledger")):
        decision = _resolve_with_fake_llm(by_id[case_id], {"action": "retrieve", "time_mode": "open", "followup_action": action, "goal_id": "g9"})
        assert _prediction(decision)["action"] == "clarify" and decision.answer_markdown == UNRESOLVED_REFERENCE
    # refine of an unknown goal -> the message is run as a new request
    decision = _resolve_with_fake_llm(by_id["ref-01"], {"action": "retrieve", "time_mode": "open", "followup_action": "refine", "goal_id": "g9", "diff": {"entity": "x"}})
    assert _prediction(decision) == {"action": "new"}
    # expand to a source the follow-up's chat mode does not authorize
    decision = _resolve_with_fake_llm(by_id["exp-02"], _model_output(by_id["exp-02"]["expected"]), mode="news")
    assert _prediction(decision)["action"] == "clarify" and decision.answer_markdown == SOURCE_NOT_AVAILABLE
    # a diff with unknown keys / out-of-range values loses them and then no longer matches the pinned diff
    out = _model_output(by_id["cont-02"]["expected"])
    out["diff"] = {"limit": 2, "evil": "x"}
    assert _prediction(_resolve_with_fake_llm(by_id["cont-02"], out))["diff"] == {"limit": 2}
    out["diff"] = {"limit": 9999}
    assert _prediction(_resolve_with_fake_llm(by_id["cont-02"], out))["diff"] == {}
    assert score([by_id["cont-02"]], {"cont-02": _prediction(_resolve_with_fake_llm(by_id["cont-02"], out))})["all"] == (0, 1)
