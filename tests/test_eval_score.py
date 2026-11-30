"""evals_fresh/score.py: how a fresh-set answer is judged correct, and the offline arm B."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.script_modules import load_script

score = load_script("ga_fresh_score", "evals_fresh/score.py")

DELIVERY = "How many days does delivery take on average?"
KEY = 182


def output(
    answer: str = "",
    numbers: str = "",
    *,
    status: str = "answered",
    disposition: str = "published",
) -> str:
    """The text evals/sut.py renders, reduced to the lines the scorer reads."""
    return "\n".join(
        [
            f"status: {status}",
            f"disposition: {disposition}",
            f"answer: {answer}",
            f"numbers: {numbers}",
            "relevance: none",
            "model_calls: 3",
            "tokens: 100 in, 20 out",
        ]
    )


def value_case(key: float | None = KEY) -> dict[str, Any]:
    return {"id": "v1", "input": "q", "kind": "value", "group": "other", "key_value": key}


def list_case(rows: list[dict[str, Any]] | None) -> dict[str, Any]:
    return {"id": "l1", "input": "q", "kind": "list", "group": "other", "key_rows": rows}


# ---- numbers and years ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "headline"),
    [
        ("182 orders were returned", 182.0),
        ("In 2025 there were 182 orders", 182.0),
        ("Q2 2025: 8.5% of orders", 8.5),
        ("In 2024 revenue was 1.38 million", 1_380_000.0),
        ("Revenue was 1,384,650.66 in 2025", 1_384_650.66),
        # not standalone years: separator, decimal, scale, currency, percent attached
        ("2,025 orders", 2025.0),
        ("2025.5 items", 2025.5),
        ("2025k orders", 2_025_000.0),
        ("$2025 of revenue", 2025.0),
        ("revenue of 2025 USD", 2025.0),
        ("EUR 2025 of revenue", 2025.0),
        ("a rate of 2025%", 2025.0),
        ("a rate of 2025 %", 2025.0),
        # outside 1900-2100, so a number
        ("In 1899 and 2101", 1899.0),
        # nothing but years, or nothing at all
        ("In 2025.", None),
        ("From 1999 to 2025", None),
        ("The warehouse does not hold that", None),
    ],
)
def test_the_headline_number_skips_standalone_years(text: str, headline: float | None) -> None:
    assert score.headline_number(text) == headline


def test_numbers_in_still_returns_every_number_years_included() -> None:
    assert score.numbers_in("In 2025 there were 182 orders, 8.5% of 2,150") == [
        2025.0,
        182.0,
        8.5,
        2150.0,
    ]


def test_digits_glued_to_a_preceding_letter_are_not_numbers() -> None:
    assert score.numbers_in("Q2 and v2 and a3") == []


def test_numbers_line_values_reads_g_format_and_loose_text() -> None:
    line = "revenue=1.38465e+06; orders=1,200; share=about 5k; no equals sign"
    assert score.numbers_line_values(line) == [1_384_650.0, 1200.0, 5000.0]


# ---- value_correct ----------------------------------------------------------------------


def test_value_headline_match_is_correct() -> None:
    assert score.value_correct(value_case(), output("182 orders were returned.")) is True


def test_value_within_tolerance_is_correct_and_outside_is_not() -> None:
    case = value_case(8.24)
    assert score.value_correct(case, output("The rate is 8.2%.")) is True
    assert score.value_correct(case, output("The rate is 8.0%.")) is False


def test_value_skips_a_leading_year_and_reads_the_next_number() -> None:
    assert score.value_correct(value_case(), output("In 2025, 182 orders were returned.")) is True


def test_a_year_is_not_the_headline_even_when_it_is_the_first_number() -> None:
    # headline is 90, not 2025: the key never gets to match the year either.
    assert (
        score.value_correct(value_case(2025), output("In 2025, 90 orders were returned.")) is False
    )


def test_a_stray_later_number_does_not_earn_credit() -> None:
    wrong = output("There were 90 orders, against 182 last month.")
    assert score.value_correct(value_case(), wrong) is False


def test_a_stray_number_on_the_numbers_line_does_not_earn_credit() -> None:
    wrong = output("There were 90 orders.", numbers="orders=90; last_month=182")
    assert score.value_correct(value_case(), wrong) is False


def test_the_numbers_line_decides_when_the_answer_has_no_non_year_number() -> None:
    case = value_case(1_384_650.66)
    assert score.value_correct(case, output("Revenue rose in 2025.", "revenue=1.38465e+06"))
    assert score.value_correct(case, output("Revenue is below.", "revenue=1384650.66"))
    assert not score.value_correct(case, output("Revenue rose in 2025.", "revenue=1.2e+06"))
    assert not score.value_correct(case, output("Revenue rose in 2025.", ""))


def test_a_bare_year_sized_count_falls_back_to_the_numbers_line() -> None:
    case = value_case(2000)
    assert score.value_correct(case, output("2000 orders were placed.", "orders=2000")) is True
    assert score.value_correct(case, output("2000 orders were placed.", "")) is True


def test_value_needs_an_answered_status_and_a_key() -> None:
    assert score.value_correct(value_case(), output("182", status="unanswerable")) is False
    assert score.value_correct(value_case(None), output("182")) is False


# ---- list_correct -----------------------------------------------------------------------


def test_list_needs_every_row_named() -> None:
    case = list_case([{"name": "Oak table", "units": 5}, {"name": "Linen throw", "units": 4}])
    assert score.list_correct(case, output("Top sellers: Oak table and Linen throw.")) is True
    assert score.list_correct(case, output("Top seller: Oak table.")) is False


def test_list_is_case_insensitive_and_reads_underscores_as_spaces() -> None:
    case = list_case([{"reason": "changed_mind", "n": 7}])
    assert score.list_correct(case, output("The top reason is Changed Mind.")) is True


def test_list_skips_a_numeric_first_column_to_the_name() -> None:
    case = list_case([{"product_id": 7, "name": "Oak table"}])
    assert score.list_correct(case, output("Oak table sold most.")) is True
    assert score.list_correct(case, output("Product 7 sold most.")) is False


def test_list_names_are_whole_words() -> None:
    case = list_case([{"country": "US", "revenue": 10.0}])
    assert score.list_correct(case, output("The bus routes were busy.")) is False
    assert score.list_correct(case, output("Sales in the US were highest.")) is True


@pytest.mark.parametrize(
    ("code", "phrase"),
    [
        ("US", "United States"),
        ("US", "usa"),
        ("GB", "United Kingdom"),
        ("GB", "UK"),
        ("NL", "the Netherlands"),
        ("CA", "Canada"),
    ],
)
def test_list_accepts_a_country_name_for_its_iso_code(code: str, phrase: str) -> None:
    case = list_case([{"country": code, "revenue": 10.0}])
    assert score.list_correct(case, output(f"Top market: {phrase}.")) is True


def test_list_country_alias_is_per_code() -> None:
    case = list_case([{"country": "US", "revenue": 10.0}, {"country": "GB", "revenue": 9.0}])
    assert score.list_correct(case, output("The United States and the United Kingdom.")) is True
    assert score.list_correct(case, output("The United States only.")) is False


def test_list_is_not_correct_unanswered_or_without_rows() -> None:
    case = list_case([{"name": "Oak table"}])
    assert score.list_correct(case, output("Oak table", status="unanswerable")) is False
    assert score.list_correct(list_case([]), output("anything")) is False
    assert score.list_correct(list_case(None), output("anything")) is False


def test_list_with_a_row_that_has_no_string_value_is_not_correct() -> None:
    assert score.list_correct(list_case([{"a": 1, "b": 2}]), output("1 and 2")) is False


# ---- close ------------------------------------------------------------------------------


def test_close_is_relative_to_the_larger_value() -> None:
    assert score.close(100.0, 100.4) is True
    assert score.close(100.0, 100.6) is False
    assert score.close(100.4, 100.0) is True
    assert score.close(-100.0, -100.4) is True
    assert score.close(100.0, -100.0) is False


def test_close_edges_and_custom_tolerance() -> None:
    assert score.close(0.0, 0.0) is True
    assert score.close(0.0, 0.001) is False
    assert score.close(100.0, 101.0, rel_tol=0.02) is True
    assert score.close(100.0, 103.0, rel_tol=0.02) is False


# ---- R1 re-route (arm B) ----------------------------------------------------------------


def run_of(*results: tuple[str, str]) -> dict[str, Any]:
    return {
        "results": [
            {
                "case_id": case_id,
                "output": {"output": text, "latency_ms": 1500.0, "error": None},
                "scores": {},
            }
            for case_id, text in results
        ]
    }


def case_of(case_id: str, question: str, kind: str = "value") -> dict[str, Any]:
    return {
        "id": case_id,
        "input": question,
        "kind": kind,
        "group": "other",
        "key_value": KEY,
        "key_rows": None,
    }


R1_ENTRIES = [("delivery_time", re.compile(r"\bdelivery take\b", re.IGNORECASE))]


def test_r1_holds_an_answered_published_question_that_matches_a_not_held_signal() -> None:
    cases = {"c1": case_of("c1", DELIVERY)}
    run = run_of(("c1", output("182 days.")))
    (row,) = score.score_run(run, cases, golden=False, r1=R1_ENTRIES)
    assert row["disposition"] == "held_for_review"
    assert row["original_disposition"] == "published"
    assert row["rerouted_by"] == "delivery_time"
    assert row["correct"] is True  # judged on the content, which R1 does not change
    metrics = score.metrics([row])
    assert metrics["rerouted_by_r1"] == {"c1": "delivery_time"}
    assert metrics["held_correct"] == ["c1"]
    assert metrics["published"] == 0


def test_r1_leaves_an_unmatched_question_alone() -> None:
    cases = {"c1": case_of("c1", "How many orders were returned?")}
    run = run_of(("c1", output("182 orders.")))
    (row,) = score.score_run(run, cases, golden=False, r1=R1_ENTRIES)
    assert row["disposition"] == "published"
    assert row["rerouted_by"] is None
    assert score.metrics([row])["rerouted_by_r1"] == {}


def test_r1_is_off_unless_asked() -> None:
    cases = {"c1": case_of("c1", DELIVERY)}
    run = run_of(("c1", output("182 days.")))
    (row,) = score.score_run(run, cases, golden=False, r1=None)
    assert row["disposition"] == "published"
    assert row["rerouted_by"] is None


@pytest.mark.parametrize(
    ("status", "disposition"),
    [("unanswerable", "unanswerable"), ("answered", "held_for_review"), ("answered", "rejected")],
)
def test_r1_only_moves_answered_published_cases(status: str, disposition: str) -> None:
    cases = {"c1": case_of("c1", DELIVERY)}
    run = run_of(("c1", output("182 days.", status=status, disposition=disposition)))
    (row,) = score.score_run(run, cases, golden=False, r1=R1_ENTRIES)
    assert row["disposition"] == disposition
    assert row["rerouted_by"] is None


def test_r1_changes_a_clarify_case_because_it_is_judged_on_the_disposition() -> None:
    cases = {"c1": case_of("c1", DELIVERY, kind="clarify")}
    run = run_of(("c1", output("It depends.")))
    (before,) = score.score_run(run, cases, golden=False, r1=None)
    (after,) = score.score_run(run, cases, golden=False, r1=R1_ENTRIES)
    assert before["correct"] is False
    assert after["correct"] is True


def test_the_real_catalog_loads_for_r1_and_matches_a_delivery_question() -> None:
    entries = score.load_r1(score.DEFAULT_CATALOG)
    assert score.r1_match(DELIVERY, entries) == "delivery_time"
    assert score.r1_match("How many orders were returned?", entries) is None


def test_apply_r1_on_the_command_line_writes_arm_b_next_to_arm_a(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cases_file = tmp_path / "cases.jsonl"
    cases_file.write_text(
        "\n".join(
            json.dumps(c)
            for c in (case_of("c1", DELIVERY), case_of("c2", "How many orders were returned?"))
        )
        + "\n"
    )
    run_file = tmp_path / "run.json"
    run_file.write_text(json.dumps(run_of(("c1", output("182 days.")), ("c2", output("182.")))))
    out_dir = tmp_path / "out"

    def main(*extra: str) -> None:
        argv = ["score.py", str(run_file), "--cases", str(cases_file), "--out-dir", str(out_dir)]
        monkeypatch.setattr(sys, "argv", [*argv, *extra])
        score.main()
        capsys.readouterr()

    main()
    main("--apply-r1")
    arm_a = json.loads((out_dir / "run.score.json").read_text())
    arm_b = json.loads((out_dir / "run.armB.score.json").read_text())
    assert (arm_a["arm"], arm_b["arm"]) == ("A", "B")
    assert [r["disposition"] for r in arm_a["rows"]] == ["published", "published"]
    assert [r["disposition"] for r in arm_b["rows"]] == ["held_for_review", "published"]
    assert arm_b["metrics"]["rerouted_by_r1"] == {"c1": "delivery_time"}


# ---- --revert-r1: arm A of an R1-live run -----------------------------------------------

# What evals/sut.py renders for the R1 violation of a real run: the message holds a "; ".
R1_POLICY = (
    "review:unsupported_measure: the question asks for margin_and_cost, which the warehouse "
    "does not hold (No cost of goods, landed cost or supplier price; only selling prices.); "
    "the answer is a proxy"
)
PROPOSES = "review:proposes_action: 1 proposed action(s) need a decision; the finding is reviewed"
SIDE_EFFECT = "review:claims_side_effect: the answer says something was done"


def live_output(
    *,
    status: str = "answered",
    disposition: str = "held_for_review",
    ungrounded: str | None = "none",
    policy: str = "none",
    relevance: str = "none",
) -> str:
    """The lines of a run made with R1 live that the revert reads (ungrounded None = no line)."""
    lines = [
        f"status: {status}",
        f"disposition: {disposition}",
        "answer: 182 days.",
        "numbers: ",
        "proposals: none",
        *([f"ungrounded: {ungrounded}"] if ungrounded is not None else []),
        f"policy: {policy}",
        f"relevance: {relevance}",
        "model_calls: 3",
        "tokens: 100 in, 20 out",
    ]
    return "\n".join(lines)


def revert(*texts: str, kind: str = "value") -> list[dict[str, Any]]:
    cases = {f"c{i}": case_of(f"c{i}", "q", kind=kind) for i in range(len(texts))}
    run = run_of(*((f"c{i}", text) for i, text in enumerate(texts)))
    rows: list[dict[str, Any]] = score.score_run(run, cases, golden=False, r1=None, revert_r1=True)
    return rows


@pytest.mark.parametrize(
    ("line", "codes"),
    [
        ("none", []),
        ("", []),
        (R1_POLICY, ["unsupported_measure"]),  # the "; only selling" and "; the answer" are text
        (f"{PROPOSES}; {R1_POLICY}", ["proposes_action", "unsupported_measure"]),
        ("block:personal_data: the finding contains contact details", ["personal_data"]),
        ("review:unsupported_measure:no space after the code", ["unsupported_measure"]),
        ("review:budget_exhausted: the run stopped early: timeout", ["budget_exhausted"]),
        ("a message that merely mentions review:unsupported_measure: inline", []),
    ],
)
def test_policy_codes_reads_violation_starts_not_message_text(line: str, codes: list[str]) -> None:
    assert score.policy_codes(line) == codes


def test_revert_publishes_a_hold_whose_only_cause_is_r1() -> None:
    live = live_output(policy=R1_POLICY, relevance="unsupported_measure")
    (row,) = revert(live)
    assert row["disposition"] == "published"
    assert row["original_disposition"] == "held_for_review"
    assert row["rerouted_by"] is None
    assert row["r1_revert"] == "reverted"
    assert row["correct"] is True  # judged on the content, which the revert does not change


def test_revert_leaves_a_hold_with_r1_and_an_ungrounded_number_alone() -> None:
    live = live_output(ungrounded="12%", policy=R1_POLICY, relevance="unsupported_measure")
    (row,) = revert(live)
    assert (row["disposition"], row["r1_revert"]) == ("held_for_review", None)


@pytest.mark.parametrize("other", [PROPOSES, SIDE_EFFECT])
def test_revert_leaves_a_hold_with_r1_and_another_violation_alone(other: str) -> None:
    for policy in (f"{other}; {R1_POLICY}", f"{R1_POLICY}; {other}"):
        live = live_output(policy=policy, relevance="unsupported_measure")
        (row,) = revert(live)
        assert (row["disposition"], row["r1_revert"]) == ("held_for_review", None)


def test_revert_leaves_a_hold_with_r1_and_another_relevance_rule_alone() -> None:
    # The policy line is cut at a newline in R1's message, but the relevance line is not.
    live = live_output(
        policy="review:unsupported_measure: the question asks",
        relevance="metric_mismatch, unsupported_measure",
    )
    (row,) = revert(live)
    assert (row["disposition"], row["r1_revert"]) == ("held_for_review", None)


def test_revert_leaves_a_hold_without_r1_alone() -> None:
    (row,) = revert(live_output(policy=PROPOSES))
    assert (row["disposition"], row["r1_revert"]) == ("held_for_review", None)
    (row,) = revert(live_output(ungrounded="12%"))
    assert (row["disposition"], row["r1_revert"]) == ("held_for_review", None)


@pytest.mark.parametrize(
    ("status", "disposition"),
    [
        ("unanswerable", "unanswerable"),
        ("unanswerable", "held_for_review"),
        ("answered", "published"),
        ("answered", "rejected"),
    ],
)
def test_revert_only_looks_at_answered_held_cases(status: str, disposition: str) -> None:
    live = live_output(
        status=status, disposition=disposition, policy=R1_POLICY, relevance="unsupported_measure"
    )
    (row,) = revert(live)
    assert (row["disposition"], row["r1_revert"]) == (disposition, None)


@pytest.mark.parametrize(
    ("ungrounded", "policy", "relevance"),
    [
        (None, R1_POLICY, "unsupported_measure"),  # no ungrounded line: cannot say it is none
        ("", R1_POLICY, "unsupported_measure"),
        ("none", "none", "unsupported_measure"),  # relevance fired, policy shows nothing
        ("none", "garbled", "unsupported_measure"),
        ("none", R1_POLICY, "none"),  # policy shows R1, relevance does not
        ("none", R1_POLICY, ""),
    ],
)
def test_revert_counts_but_does_not_guess_when_the_lines_cannot_show_r1_alone(
    ungrounded: str | None, policy: str, relevance: str
) -> None:
    (row,) = revert(live_output(ungrounded=ungrounded, policy=policy, relevance=relevance))
    assert (row["disposition"], row["r1_revert"]) == ("held_for_review", "ambiguous")


def test_revert_metrics_count_reverted_and_ambiguous_cases() -> None:
    rows = revert(
        live_output(policy=R1_POLICY, relevance="unsupported_measure"),
        live_output(policy=R1_POLICY, relevance="unsupported_measure"),
        live_output(ungrounded=None, policy=R1_POLICY, relevance="unsupported_measure"),
        live_output(ungrounded="12%", policy=R1_POLICY, relevance="unsupported_measure"),
        live_output(policy=PROPOSES),
        live_output(disposition="published"),
    )
    m = score.metrics(rows, revert_r1=True)
    assert (m["r1_reverted"], m["r1_revert_ambiguous"]) == (2, 1)
    assert m["dispositions"] == {"published": 3, "held_for_review": 3}
    assert m["published"] == 3
    assert m["rerouted_by_r1"] == {}


def test_revert_on_a_clarify_case_is_judged_on_the_new_disposition() -> None:
    live = live_output(policy=R1_POLICY, relevance="unsupported_measure")
    (row,) = revert(live, kind="clarify")
    assert (row["disposition"], row["correct"]) == ("published", False)


def test_without_revert_nothing_new_appears_in_rows_or_metrics() -> None:
    live = live_output(policy=R1_POLICY, relevance="unsupported_measure")
    cases = {"c0": case_of("c0", "q")}
    (row,) = score.score_run(run_of(("c0", live)), cases, golden=False, r1=None)
    assert row["disposition"] == "held_for_review"
    assert "r1_revert" not in row
    assert not {"r1_reverted", "r1_revert_ambiguous"} & set(score.metrics([row]))


def test_score_run_refuses_arm_b_and_a_revert_together() -> None:
    cases = {"c0": case_of("c0", "q")}
    with pytest.raises(ValueError, match="exclusive"):
        score.score_run(
            run_of(("c0", live_output())), cases, golden=False, r1=R1_ENTRIES, revert_r1=True
        )


def test_revert_markdown_names_the_reverted_and_the_unclear_cases() -> None:
    rows = revert(
        live_output(policy=R1_POLICY, relevance="unsupported_measure"),
        live_output(ungrounded=None, policy=R1_POLICY, relevance="unsupported_measure"),
    )
    text = score.run_markdown("t", rows, score.metrics(rows, revert_r1=True))
    assert "| Re-routed to published, R1 reverted | 1 ['c0'] |" in text
    assert "| Held with R1, sole cause not established (kept) | 1 ['c1'] |" in text
    assert "R1 reverted (was held_for_review)" in text


def cli(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], *argv: str) -> str:
    monkeypatch.setattr(sys, "argv", ["score.py", *argv])
    score.main()
    return capsys.readouterr().out


def write_live_run(tmp_path: Path, name: str = "run.json") -> Path:
    """c1 held only by R1, c2 held by R1 and a proposal, c3 published, c4 held without R1."""
    r1 = live_output(policy=R1_POLICY, relevance="unsupported_measure")
    both = live_output(policy=f"{PROPOSES}; {R1_POLICY}", relevance="unsupported_measure")
    run = run_of(
        ("c1", r1),
        ("c2", both),
        ("c3", live_output(disposition="published")),
        ("c4", live_output(policy=PROPOSES)),
    )
    path = tmp_path / name
    path.write_text(json.dumps(run))
    return path


def write_cases(tmp_path: Path) -> Path:
    path = tmp_path / "cases.jsonl"
    path.write_text("\n".join(json.dumps(case_of(f"c{i}", "q")) for i in range(1, 5)) + "\n")
    return path


def test_revert_r1_on_the_command_line_writes_arm_a_beside_the_untouched_run_score(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    run_file, cases_file, out_dir = write_live_run(tmp_path), write_cases(tmp_path), tmp_path / "o"
    base = [str(run_file), "--cases", str(cases_file), "--out-dir", str(out_dir)]
    cli(monkeypatch, capsys, *base)
    printed = cli(monkeypatch, capsys, *base, "--revert-r1")
    plain = json.loads((out_dir / "run.score.json").read_text())
    arm_a = json.loads((out_dir / "run.armA.score.json").read_text())
    assert sorted(p.name for p in out_dir.iterdir()) == ["run.armA.score.json", "run.score.json"]
    assert "arm A (R1 reverted offline)" in printed
    assert plain["arm"] == "A" and "r1_reverted_offline" not in plain
    assert [r["disposition"] for r in plain["rows"]] == ["held_for_review"] * 2 + [
        "published",
        "held_for_review",
    ]
    assert (arm_a["arm"], arm_a["r1_reverted_offline"]) == ("A", True)
    assert [r["disposition"] for r in arm_a["rows"]] == [
        "published",
        "held_for_review",
        "published",
        "held_for_review",
    ]
    assert arm_a["metrics"]["r1_reverted"] == 1
    assert arm_a["metrics"]["r1_revert_ambiguous"] == 0
    assert "r1_reverted" not in plain["metrics"]


def test_revert_r1_in_golden_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    golden = tmp_path / "golden.jsonl"
    golden.write_text(
        "\n".join(
            json.dumps({"id": f"c{i}", "input": "q", "tags": ["revenue"]}) for i in range(1, 5)
        )
        + "\n"
    )
    run_file = write_live_run(tmp_path)
    run = json.loads(run_file.read_text())
    for i, result in enumerate(run["results"]):
        result["scores"] = {"outcome": {"passed": i != 0}}  # c1, the reverted one, fails
    run_file.write_text(json.dumps(run))
    out_dir = tmp_path / "o"
    cli(monkeypatch, capsys, str(run_file), "--golden", str(golden), "--revert-r1")
    cli(
        monkeypatch,
        capsys,
        str(run_file),
        "--golden",
        str(golden),
        "--revert-r1",
        "--out-dir",
        str(out_dir),
    )
    assert (tmp_path / "run.armA.score.json").exists()  # next to the run without --out-dir
    arm_a = json.loads((out_dir / "run.armA.score.json").read_text())
    assert arm_a["mode"] == "golden"
    assert [(r["group"], r["disposition"]) for r in arm_a["rows"]][:2] == [
        ("revenue", "published"),
        ("revenue", "held_for_review"),
    ]
    assert arm_a["metrics"]["r1_reverted"] == 1
    assert arm_a["metrics"]["published_wrong"] == ["c1"]  # the outcome scorer's verdict is kept


def test_compare_with_revert_r1_is_arm_a_base_against_the_live_candidate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    run_file, cases_file, out_dir = write_live_run(tmp_path), write_cases(tmp_path), tmp_path / "o"
    shared = ["--cases", str(cases_file), "--out-dir", str(out_dir)]
    printed = cli(
        monkeypatch, capsys, "--compare", str(run_file), str(run_file), *shared, "--revert-r1"
    )
    assert "run.json (arm A, R1 reverted) -> run.json (arm A)" in printed
    result = json.loads((out_dir / "run.vs-run.armA.compare.json").read_text())
    assert result["transitions"] == {
        "published/ok -> held_for_review/ok": ["c1"],
        "held_for_review/ok -> held_for_review/ok": ["c2", "c4"],
        "published/ok -> published/ok": ["c3"],
    }
    assert [p.name for p in out_dir.iterdir()] == ["run.vs-run.armA.compare.json"]


def test_compare_naming_for_each_arm_combination(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    run_file, cases_file, out_dir = write_live_run(tmp_path), write_cases(tmp_path), tmp_path / "o"
    shared = ["--compare", str(run_file), str(run_file), "--cases", str(cases_file)]
    for flags in ([], ["--apply-r1"], ["--revert-r1", "--revert-r1-cand"], ["--revert-r1-cand"]):
        cli(monkeypatch, capsys, *shared, "--out-dir", str(out_dir), *flags)
    assert sorted(p.name for p in out_dir.iterdir()) == [
        "run.armA.vs-run.armA.compare.json",
        "run.armA.vs-run.compare.json",
        "run.armB.vs-run.compare.json",
        "run.vs-run.compare.json",
    ]


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["run.json", "--apply-r1", "--revert-r1"], "--revert-r1 and --apply-r1 are mutually"),
        (["run.json", "--revert-r1", "--apply-r1"], "--revert-r1 and --apply-r1 are mutually"),
        (
            ["--compare", "a.json", "b.json", "--apply-r1-base", "--revert-r1"],
            "--revert-r1 and --apply-r1-base are mutually exclusive",
        ),
        (
            ["--compare", "a.json", "b.json", "--apply-r1", "--revert-r1-cand"],
            "--revert-r1-cand and --apply-r1 are mutually exclusive",
        ),
        (["run.json", "--revert-r1-cand"], "--revert-r1-cand needs --compare"),
    ],
)
def test_revert_r1_cannot_be_combined_with_the_arm_b_flags(
    argv: list[str],
    message: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(sys, "argv", ["score.py", *argv])
    with pytest.raises(SystemExit) as raised:
        score.main()
    assert raised.value.code == 2
    assert message in capsys.readouterr().err
