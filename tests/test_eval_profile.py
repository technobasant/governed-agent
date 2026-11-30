"""evals/profile.py: the latency buckets, the percentile, and the case selection. No Ollama."""

from __future__ import annotations

import argparse
import json
import statistics
from pathlib import Path
from typing import Any

import pytest

from ga_core.models import AgentResult, Disposition, Step, ToolCallRecord, Usage
from tests.script_modules import load_script

profile = load_script("ga_eval_profile", "evals/profile.py")

BUCKET_KEYS = [key for key, _ in profile.BUCKETS]


def ollama_call(
    load: float = 0.0,
    prompt: float = 0.0,
    gen: float = 0.0,
    total: float | None = None,
    wall: float = 0.0,
) -> dict[str, Any]:
    """One /api/chat reply as OllamaTimings records it (milliseconds)."""
    return {
        "status": 200,
        "load_ms": load,
        "prompt_eval_ms": prompt,
        "eval_ms": gen,
        "total_ms": load + prompt + gen if total is None else total,
        "prompt_eval_count": 10,
        "eval_count": 20,
        "http_wall_ms": wall,
    }


def tool_call(duration_ms: float) -> ToolCallRecord:
    return ToolCallRecord(
        id="q1", tool="query_warehouse", arguments={}, ok=True, duration_ms=duration_ms
    )


def agent_result(
    duration_ms: float,
    *,
    steps: list[tuple[str, float]] | None = None,
    tools: list[float] | None = None,
    model_calls: int = 0,
) -> AgentResult:
    return AgentResult(
        run_id="r1",
        question="q",
        model="m",
        disposition=Disposition.PUBLISHED,
        steps=[Step(node=n, started_ms=0.0, duration_ms=d) for n, d in steps or []],
        tool_calls=[tool_call(d) for d in tools or []],
        usage=Usage(model_calls=model_calls),
        duration_ms=duration_ms,
    )


def case_run(result: AgentResult, calls: list[dict[str, Any]], wall_ms: float = 0.0) -> Any:
    return profile.CaseRun(
        result=result, calls=calls, wall_ms=wall_ms, options={}, think=False, limits={}
    )


CASE = {"id": "g1", "input": "How many orders were returned?"}


# ---- build_row --------------------------------------------------------------------------


def test_buckets_sum_to_the_total_and_orchestration_is_the_residual() -> None:
    calls = [
        ollama_call(load=50.0, prompt=100.0, gen=400.0, total=600.0, wall=620.0),
        ollama_call(load=0.0, prompt=80.0, gen=300.0, total=390.0, wall=400.0),
    ]
    result = agent_result(1500.0, tools=[30.0, 20.0], model_calls=2)
    row = profile.build_row(CASE, case_run(result, calls), cold=False)
    b = row["buckets"]
    assert list(b) == BUCKET_KEYS
    assert b["model_load_ms"] == 50.0
    assert b["prompt_eval_ms"] == 180.0
    assert b["generation_ms"] == 700.0
    assert b["model_other_ms"] == 60.0  # (600 + 390) - (50 + 180 + 700)
    assert b["tool_ms"] == 50.0
    assert b["orchestration_ms"] == 460.0  # 1500 - 990 - 50
    assert sum(b.values()) == pytest.approx(row["total_ms"], abs=1e-6)
    others = sum(v for k, v in b.items() if k != "orchestration_ms")
    assert b["orchestration_ms"] == pytest.approx(row["total_ms"] - others, abs=1e-6)


def test_buckets_still_sum_to_the_total_with_awkward_decimals() -> None:
    calls = [ollama_call(load=12.345, prompt=67.891, gen=234.567, total=320.004, wall=330.1)]
    result = agent_result(412.3, tools=[11.1, 22.2], model_calls=1)
    row = profile.build_row(CASE, case_run(result, calls), cold=False)
    assert sum(row["buckets"].values()) == pytest.approx(412.3, abs=2e-3)


def test_orchestration_keeps_its_sign_when_rounding_makes_it_negative() -> None:
    calls = [ollama_call(gen=500.0, total=500.4)]
    result = agent_result(500.0, model_calls=1)
    row = profile.build_row(CASE, case_run(result, calls), cold=False)
    assert row["buckets"]["orchestration_ms"] == pytest.approx(-0.4, abs=1e-6)
    assert sum(row["buckets"].values()) == pytest.approx(500.0, abs=1e-6)


def test_a_run_without_model_calls_puts_everything_but_tools_in_orchestration() -> None:
    row = profile.build_row(CASE, case_run(agent_result(80.0, tools=[5.0]), []), cold=False)
    b = row["buckets"]
    assert (b["model_load_ms"], b["prompt_eval_ms"], b["generation_ms"]) == (0.0, 0.0, 0.0)
    assert b["model_other_ms"] == 0.0
    assert b["tool_ms"] == 5.0
    assert b["orchestration_ms"] == 75.0
    assert row["model"]["calls"] == 0


