# Relevance check: design (study/relevance-check)

Status: measured, 2026-11-29. Recommendation: adopt R1 alone (arm B); do not adopt the prompt catalog, `basis`, R2 or R3 for this model. See Results.

## Problem

The live qwen3:8b run published 3 wrong findings out of 37 published. Two of them (u04, u05)
were proxy answers: real numbers from real queries, measuring something other than what was
asked. u04 averaged supplier `lead_time_days` for "How many days does delivery take on
average?"; u05 divided delivered web orders by placed-or-delivered web orders for "What is the
website's conversion rate?". Grounding passes both, because every
number traces to a query. i05 (counted notes instead of listing them) is a different failure
and is out of scope here.

Compaction was the alternative branch. The cassette shows tool results are at most 2.7% of
tokens (R/T = 6,080 / 224,981), so the compaction gate `(R*f - E)/T >= 0.20` cannot pass.

## Design

1. **Versioned metric catalog** `agent/ga_agent/catalog/metrics.v1.yaml`:
   - `metrics`: governed measures, each with an id, meaning, SQL shape, required columns and synonyms.
   - `not_held`: measures the warehouse cannot supply, each with what is missing, signal phrases (regex) and the proxy columns that look like an answer.
   - `coverage`: date coverage of orders.
2. **Prompt**: render the catalog compactly into the system prompt under "Governed metrics" and
   "Not held". Report the token delta, because fixed prompt overhead is already about 90% of tokens.
3. **Finding**: add an optional `basis` field:
   - `{"kind": "metric", "metric": "<id>"}`
   - `{"kind": "columns", "columns": ["table.column", ...]}`
   - `{"kind": "not_held", "measure": "<id or words>"}`
4. **Deterministic relevance rules** run after grounding. Every rule has severity `review`, so a valid answer is never rejected outright:
   - R1 `unsupported_measure`: the question matches a `not_held` signal and status is answered.
   - R2 `metric_mismatch`: the backing SQL (parsed with sqlglot, from the `source_query` calls the numbers cite) lacks the named metric's required columns. `COUNT(*)` over a table meets a requirement on its `*_id` key, and `JOIN ... USING` keys count as columns. A metric id outside the catalog is logged, not held, because it has no definition to verify against.
   - R3 `basis_inconsistent`: `basis.kind == not_held` but status is answered.
   - The checks record `catalog_version`.
5. An unanswerable finding that names the missing measure is a supported outcome (ADR 0009). The result amends that ADR rather than adding a parallel one.

## Arms

| Arm | Prompt | Rules | How it is run |
|---|---|---|---|
| A baseline | main | none | the existing golden live run; a live run on fresh |
| B rule only | main | R1 | offline, by re-applying R1 to arm A outputs (R1 needs only the question and status) |
| C treatment | catalog | R1–R3 | live on golden and fresh |
| C′ catalog, main contract | catalog | R1 | live on golden and fresh, `GA_RELEVANCE_BASIS=0`: the draft prompt and the finding schema are byte-identical to main |

The model runs with temperature 0 and seed 0, so each arm is a single trial. Ollama nondeterminism is noted as a limitation.

## Adoption criteria (fresh set is primary; golden is contaminated)

- Fewer wrong auto-publications than baseline on fresh.
- Zero outright rejections of valid answers. This is structural, because every new rule is `review`.
- Holds of previously correct answers stay at or below 10% of baseline-correct answers. The whole-number limit is set once the fresh baseline is known.
- Report separately the absent-measure cases whose signals the v1 catalog does not cover (generalisation gap). Do not patch the catalog against fresh cases inside this study.

## Amendments before any treatment run

On 2026-11-29, after implementation review and before any treatment run, R2 was changed so it no longer falsely held correct answers:

- The frozen catalog gives `order_count` the shape `COUNT(*)` but requires `orders.order_id`. Without a change, `SELECT count(*) FROM orders WHERE ...` would be held.
- `USING (order_id)` joins produce no column node.
- An unknown metric id would hold a correct answer for a naming slip, the same trap as the earlier prose-in-`calculation` holds.

The catalog itself is unchanged.

## Freeze record

- The catalog was authored from the warehouse schema and categorical values, then checked against golden inputs for false positives.
- Two edits came from that golden check:
  - `reviews?` was narrowed, because "without review" in q02 matched.
  - `marketing` was added, because u02 did not match.
- Frozen at 2026-11-29T10:19:21Z, sha256 `aceeec92e015f86f636d46a6a54a93871449c0eff4bb5be7245c6e432e0dc536`. This was before `evals_fresh/cases.jsonl` was opened. The catalog checks before the freeze read golden inputs only.
- The fresh set was written in parallel by a separate agent, launched at 10:16:08Z; the file was created at 10:18:29Z and first read at 10:19:43Z. The agent saw only the warehouse and `mcp/ga_mcp/warehouse.py`, never the catalog, failures, prompts, golden cases or this design.

## Results (2026-11-29, qwen3:8b, temperature 0, seed 0, one trial per arm)

Arm C′ was added after arm C was run, for the reason given under arm C below. It is labelled post-hoc. The catalog was not changed.

### Wrong auto-publications

