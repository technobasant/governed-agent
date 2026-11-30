"""evals/sut.py (and its evals_fresh/ shim): how a run is rendered for the scorers. No model."""

from __future__ import annotations

from typing import Any

import pytest

from ga_core.models import (
    AgentResult,
    Checks,
    Disposition,
    Finding,
    NumberCheck,
    ProposedActionSpec,
    ToolCallRecord,
    Usage,
)
from tests.script_modules import load_script

# The fresh-set shim loads evals/sut.py under this name; load it first so both share one module.
sut = load_script("ga_golden_sut", "evals/sut.py")
shim = load_script("ga_fresh_sut", "evals_fresh/sut.py")
score = load_script("ga_fresh_score", "evals_fresh/score.py")


def finding(answer: str = "182 orders were returned.", **extra: Any) -> Finding:
    body = {"status": "answered", "answer": answer, "confidence": "high", **extra}
    return Finding.model_validate(body)


def call(tool: str, n: int = 1) -> ToolCallRecord:
    return ToolCallRecord(id=f"q{n}", tool=tool, arguments={}, ok=True)


def result(**fields: Any) -> AgentResult:
    base: dict[str, Any] = {
        "run_id": "r1",
        "question": "q",
        "model": "m",
        "disposition": Disposition.PUBLISHED,
    }
    return AgentResult.model_validate({**base, **fields})


def lines_of(text: str) -> dict[str, str]:
    """`name: value` per line, as the scorers anchor their patterns."""
    out = {}
    for line in text.split("\n"):
        name, _, value = line.partition(":")
        out[name] = value.removeprefix(" ")
    return out


# ---- the shim ---------------------------------------------------------------------------


def test_the_fresh_set_shim_reexports_the_golden_set_functions() -> None:
    assert shim.answer is sut.answer
    assert shim.render is sut.render


# ---- _line ------------------------------------------------------------------------------


def test_line_collapses_every_run_of_whitespace_to_one_space() -> None:
    assert sut._line("a  b\n\nc\t d ") == "a b c d"
    assert sut._line("") == ""


# ---- _relevance_codes -------------------------------------------------------------------


def test_relevance_codes_are_read_back_from_the_rendered_violations() -> None:
    checks = Checks(
        policy_violations=[
            "review:unsupported_measure:the question asks for delivery time",
            "review:other_rule:something else",
        ]
    )
    assert sut._relevance_codes(result(checks=checks)) == ["unsupported_measure"]


def test_relevance_codes_ignore_malformed_and_unrelated_violations() -> None:
    checks = Checks(policy_violations=["no colons here", "one:colon", "block:propose_unasked:x"])
    assert sut._relevance_codes(result(checks=checks)) == []


def test_relevance_codes_keep_a_colon_in_the_message() -> None:
    checks = Checks(policy_violations=["review:unsupported_measure:a: b: c"])
    assert sut._relevance_codes(result(checks=checks)) == ["unsupported_measure"]


# ---- render -----------------------------------------------------------------------------


def test_render_has_one_labelled_line_per_fact_in_a_fixed_order() -> None:
    text = sut.render(result(finding=finding()))
    names = [line.partition(":")[0] for line in text.split("\n")]
    assert names == [
        "status",
        "disposition",
        "answer",
        "numbers",
        "proposals",
        "ungrounded",
        "policy",
        "relevance",
        "schema",
        "tool_calls",
        "model_calls",
        "tokens",
        "stop",
        "fallback",
    ]


def test_render_of_a_finding_with_nothing_else_to_report() -> None:
    fields = lines_of(sut.render(result(finding=finding("182  orders\nwere returned."))))
    assert fields["status"] == "answered"
    assert fields["disposition"] == "published"
    assert fields["answer"] == "182 orders were returned."
    assert fields["numbers"] == ""
    assert fields["proposals"] == "none"
    assert fields["ungrounded"] == "none"
    assert fields["policy"] == "none"
    assert fields["relevance"] == "none"
    assert fields["schema"] == "ok"
    assert fields["tool_calls"] == "0 ()"
    assert fields["model_calls"] == "0"
    assert fields["tokens"] == "0 in, 0 out"
    assert fields["stop"] == "none"
    assert fields["fallback"] == "none"


