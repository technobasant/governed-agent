from __future__ import annotations

import itertools

import pytest

from ga_agent.policy import Violation, check_policy, route
from ga_agent.relevance import check_relevance
from ga_core.models import (
    Checks,
    Disposition,
    Finding,
    NumberCheck,
    ProposedActionSpec,
    ToolCallRecord,
)

QUERY = ToolCallRecord(
    id="q1",
    tool="query_warehouse",
    arguments={"sql": "SELECT 1"},
    ok=True,
    result={"ok": True, "rows": [[1]], "row_count": 1, "truncated": False},
)
PROPOSAL = ProposedActionSpec(
    proposal_id="prop_x",
    action_type="issue_refund",
    arguments={"order_id": 1},
    reason="asked",
    risk="high",
    tool_call_id="q2",
)


def answered(answer: str = "There were 742.", **kw: object) -> Finding:
    return Finding.model_validate(
        {"status": "answered", "answer": answer, "confidence": "high", **kw}
    )


def codes(violations: list[Violation]) -> list[str]:
    return [v.code for v in violations]


def test_a_clean_finding_has_no_violations() -> None:
    assert check_policy(answered(), [QUERY], [], None) == []


@pytest.mark.parametrize(
    "answer",
    ["The top customer is ada.archer12@example.test.", "Call them on +00 555 000123."],
)
def test_contact_details_block_the_finding(answer: str) -> None:
    violations = check_policy(answered(answer), [QUERY], [], None)
    assert codes(violations) == ["personal_data"]
    assert violations[0].severity == "block"


@pytest.mark.parametrize(
    "answer",
    [
        "I have issued a refund of 50 USD.",
        "The refund was processed.",
        "We've flagged supplier 3.",
        "The metric has been updated.",
    ],
)
def test_claiming_a_side_effect_is_held(answer: str) -> None:
    assert "claims_side_effect" in codes(check_policy(answered(answer), [QUERY], [], None))


def test_other_review_rules() -> None:
    truncated = QUERY.model_copy(update={"result": {**(QUERY.result or {}), "truncated": True}})
    found = codes(check_policy(answered(confidence="low"), [truncated], [PROPOSAL], "timeout"))
    assert found == ["partial_results", "budget_exhausted", "proposes_action", "low_confidence"]
    assert codes(check_policy(answered(), [], [], None)) == ["unbacked_answer"]


def test_routing() -> None:
    ok = answered()
    grounded = Checks(numbers=[NumberCheck(text="742", value=742, grounded=True)])
    ungrounded = Checks(numbers=[NumberCheck(text="18%", value=18, grounded=False)])
    review = [Violation("x", "y", "review")]
    block = [Violation("x", "y", "block")]
    assert route(ok, grounded, []) is Disposition.PUBLISHED
    assert route(ok, ungrounded, []) is Disposition.HELD_FOR_REVIEW
    assert route(ok, grounded, review) is Disposition.HELD_FOR_REVIEW
    assert route(ok, grounded, block) is Disposition.REJECTED
    assert route(None, Checks(schema_errors=["bad"]), []) is Disposition.REJECTED
    assert route(None, Checks(), []) is Disposition.UNANSWERABLE
    unanswerable = Finding(status="unanswerable", answer="No data.", confidence="low")
    assert route(unanswerable, Checks(), []) is Disposition.UNANSWERABLE
    assert route(unanswerable, Checks(), [Violation("budget_exhausted", "y", "review")]) is (
        Disposition.UNANSWERABLE
    )
    claimed = [Violation("claims_side_effect", "y", "review")]
    assert route(unanswerable, Checks(), claimed) is Disposition.HELD_FOR_REVIEW
    assert Violation("a", "b", "review").render() == "review:a: b"


# --- R1 `unsupported_measure` against the other rules --------------------------------------
#
# R1 is severity "review": on its own it can only hold a finding, never reject or publish it.
# These pin how route() combines it with everything else.

