"""Per-question latency breakdown of the live agent: where the seconds go.

    uv run python evals/profile.py --cases evals/golden.jsonl \
        --out evals/runs/profile/golden.jsonl --cold-first

Runs every case through the agent exactly as `evals/sut.py` builds it for the live
evalproof runs (`make measure`): `qwen3:8b` on Ollama with the defaults in `OllamaModel`
(temperature 0, seed 0, num_ctx 16384, thinking off), the default `Limits`, and a fresh
`Agent`, in-process MCP server and model client per question. Cases run one after another,
in file order. The Ollama server is not reset between questions, as in a live run, so
whatever it keeps warm (weights, prompt cache) carries over. Nothing under `agent/` is
changed or patched.

How the Ollama timings are captured. `OllamaModel` accepts the `httpx.AsyncClient` it posts
through. The client built here carries two event hooks: the request hook stamps the start
time on the request, and the response hook reads the JSON body of each `/api/chat` reply
and keeps `load_duration`, `prompt_eval_duration`, `eval_duration`, `total_duration`
(nanoseconds, stored here as milliseconds), `prompt_eval_count` and `eval_count`, plus the
client-side wall time of the call. The body is read once and cached by httpx, so the agent
parses the same bytes it would have parsed anyway. The hooks only observe; they do not
alter the request, the response or the timing of either.

One JSON line per case is written to `--out`. Its `buckets` add up to `total_ms` (the
agent's own `AgentResult.duration_ms`) exactly:

    model_load_ms       Ollama `load_duration`: the weights being loaded into memory
    prompt_eval_ms      Ollama `prompt_eval_duration`: reading the prompt
    generation_ms       Ollama `eval_duration`: producing tokens
    model_other_ms      Ollama `total_duration` minus the three above (tokeniser, sampler setup)
    tool_ms             sum of `ToolCallRecord.duration_ms`, the MCP tool calls the model made
    orchestration_ms    everything else: total - Ollama total_duration - tool_ms. That is the
                        HTTP round trips, JSON, LangGraph, the catalog fetch in the `plan` node
                        (list_tables and describe_table, which are not recorded as tool
                        calls), and the validate/policy/ground/relevance/route nodes. It keeps
                        its sign, so it can come out slightly negative from rounding.

`wall_ms` (extra) also counts connecting the in-process MCP server, which `total_ms` does
not. `model.http_wall_ms - model.total_ms` is the client-side overhead of the model calls.
Step durations are rounded to 0.1 ms by the agent, which is the resolution of any
per-node figure, `relevance` included.

Cold and warm. `--cold-first` unloads the model before the first case (the HTTP equivalent
of `ollama stop`: POST /api/generate with keep_alive 0, then waits for /api/ps to be empty
of it) and marks that case `cold`. The cold case is reported on its own and left out of
every warm statistic. Without the flag every case counts as warm, and the summary warns if
a case that is not marked cold nevertheless paid for a model load.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import statistics
import sys
import time
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from ga_agent.graph import Agent
from ga_agent.llm import OllamaModel
from ga_agent.tools import connect
from ga_core.models import AgentResult
from ga_mcp.query import Warehouse
from ga_mcp.server import build_server

ROOT = Path(__file__).resolve().parent.parent
MODEL = "qwen3:8b"
WAREHOUSE = Path(os.environ.get("GA_WAREHOUSE", ROOT / "data" / "warehouse.duckdb"))
TIMEOUT_S = 300.0  # OllamaModel's own default
NS_PER_MS = 1_000_000.0
LOAD_WARNING_MS = 1000.0
STARTED_KEY = "ga_profile_started"

for _name in ("ga_agent", "mcp", "httpx"):
    logging.getLogger(_name).setLevel(logging.WARNING)

BUCKETS = (
    ("model_load_ms", "Model load (Ollama load_duration)"),
    ("prompt_eval_ms", "Prompt processing (prompt_eval_duration)"),
    ("generation_ms", "Generation (eval_duration)"),
    ("model_other_ms", "Model other (total_duration minus the three above)"),
    ("tool_ms", "Tool execution (MCP calls)"),
    ("orchestration_ms", "Orchestration (graph, HTTP, JSON, catalog fetch, checks)"),
)


class OllamaTimings:
    """Keeps the timing fields of every /api/chat reply that goes through its client."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def _on_request(self, request: httpx.Request) -> None:
        request.extensions[STARTED_KEY] = time.perf_counter()

    async def _on_response(self, response: httpx.Response) -> None:
        request = response.request
        if request.url.path != "/api/chat":
            return
        await response.aread()
        started = request.extensions.get(STARTED_KEY)
        try:
            data = response.json()
        except ValueError:
            data = {}
        if not isinstance(data, dict):
            data = {}

        def ms(name: str) -> float:
            return round(float(data.get(name) or 0) / NS_PER_MS, 3)

        self.calls.append(
            {
                "status": response.status_code,
                "load_ms": ms("load_duration"),
                "prompt_eval_ms": ms("prompt_eval_duration"),
                "eval_ms": ms("eval_duration"),
                "total_ms": ms("total_duration"),
                "prompt_eval_count": int(data.get("prompt_eval_count") or 0),
                "eval_count": int(data.get("eval_count") or 0),
                "http_wall_ms": (
                    round((time.perf_counter() - started) * 1000, 3) if started else 0.0
                ),
            }
        )

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            timeout=TIMEOUT_S,
            event_hooks={"request": [self._on_request], "response": [self._on_response]},
        )