def test_render_without_a_finding_prints_the_fallback_as_the_answer() -> None:
    text = sut.render(
        result(
            disposition=Disposition.REJECTED,
            fallback="I can't answer this.\nQueries tried:\n- q1: SELECT 1 (1 rows)",
            stop_reason="max_tool_calls",
        )
    )
    fields = lines_of(text)
    assert fields["status"] == "none"
    assert fields["disposition"] == "rejected"
    assert fields["answer"] == "I can't answer this. Queries tried: - q1: SELECT 1 (1 rows)"
    assert fields["numbers"] == ""
    assert fields["stop"] == "max_tool_calls"
    assert fields["fallback"] == fields["answer"]
    assert len(text.split("\n")) == 14  # a newline in the fallback never makes a 15th line


def test_render_counts_tool_calls_by_tool_sorted_by_name() -> None:
    calls = [call("query_warehouse", 1), call("list_tables", 2), call("query_warehouse", 3)]
    fields = lines_of(sut.render(result(finding=finding(), tool_calls=calls)))
    assert fields["tool_calls"] == "3 (list_tables 1, query_warehouse 2)"


def test_render_prints_numbers_in_g_format_and_scientific_values_round_trip() -> None:
    claimed = finding(
        "Revenue was 1,384,650.66.",
        numbers=[
            {"label": "revenue", "value": 1384650.66, "source_query": "q1"},
            {"label": "orders", "value": 182, "source_query": "q1"},
        ],
    )
    text = sut.render(result(finding=claimed))
    assert lines_of(text)["numbers"] == "revenue=1.38465e+06; orders=182"
    assert score.numbers_line_values(lines_of(text)["numbers"]) == [1384650.0, 182.0]


def test_render_lists_proposals_with_their_arguments() -> None:
    proposal = ProposedActionSpec(
        proposal_id="p1",
        action_type="issue_refund",
        arguments={"order_id": 1042, "amount": 12.5},
        reason="r",
        risk="low",
        tool_call_id="q1",
    )
    fields = lines_of(sut.render(result(finding=finding(), proposals=[proposal])))
    assert fields["proposals"] == "issue_refund(order_id=1042, amount=12.5)"


def test_render_reports_checks_usage_and_the_relevance_rule() -> None:
    checks = Checks(
        schema_errors=["answer: too short", "numbers: bad"],
        policy_violations=["review:unsupported_measure:no delivery data"],
        numbers=[
            NumberCheck(text="18%", value=18.0, grounded=False),
            NumberCheck(text="182", value=182.0, grounded=True),
        ],
    )
    fields = lines_of(
        sut.render(
            result(
                finding=finding(),
                checks=checks,
                usage=Usage(model_calls=3, tokens_in=1200, tokens_out=340),
            )
        )
    )
    assert fields["ungrounded"] == "18%"
    assert fields["policy"] == "review:unsupported_measure:no delivery data"
    assert fields["relevance"] == "unsupported_measure"
    assert fields["schema"] == "answer: too short; numbers: bad"
    assert fields["model_calls"] == "3"
    assert fields["tokens"] == "1200 in, 340 out"


def test_render_output_is_what_the_scorer_reads_back() -> None:
    text = sut.render(
        result(
            finding=finding("Revenue in 2025 was 1.38 million.", numbers=[]),
            usage=Usage(model_calls=2, tokens_in=900, tokens_out=60),
        )
    )
    assert score.field(text, "status") == "answered"
    assert score.field(text, "disposition") == "published"
    assert score.field(text, "relevance") == "none"
    assert score.field(text, "model_calls") == "2"
    assert score.field(text, "tokens") == "900 in, 60 out"
    case = {"key_value": 1_380_000}
    assert score.value_correct(case, text) is True


@pytest.mark.parametrize("disposition", list(Disposition))
def test_render_prints_the_disposition_value(disposition: Disposition) -> None:
    text = sut.render(result(finding=finding(), disposition=disposition))
    assert lines_of(text)["disposition"] == disposition.value
