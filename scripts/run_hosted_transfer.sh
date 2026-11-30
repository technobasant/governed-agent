#!/usr/bin/env bash
# Hosted transfer check: the fresh (30) and golden (54) sets through Claude Sonnet 5.5 via a
# local model runner that accepts a JSON schema for structured output, run once per call, three
# trials each. GA_HOSTED_BIN must point to that runner. Trial 1 is recorded to cassettes; every
# model call is written to a usage log (tokens per input bucket, timings, list-price estimate;
# no prompt text).
#
#   GA_HOSTED_BIN=/path/to/runner scripts/run_hosted_transfer.sh [TRIALS]
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ -z "${GA_HOSTED_BIN:-}" ]]; then
  echo "GA_HOSTED_BIN must be set to the model runner (a path to the executable)." >&2
  exit 1
fi
MODEL="${GA_HOSTED_MODEL:-hosted-json:claude-sonnet-5-5}"
OUT=evals/runs/hosted
CAS=evals/cassettes/hosted
mkdir -p "$OUT" "$CAS"
TRIALS="${1:-3}"
for t in $(seq 1 "$TRIALS"); do
  for set in fresh golden; do
    if [[ $set == fresh ]]; then suite=evals_fresh/suite.yaml; else suite=evals/suite.yaml; fi
    name="$set-sonnet-5-5-t$t"
    rm -f "$OUT/$name.usage.jsonl"  # the usage log is appended to, so start each run empty
    rec=()
    if [[ $t == 1 ]]; then
      rm -f "$CAS/$set-sonnet-5-5.jsonl"
      rec=(GA_EVAL_RECORD="$CAS/$set-sonnet-5-5.jsonl")
    fi
    echo "== $name $(date -u +%FT%TZ)"
    env GA_EVAL_MODEL="$MODEL" GA_USAGE_LOG="$OUT/$name.usage.jsonl" ${rec[@]+"${rec[@]}"} \
      uv run --group eval evalproof run "$suite" --no-cache \
      --label "Claude Sonnet 5.5 via governed-agent ($set, trial $t)" --out "$OUT/$name.json" \
      2>&1 | tail -12
  done
done
echo "== done $(date -u +%FT%TZ)"