@dataclass
class CaseRun:
    result: AgentResult
    calls: list[dict[str, Any]]
    wall_ms: float
    options: dict[str, Any]
    think: bool
    limits: dict[str, Any]


async def run_case(warehouse: Warehouse, question: str) -> CaseRun:
    """What `sut._answer` does, with the model's HTTP client swapped for a recording one."""
    timings = OllamaTimings()
    client = timings.client()
    # `think` is read the way `model_from_spec("ollama:...")` reads it.
    think = os.environ.get("GA_OLLAMA_THINK", "0") == "1"
    model = OllamaModel(MODEL, think=think, client=client)
    started = time.perf_counter()
    try:
        async with connect(build_server(warehouse)) as toolbox:
            agent = Agent(model, toolbox)
            result = await agent.run(question)
    finally:
        await client.aclose()
    return CaseRun(
        result=result,
        calls=timings.calls,
        wall_ms=round((time.perf_counter() - started) * 1000, 1),
        options=dict(model.options),
        think=model.think,
        limits=asdict(agent.limits),
    )


def build_row(case: dict[str, Any], run: CaseRun, *, cold: bool) -> dict[str, Any]:
    result = run.result
    nodes: dict[str, dict[str, Any]] = {}
    for step in result.steps:
        node = nodes.setdefault(step.node, {"ms": 0.0, "visits": 0})
        node["ms"] += step.duration_ms
        node["visits"] += 1
    for node in nodes.values():
        node["ms"] = round(node["ms"], 1)

    def total(key: str) -> float:
        return round(float(sum(c[key] for c in run.calls)), 3)

    load, prompt, gen = total("load_ms"), total("prompt_eval_ms"), total("eval_ms")
    model_total = total("total_ms")
    tool_ms = round(sum(c.duration_ms for c in result.tool_calls), 1)
    buckets = {
        "model_load_ms": load,
        "prompt_eval_ms": prompt,
        "generation_ms": gen,
        "model_other_ms": round(model_total - load - prompt - gen, 3),
        "tool_ms": tool_ms,
        "orchestration_ms": round(result.duration_ms - model_total - tool_ms, 3),
    }
    return {
        "id": case["id"],
        "question": case["input"],
        "disposition": result.disposition.value,
        "cold": cold,
        "total_ms": result.duration_ms,
        "wall_ms": run.wall_ms,
        "buckets": buckets,
        "nodes": nodes,
        "tools": {"calls": len(result.tool_calls), "ms": tool_ms},
        "model": {
            "calls": len(run.calls),
            "usage_model_calls": result.usage.model_calls,
            "load_ms": load,
            "prompt_eval_ms": prompt,
            "eval_ms": gen,
            "total_ms": model_total,
            "prompt_eval_count": sum(c["prompt_eval_count"] for c in run.calls),
            "eval_count": sum(c["eval_count"] for c in run.calls),
            "http_wall_ms": total("http_wall_ms"),
        },
        "model_calls": run.calls,
    }