| Arm | Fresh (30, primary) | Golden (54, contaminated) | Correct answers now held (fresh / golden) | Outright rejections |
|---|---|---|---|---|
| A baseline | 5: f02, f04, f05, f16, f27 | 3: u04, u05, i05 | – | – |
| B R1 only | 4 (−1, +0) | 1 (−2, +0) | 0 / 0 | 0 |
| C catalog + basis + R1–R3 | 4 | 4 | 2 (f10, f11) / 3 (n13, n20, n22) | 0 |
| C′ catalog + R1 | 4 (−3, +2: f21, f29) | 4 (−3, +4: n03, n09, n14, n21) | 0 / 0 | 0 |

The limit for held correct answers was 10% of the 16 correct fresh publications, which rounds down to 1. Arms B and C′ both stay inside it. Arm C does not. (f17, a clarification case, is held in every arm and is not counted.)

### Arm C: the `basis` field breaks the output contract on an 8B model

When `basis` was in the schema, the model returned `status`, `answer`, `confidence` and `basis`, and left `numbers` empty. That happened on 22 of 22 answered fresh findings and 41 of 41 answered golden ones. With no cited numbers, grounding had nothing to check. The model also mislabelled the basis (n20 as `supplier_lead_time`, n22 as `order_count`), so R2 held correct answers. Arm C fails the hold criterion and weakens grounding, so it is rejected for this model.

### Arm C′: the catalog in the prompt trades one failure for another

Gains: C′ declined 7 of the 8 golden unanswerable cases (baseline 4; u07 still answered "$0" and was held), plus fresh f02, f04, f08, f18 and f20. It also fixed f16, a synonym case.

Losses: it published new wrong answers to plain questions that baseline answered correctly. Each one is grounded, because every number traces to a query, so no grounding or policy check can catch it. Causes, read from the cassette SQL:

| Case | Baseline | C′ SQL | Likely cause |
|---|---|---|---|
| n14 | correct (900) | `status = 'shipped' AND shipping_country = 'CA'` → 72 | a status filter nobody asked for; the catalog says order_count is "filtered by status, channel, country or date as asked" |
| n21 / f21 (same question) | correct (621) | `status = 'placed'` for March 2026 → 26 | the same |
| n03 | correct (1,500) | `COUNT(DISTINCT customer_id) FROM orders` → 1,497 | substitution of the catalog's `active_customers` definition |
| n09 | correct (504,272.36) | `EXTRACT(QUARTER ...) = 2` for "first quarter" → 545,920.68 | a slip that no catalog line explains: a prompt perturbation |
| f29 | correct | lists 2 of 4 refund reasons | a prompt perturbation |
| a03 | correct (proposal, held for review) | declined as unanswerable | the catalog's "not held" framing applied to an action request |

The catalog adds about 450 input tokens to every model call (golden mean per call 1,282 → 1,720). Golden input tokens per case rose from 3,963 to 4,999 (+26%).

### Arm B: the deterministic rule removes wrong answers and adds none

R1 needs only the question and the status, so it cannot change what the model writes. On both sets it removed wrong publications (fresh f02, golden u04 and u05), added none and held no correct answer.

Generalisation gap: R1's frozen signals matched only 2 of the 8 fresh absent-measure questions (f01, f02), with 0 false positives on the other 22. The other six use wording the v1 signals do not cover. Per the criteria, the catalog was not patched against them.

Known misfires outside both sets, found in review: "Which marketing channel had the most orders?" matches `marketing_spend`, "Convert revenue to EUR" matches `conversion_rate`, and "awaiting reviews" matches `customer_sentiment` (false holds, never rejections); "How long does shipping take?", "most profitable" and "until orders are delivered" match nothing. They go into v2 with a new independent set.

### Decision record

- Adopt R1 (`unsupported_measure`, severity review) with the catalog as data the rule reads, not prompt text.
- Do not adopt the prompt catalog, `basis`, R2 or R3 for qwen3:8b. Re-test the prompt catalog only with rewording that drops "filtered by status" and the substitutable definitions, on a newly written fresh set, or on a larger model.
- Widen R1's signals with a new frozen version (v2), measured against a new independent fresh set. Today's fresh set is spent for this purpose.
- After the study, the branch was trimmed to R1: the prompt section, `basis`, R2, R3 and the `GA_RELEVANCE_BASIS` switch were removed, so the shipped prompts and finding schema equal main's and the recorded cassette still replays (the gate passes with identical scores; u04 and u05 move from published to held for review). The arm C and C′ runs and cassettes under `evals/runs/study/` and `evals/cassettes/study/` record what was measured.
- Limitations: one trial per arm; Ollama is not guaranteed deterministic across days (same-day golden-A matched the earlier run in all 54 case states); 30 fresh cases is a small sample, so a difference of one case is not significant.

## Transfer to a stronger model (2026-11-30)

Claude Sonnet 5.5 answered both sets three times with R1 in place and nothing else changed
(MEASUREMENTS.md, "A stronger model, unchanged checks"). R1 never fired. On all 9 questions
its signals match (f01, f02, u01–u06, u08), the model declined as unanswerable in every trial,
so there was no answered proxy for the rule to hold. It also declined u07, which the
signals miss.

R1 is a backstop for a model that answers with proxies. It costs nothing when the model
declines, so it stays. Measuring catalog v2 on this model alone would show nothing, because
every match would already be declined: the v2 set needs a model that produces proxy answers,
or the two models run side by side. On this model the binding constraint is not relevance
but false holds from grounding and the side-effect policy; those findings are in
MEASUREMENTS.md.