def test_the_row_carries_the_identifying_and_count_fields() -> None:
    calls = [ollama_call(prompt=10.0, gen=20.0, wall=35.0), ollama_call(gen=5.0, wall=6.0)]
    result = agent_result(
        100.0,
        steps=[("plan", 10.0), ("act", 20.0), ("tools", 5.0), ("act", 30.04), ("draft", 25.0)],
        tools=[5.0],
        model_calls=2,
    )
    row = profile.build_row(CASE, case_run(result, calls, wall_ms=111.1), cold=True)
    assert (row["id"], row["question"]) == ("g1", "How many orders were returned?")
    assert row["disposition"] == "published"
    assert row["cold"] is True
    assert (row["total_ms"], row["wall_ms"]) == (100.0, 111.1)
    assert row["nodes"]["act"] == {"ms": 50.0, "visits": 2}  # visits add up, ms rounded to 0.1
    assert row["nodes"]["plan"] == {"ms": 10.0, "visits": 1}
    assert row["tools"] == {"calls": 1, "ms": 5.0}
    model = row["model"]
    assert (model["calls"], model["usage_model_calls"]) == (2, 2)
    assert (model["prompt_eval_count"], model["eval_count"]) == (20, 40)
    assert model["http_wall_ms"] == 41.0
    assert row["model_calls"] == calls


# ---- summarise --------------------------------------------------------------------------


def test_the_cold_case_is_left_out_of_every_warm_figure() -> None:
    cold = profile.build_row(
        CASE,
        case_run(agent_result(9000.0, model_calls=1), [ollama_call(load=7000.0, gen=1500.0)]),
        cold=True,
    )
    warm = [
        profile.build_row(
            {"id": f"w{i}", "input": "q"},
            case_run(agent_result(1000.0, tools=[100.0], model_calls=1), [ollama_call(gen=700.0)]),
            cold=False,
        )
        for i in range(3)
    ]
    summary = profile.summarise([cold, *warm], {"cases_file": "x", "model": "m"})
    assert (summary["n"], summary["n_warm"]) == (4, 3)
    assert [c["id"] for c in summary["cold"]] == ["g1"]
    assert summary["warm_total_ms"]["sum"] == 3000.0
    assert summary["warm_total_ms"]["p50"] == 1000.0
    shares = [b["share"] for b in summary["buckets"].values()]
    assert sum(shares) == pytest.approx(1.0)
    assert summary["warnings"]["reloaded_while_warm"] == []


# ---- percentile -------------------------------------------------------------------------


def test_percentile_matches_inclusive_quantiles() -> None:
    values = [12.0, 3.0, 7.5, 40.0, 1.0, 22.0, 9.0, 15.5]
    quantiles = statistics.quantiles(values, n=100, method="inclusive")
    for q in (1, 25, 50, 75, 95, 99):
        assert profile.percentile(values, q) == quantiles[q - 1]


def test_percentile_of_a_small_sample_interpolates() -> None:
    assert profile.percentile([10.0, 20.0], 50) == 15.0
    assert profile.percentile([1.0, 2.0, 3.0, 4.0, 5.0], 50) == 3.0


def test_percentile_of_one_value_and_of_none() -> None:
    assert profile.percentile([42.0], 95) == 42.0
    assert profile.percentile([], 95) is None


# ---- positive_int -----------------------------------------------------------------------


def test_positive_int_accepts_positive_integers() -> None:
    assert profile.positive_int("1") == 1
    assert profile.positive_int(" 12 ") == 12


@pytest.mark.parametrize("text", ["0", "-3", "abc", "2.5", ""])
def test_positive_int_rejects_everything_else(text: str) -> None:
    with pytest.raises(argparse.ArgumentTypeError):
        profile.positive_int(text)


# ---- load_cases -------------------------------------------------------------------------


@pytest.fixture
def cases_file(tmp_path: Path) -> Path:
    lines = [json.dumps({"id": f"c{i}", "input": f"question {i}"}) for i in range(1, 6)]
    path = tmp_path / "cases.jsonl"
    path.write_text(lines[0] + "\n\n" + "\n".join(lines[1:]) + "\n\n")
    return path


def case_ids(cases: list[dict[str, Any]]) -> list[str]:
    return [c["id"] for c in cases]


def test_load_cases_reads_every_case_and_skips_blank_lines(cases_file: Path) -> None:
    assert case_ids(profile.load_cases(cases_file, None, None)) == ["c1", "c2", "c3", "c4", "c5"]


def test_load_cases_ids_select_in_file_order(cases_file: Path) -> None:
    assert case_ids(profile.load_cases(cases_file, ["c4", "c2"], None)) == ["c2", "c4"]


def test_load_cases_limit_takes_the_first_n(cases_file: Path) -> None:
    assert case_ids(profile.load_cases(cases_file, None, 2)) == ["c1", "c2"]
    assert case_ids(profile.load_cases(cases_file, None, 50)) == ["c1", "c2", "c3", "c4", "c5"]


def test_load_cases_applies_the_limit_after_the_ids(cases_file: Path) -> None:
    assert case_ids(profile.load_cases(cases_file, ["c5", "c3", "c2"], 2)) == ["c2", "c3"]


def test_load_cases_names_unknown_ids_and_exits(cases_file: Path) -> None:
    with pytest.raises(SystemExit) as exit_info:
        profile.load_cases(cases_file, ["c1", "nope", "also-nope"], None)
    assert str(exit_info.value).endswith("nope, also-nope")