def percentile(values: list[float], q: int) -> float | None:
    """Same method as `measure.py`: inclusive quantiles over the sample."""
    if not values:
        return None
    if len(values) == 1:
        return values[0]
    return statistics.quantiles(values, n=100, method="inclusive")[q - 1]


def _median(values: list[float]) -> float | None:
    return statistics.median(values) if values else None


def _mean(values: list[float]) -> float | None:
    return statistics.fmean(values) if values else None


def summarise(rows: list[dict[str, Any]], meta: dict[str, Any]) -> dict[str, Any]:
    ok = [r for r in rows if "error" not in r]
    cold = [r for r in ok if r["cold"]]
    warm = [r for r in ok if not r["cold"]]
    totals = [r["total_ms"] for r in warm]
    grand = sum(totals)

    buckets: dict[str, Any] = {}
    for key, label in BUCKETS:
        values = [r["buckets"][key] for r in warm]
        buckets[key] = {
            "label": label,
            "median_ms": _median(values),
            "mean_ms": _mean(values),
            "sum_ms": round(sum(values), 1),
            "share": sum(values) / grand if grand else None,
        }

    nodes: dict[str, Any] = {}
    for name in sorted({n for r in warm for n in r["nodes"]}):
        seen = [r["nodes"][name] for r in warm if name in r["nodes"]]
        ms = [n["ms"] for n in seen]
        nodes[name] = {
            "cases": len(seen),
            "median_ms": _median(ms),
            "sum_ms": round(sum(ms), 1),
            "share": sum(ms) / grand if grand else None,
            "mean_visits": _mean([n["visits"] for n in seen]),
        }

    relevance = [r["nodes"]["relevance"]["ms"] for r in warm if "relevance" in r["nodes"]]
    reloaded = [r["id"] for r in warm if r["model"]["load_ms"] > LOAD_WARNING_MS]
    mismatched = [r["id"] for r in ok if r["model"]["calls"] != r["model"]["usage_model_calls"]]
    return {
        "meta": meta,
        "n": len(rows),
        "n_ok": len(ok),
        "n_errors": len(rows) - len(ok),
        "errors": [{"id": r["id"], "error": r["error"]} for r in rows if "error" in r],
        "n_warm": len(warm),
        "cold": [
            {
                "id": r["id"],
                "total_ms": r["total_ms"],
                "model_load_ms": r["buckets"]["model_load_ms"],
                "prompt_eval_ms": r["buckets"]["prompt_eval_ms"],
                "generation_ms": r["buckets"]["generation_ms"],
                "tool_ms": r["buckets"]["tool_ms"],
                "orchestration_ms": r["buckets"]["orchestration_ms"],
            }
            for r in cold
        ],
        "warm_total_ms": {
            "p50": percentile(totals, 50),
            "p95": percentile(totals, 95),
            "mean": _mean(totals),
            "max": max(totals) if totals else None,
            "sum": round(grand, 1),
        },
        "buckets": buckets,
        "nodes": nodes,
        "mean_model_calls": _mean([r["model"]["calls"] for r in warm]),
        "mean_tool_calls": _mean([r["tools"]["calls"] for r in warm]),
        "relevance_ms": {
            "n": len(relevance),
            "p50": percentile(relevance, 50),
            "p95": percentile(relevance, 95),
            "max": max(relevance) if relevance else None,
            "resolution_ms": 0.1,
        },
        "warnings": {
            "reloaded_while_warm": reloaded,
            "model_call_count_mismatch": mismatched,
        },
    }


