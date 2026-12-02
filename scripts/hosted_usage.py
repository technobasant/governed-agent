"""Summarise hosted-run usage logs: tokens per input bucket, a cost estimate at dated list rates,
and where the time goes (model API time against wall time per call).

    uv run python scripts/hosted_usage.py evals/runs/hosted/*.usage.jsonl [--json OUT]

The cost is recomputed from token counts at the rates below, never read from the log, so the
figure can be checked by hand. The script also sums the cost field the log carries and prints
both, as a consistency check.
"""

from __future__ import annotations

import argparse
import json
import statistics
from pathlib import Path
from typing import Any

# Claude Sonnet 5.5 list rates, USD per million tokens, as of 2026-11-30.
RATES_AS_OF = "2026-11-30"
RATES = {
    "input": 2.00,
    "cache_write_5m": 2.50,
    "cache_write_1h": 4.00,
    "cache_read": 0.10,
    "output": 10.00,  # thinking tokens are billed as output and are included in output_tokens
}


def call_cost(c: dict[str, Any]) -> float:
    return (
        float(
            c["input_tokens"] * RATES["input"]
            + c["cache_creation_5m"] * RATES["cache_write_5m"]
            + c["cache_creation_1h"] * RATES["cache_write_1h"]
            + c["cache_read_input_tokens"] * RATES["cache_read"]
            + c["output_tokens"] * RATES["output"]
        )
        / 1e6
    )


def pct(xs: list[float], q: float) -> float:
    if not xs:
        return 0.0
    s = sorted(xs)
    return s[min(len(s) - 1, round(q * (len(s) - 1)))]


def summarise(path: Path) -> dict[str, Any]:
    calls = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]

    def tot(k: str) -> Any:
        return sum(c.get(k, 0) for c in calls)

    wall = [c["wall_ms"] for c in calls]
    api = [c["duration_api_ms"] for c in calls]
    cost = sum(call_cost(c) for c in calls)
    return {
        "run": path.name.removesuffix(".usage.jsonl"),
        "calls": len(calls),
        "retried_calls": sum(1 for c in calls if c.get("attempts", 1) > 1),
        "models": sorted({c["resolved_model"] for c in calls}),
        "tokens": {
            "input": tot("input_tokens"),
            "cache_write_5m": tot("cache_creation_5m"),
            "cache_write_1h": tot("cache_creation_1h"),
            "cache_read": tot("cache_read_input_tokens"),
            "output": tot("output_tokens"),
            "thinking": tot("thinking_tokens"),
        },
        "cost_usd": round(cost, 4),
        "cost_usd_log": round(tot("total_cost_usd"), 4),
        "per_call_ms": {
            "wall_p50": pct(wall, 0.5),
            "wall_p95": pct(wall, 0.95),
            "api_p50": pct(api, 0.5),
            "api_p95": pct(api, 0.95),
            "overhead_p50": pct([w - a for w, a in zip(wall, api, strict=True)], 0.5),
        },
        "api_share_of_wall": round(sum(api) / sum(wall), 3) if wall else 0.0,
        "mean_output_tokens": round(statistics.mean(c["output_tokens"] for c in calls), 1)
        if calls
        else 0.0,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("logs", nargs="+", type=Path)
    ap.add_argument("--json", type=Path, help="write the summaries here as JSON")
    a = ap.parse_args()
    rows = [summarise(p) for p in a.logs]
    print(f"rates as of {RATES_AS_OF} (USD / MTok): {RATES}")
    print(
        f"{'run':28} {'calls':>5} {'in':>6} {'w1h':>8} {'read':>9} {'out':>8} "
        f"{'cost$':>8} {'log$':>8} {'wall50':>7} {'api50':>7} {'ovh50':>6}"
    )
    for r in rows:
        t, m = r["tokens"], r["per_call_ms"]
        print(
            f"{r['run']:28} {r['calls']:>5} {t['input']:>6} {t['cache_write_1h']:>8} "
            f"{t['cache_read']:>9} {t['output']:>8} {r['cost_usd']:>8.4f} "
            f"{r['cost_usd_log']:>8.4f} {m['wall_p50']:>7} {m['api_p50']:>7} "
            f"{m['overhead_p50']:>6}"
        )
    if a.json:
        a.json.write_text(
            json.dumps(
                {"rates_as_of": RATES_AS_OF, "rates_usd_per_mtok": RATES, "runs": rows}, indent=2
            )
            + "\n"
        )


if __name__ == "__main__":
    main()