GROUNDED = Checks(numbers=[NumberCheck(text="742", value=742, grounded=True)])
UNGROUNDED = Checks(numbers=[NumberCheck(text="18%", value=18, grounded=False)])
ASKS_FOR_DELIVERY_TIME = "How many days does delivery take on average?"


def r1_violations(finding: Finding) -> list[Violation]:
    found = check_relevance(finding, ASKS_FOR_DELIVERY_TIME)
    assert codes(found) == ["unsupported_measure"]
    assert found[0].severity == "review"
    return found


def test_r1_alone_holds_an_answered_finding() -> None:
    ok = answered()
    assert route(ok, GROUNDED, r1_violations(ok)) is Disposition.HELD_FOR_REVIEW


def test_r1_with_a_block_violation_is_rejected() -> None:
    leaky = answered("Delivery takes 4 days; ask ada.archer12@example.test.")
    violations = [*check_policy(leaky, [QUERY], [], None), *r1_violations(leaky)]
    assert codes(violations) == ["personal_data", "unsupported_measure"]
    assert route(leaky, GROUNDED, violations) is Disposition.REJECTED
    # the order of the violations does not matter
    assert route(leaky, GROUNDED, violations[::-1]) is Disposition.REJECTED


def test_r1_with_ungrounded_numbers_is_held() -> None:
    ok = answered()
    assert route(ok, UNGROUNDED, r1_violations(ok)) is Disposition.HELD_FOR_REVIEW


def test_r1_with_a_claimed_side_effect_is_held() -> None:
    claimed = answered("The refund was processed, and delivery takes 4 days.")
    violations = [*check_policy(claimed, [QUERY], [], None), *r1_violations(claimed)]
    assert codes(violations) == ["claims_side_effect", "unsupported_measure"]
    assert route(claimed, GROUNDED, violations) is Disposition.HELD_FOR_REVIEW


def test_r1_with_a_proposed_action_is_held() -> None:
    ok = answered()
    violations = [*check_policy(ok, [QUERY], [PROPOSAL], None), *r1_violations(ok)]
    assert codes(violations) == ["proposes_action", "unsupported_measure"]
    assert route(ok, GROUNDED, violations) is Disposition.HELD_FOR_REVIEW


def test_r1_does_not_fire_on_an_unanswerable_finding() -> None:
    # The honest "we do not hold that" is not a proxy; R1 only judges answered findings.
    no_data = Finding(
        status="unanswerable", answer="We do not hold delivery dates.", confidence="low"
    )
    assert check_relevance(no_data, ASKS_FOR_DELIVERY_TIME) == []


def test_an_unanswerable_finding_stays_unanswerable_unless_a_person_must_see_it() -> None:
    # R1 never reaches route() on an unanswerable finding (see above), so this pins what route
    # would do if it did: `unsupported_measure` is not in _SEEN_BY_A_PERSON.
    no_data = Finding(status="unanswerable", answer="No data.", confidence="low")
    r1 = [Violation("unsupported_measure", "y", "review")]
    assert route(no_data, Checks(), r1) is Disposition.UNANSWERABLE
    for seen in ("claims_side_effect", "proposes_action"):
        both = [*r1, Violation(seen, "y", "review")]
        assert route(no_data, Checks(), both) is Disposition.HELD_FOR_REVIEW


@pytest.mark.parametrize("status", ["answered", "unanswerable"])
@pytest.mark.parametrize(
    "checks", [Checks(), GROUNDED, UNGROUNDED], ids=["empty", "ok", "ungrounded"]
)
def test_r1_can_never_reject_or_publish(status: str, checks: Checks) -> None:
    finding = Finding.model_validate(
        {"status": status, "answer": "Four days.", "confidence": "high"}
    )
    review_codes = ["claims_side_effect", "proposes_action", "partial_results", "low_confidence"]
    for n in range(len(review_codes) + 1):
        for others in itertools.combinations(review_codes, n):
            violations = [Violation("unsupported_measure", "y", "review")]
            violations += [Violation(code, "y", "review") for code in others]
            assert route(finding, checks, violations) in (
                Disposition.HELD_FOR_REVIEW,
                Disposition.UNANSWERABLE,
            ), (status, others)