def _f(value: float | None, digits: int = 0) -> str:
    return "n/a" if value is None else f"{value:,.{digits}f}"


def _pct(value: float | None) -> str:
    return "n/a" if value is None else f"{100 * value:.1f}%"


def render_markdown(s: dict[str, Any]) -> str:
    meta = s["meta"]
    t = s["warm_total_ms"]
    out = [
        f"Latency profile: {meta['cases_file']}, {s['n']} case(s) on {meta['model']} "
        f"(Ollama {meta.get('ollama_version', '?')}), {s['n_warm']} warm.",
        "",
        f"Warm total per question: p50 {_f(t['p50'])} ms, p95 {_f(t['p95'])} ms, "
        f"mean {_f(t['mean'])} ms, max {_f(t['max'])} ms.",
        "",
        "| Bucket | Median ms / question | Share of summed time |",
        "|---|---:|---:|",
    ]
    for b in s["buckets"].values():
        out.append(f"| {b['label']} | {_f(b['median_ms'], 1)} | {_pct(b['share'])} |")
    out += [
        "",
        f"Mean per question: {_f(s['mean_model_calls'], 2)} model calls, "
        f"{_f(s['mean_tool_calls'], 2)} tool calls.",
        "",
        "| Graph node | Cases | Median ms | Share of summed time | Mean visits |",
        "|---|---:|---:|---:|---:|",
    ]
    for name, n in s["nodes"].items():
        out.append(
            f"| {name} | {n['cases']} | {_f(n['median_ms'], 1)} | {_pct(n['share'])} "
            f"| {_f(n['mean_visits'], 2)} |"
        )
    r = s["relevance_ms"]
    out += [
        "",
        f"`relevance` node (a regex rule), {r['n']} visits: p50 {_f(r['p50'], 1)} ms, "
        f"p95 {_f(r['p95'], 1)} ms, max {_f(r['max'], 1)} ms "
        f"(the agent rounds step times to {r['resolution_ms']} ms).",
    ]
    for c in s["cold"]:
        out += [
            "",
            f"Cold case ({c['id']}, excluded from the figures above): total "
            f"{_f(c['total_ms'])} ms = model load {_f(c['model_load_ms'])} + prompt "
            f"{_f(c['prompt_eval_ms'])} + generation {_f(c['generation_ms'])} + tools "
            f"{_f(c['tool_ms'])} + orchestration and other {_f(c['orchestration_ms'])}.",
        ]
    w = s["warnings"]
    if w["reloaded_while_warm"]:
        out += [
            "",
            "WARNING: the model was loaded during these warm cases (load over "
            f"{LOAD_WARNING_MS:.0f} ms): {', '.join(w['reloaded_while_warm'])}. "
            "Run with --cold-first, or warm the model, before trusting the warm figures.",
        ]
    if w["model_call_count_mismatch"]:
        out += [
            "",
            "WARNING: recorded Ollama replies differ from the agent's model_calls in: "
            f"{', '.join(w['model_call_count_mismatch'])}.",
        ]
    if s["n_errors"]:
        out += ["", f"{s['n_errors']} case(s) raised and are excluded: "]
        out += [f"- {e['id']}: {e['error']}" for e in s["errors"]]
    return "\n".join(out)


def load_cases(path: Path, ids: list[str] | None, limit: int | None) -> list[dict[str, Any]]:
    cases = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    if ids:
        known = {c["id"] for c in cases}
        missing = [i for i in ids if i not in known]
        if missing:
            sys.exit(f"unknown case id(s) in {path}: {', '.join(missing)}")
        cases = [c for c in cases if c["id"] in set(ids)]
    return cases if limit is None else cases[:limit]


