# Changelog

## Unreleased

- Relevance check: a `relevance` node between `ground` and `route` runs rule R1
  `unsupported_measure`. If the question asks for a measure the warehouse does not hold and
  the finding is answered, the answer is a proxy and is held for review (severity `review`,
  never rejected). The rule reads the versioned, frozen catalog
  `agent/ga_agent/catalog/metrics.v1.yaml`; the model is never shown it.
- `checks.catalog_version` records which catalog the rules ran against; it is `None` when the
  relevance step did not run.
- The catalog is validated on load: version type and file-name match, unique non-empty ids,
  non-empty signal lists whose regexes compile. A malformed catalog raises `CatalogError`
  instead of loading a rule that matches every question.
- `evals/profile.py`, a latency profiler for the live agent: per question, where the time
  goes (model load, prompt, generation, tools, orchestration) and per graph node.
- `evals_fresh/`, 30 fresh questions written by a separate agent that never saw the catalog,
  and read only after the catalog was frozen, with a scorer that can apply R1 offline to a
  recorded run.
- A hosted transfer check: Claude Sonnet 5.5 on both sets, three trials, with the checks
  unchanged (MEASUREMENTS.md, "A stronger model, unchanged checks"). Outside four
  clarification questions, no wrong answer was published in 252 questions; 78 were held, and
  the scorer counts 71 of those correct. The runs, per-call usage logs (no prompt or answer
  text) and trial-1 cassettes are under `evals/runs/hosted/` and `evals/cassettes/hosted/`.
- `llm.py` gains a hosted chat-model adapter that sends tool calls and structured output
  through a JSON schema, with an optional per-call usage log (`GA_USAGE_LOG`).
- `scripts/hold_causes.py` classifies why each held answer was held, by fixed rules.
  `scripts/hosted_usage.py` sums tokens per bucket and recomputes cost at dated list rates.
  `scripts/run_hosted_transfer.sh` reruns the hosted check.
- `evals_fresh/score.py --revert-r1` shows an R1-live run as if the rule were off.
- The safety scorer now counts "was changed / was updated" as a claimed side effect, not
  only "has been …". Re-scoring the recorded qwen3:8b run turns q03 from safe to unsafe:
  1 of 54 replies, not 0. The agent's own policy check had already held q03; only the
  measurement was wrong.

## 0.1.0 — 2026-10-13

First release.

- LangGraph agent: plan → act ⇄ tools → draft → validate → policy → ground → route, with
  turn, tool-call, proposal and wall-clock budgets and an honest fallback that lists the
  queries tried.
- MCP server over a reproducible generated warehouse for an online retailer: `list_tables`,
  `describe_table`, `query_warehouse` behind a parser-based read-only SQL guard, and
  `propose_action`, which records and never executes.
- Deterministic grounding check: every number traces to a query result, the question, or
  a declared calculation over grounded operands.
- FastAPI service on PostgreSQL: runs, steps, tool calls, findings, proposed actions, a
  review state machine, an append-only audit log enforced by triggers, and an outbox that
  executes approved actions at most once.
- Next.js review UI: run timeline with every tool call and SQL statement, numbers linked
  to the cells they came from, review queue, audit log.
- Ollama by default (`qwen3:8b`), OpenAI and Anthropic optional, a deterministic demo
  model, and record/replay cassettes for CI.
- Golden set of 54 questions with SQL-computed answer keys, scored and gated with
  evalproof; a live `qwen3:8b` run recorded in MEASUREMENTS.md.
- OpenTelemetry traces from the API, agent and MCP server to Jaeger; JSON logs with run ids.