def preflight(base_url: str) -> dict[str, Any]:
    """Fail early if Ollama is down or the model is missing; record what is being measured."""
    try:
        tags = httpx.get(f"{base_url}/api/tags", timeout=10).json()
        version = httpx.get(f"{base_url}/api/version", timeout=10).json().get("version")
    except (httpx.HTTPError, ValueError) as exc:
        sys.exit(f"Ollama is not reachable at {base_url}: {exc}")
    found = [m for m in tags.get("models", []) if m.get("name") == MODEL]
    if not found:
        sys.exit(f"{MODEL} is not pulled on {base_url}")
    return {"ollama_version": version, "model_digest": found[0].get("digest")}


def unload(base_url: str) -> None:
    """Evict the model, like `ollama stop`, and wait until /api/ps agrees."""
    httpx.post(
        f"{base_url}/api/generate", json={"model": MODEL, "keep_alive": 0}, timeout=60
    ).raise_for_status()
    for _ in range(40):
        running = httpx.get(f"{base_url}/api/ps", timeout=10).json().get("models", [])
        if not any(MODEL in (m.get("name"), m.get("model")) for m in running):
            return
        time.sleep(0.5)
    sys.exit(f"{MODEL} is still loaded 20 s after keep_alive 0")


async def profile(
    cases: list[dict[str, Any]], out: Path, *, cold_first: bool
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    warehouse = Warehouse(WAREHOUSE)
    rows: list[dict[str, Any]] = []
    settings: dict[str, Any] = {}
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        with out.open("w") as fh:
            for i, case in enumerate(cases):
                cold = cold_first and i == 0
                try:
                    run = await run_case(warehouse, case["input"])
                except Exception as exc:
                    row: dict[str, Any] = {
                        "id": case["id"],
                        "question": case["input"],
                        "cold": cold,
                        "error": f"{type(exc).__name__}: {exc}",
                    }
                else:
                    row = build_row(case, run, cold=cold)
                    settings = {"options": run.options, "think": run.think, "limits": run.limits}
                rows.append(row)
                fh.write(json.dumps(row) + "\n")
                fh.flush()
                note = row.get("error") or f"{row['total_ms'] / 1000:.1f} s"
                tag = " (cold)" if cold else ""
                print(f"[{i + 1}/{len(cases)}] {case['id']}{tag}: {note}", file=sys.stderr)
    finally:
        warehouse.close()
    return rows, settings


def positive_int(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not an integer") from None
    if value < 1:
        raise argparse.ArgumentTypeError(f"must be at least 1, got {value}")
    return value


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0] if __doc__ else None)
    ap.add_argument("--cases", type=Path, default=ROOT / "evals" / "golden.jsonl")
    ap.add_argument("--out", type=Path, required=True, help="output .jsonl, one line per case")
    ap.add_argument(
        "--limit", type=positive_int, help="run only the first N cases (smoke test); default all"
    )
    ap.add_argument("--ids", help="comma-separated case ids to run")
    ap.add_argument(
        "--cold-first",
        action="store_true",
        help="unload the model before the first case and report that case as cold",
    )
    args = ap.parse_args()

    ids = [i.strip() for i in args.ids.split(",") if i.strip()] if args.ids else None
    cases = load_cases(args.cases, ids, args.limit)
    if not cases:
        sys.exit("no cases selected")

    base_url = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/")
    info = preflight(base_url)
    if args.cold_first:
        unload(base_url)

    rows, settings = asyncio.run(profile(cases, args.out, cold_first=args.cold_first))
    meta = {
        "cases_file": str(args.cases),
        "out": str(args.out),
        "model": MODEL,
        "cold_first": args.cold_first,
        "run_at": datetime.now(UTC).isoformat(timespec="seconds"),
        **info,
        **settings,
    }
    summary = summarise(rows, meta)
    args.out.with_suffix(".summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(render_markdown(summary))


if __name__ == "__main__":
    main()
