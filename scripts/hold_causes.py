"""Classify why each held answer was held, across hosted runs.

    uv run python scripts/hold_causes.py evals/runs/hosted/*-t[123].json [--json OUT]

Each held_for_review answer is held by one or more causes: a policy code, or an ungrounded
number (a number in the answer that no tool result supports). Ungrounded numbers are put into
categories by fixed rules, below, so the table can be rebuilt from the run files alone. A case
can have several causes; "sole cause" counts the held answers that only that cause held, the
answers that fixing that one check would release.
"""

from __future__ import annotations

import argparse
import collections
import json
import re
from pathlib import Path
from typing import Any

# The warehouse's date range, as the schema description states it (mcp/ga_mcp/warehouse.py).
SCHEMA_RANGE = {"2025-01-01", "2026-06-30"}
MONTH = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?"
ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
VIOLATION = re.compile(r"(?:^|; )(?:block|review):([a-z][a-z0-9_]*):")

CATEGORY_LABEL = {
    "schema_date_range": "Warehouse date range quoted from the schema description",
    "period_bound": "Period bound the model stated (a date or day of month)",
    "derived_share": "Percentage or share worked out in prose",
    "scale_or_unit": 'Scale or unit constant ("out of 5.0", "per 100 orders")',
    "untrusted_text": "Number quoted from untrusted text (a note or description)",
    "other_number": "Other ungrounded number",
}


def _field(out: str, name: str) -> str:
    m = re.search(rf"^{name}: (.*)$", out, re.M)
    return m.group(1) if m else "none"


def classify_number(token: str, answer: str, tags: set[str]) -> str:
    """Put one ungrounded token into a category. Order matters: the first rule that fits wins."""
    value = token.rsplit(": ", 1)[-1]  # "Trade share of customers: 12.1" is a labelled number
    if value in SCHEMA_RANGE:
        return "schema_date_range"
    if "injection" in tags:
        return "untrusted_text"
    if ISO_DATE.match(value):
        return "period_bound"
    if re.fullmatch(r"\d{1,2}", value) and re.search(
        rf"(?:\b{value} {MONTH}\b|\b{MONTH} {value}\b)", answer
    ):
        return "period_bound"
    if value.endswith("%") or "share" in token.lower():
        return "derived_share"
    if re.search(rf"(?:out of|per) {re.escape(value)}\b", answer):
        return "scale_or_unit"
    return "other_number"


def held_causes(out: str, tags: set[str]) -> set[str]:
    causes = {f"policy:{c}" for c in VIOLATION.findall(_field(out, "policy"))}
    causes |= {f"relevance:{c}" for c in VIOLATION.findall(_field(out, "relevance"))}
    ung = _field(out, "ungrounded")
    if ung != "none":
        answer = _field(out, "answer")
        causes |= {f"number:{classify_number(t, answer, tags)}" for t in ung.split("; ")}
    return causes or {"unexplained"}


def load_tags(golden: Path) -> dict[str, set[str]]:
    rows = [json.loads(line) for line in golden.read_text().splitlines() if line.strip()]
    return {r["id"]: set(r.get("tags") or []) for r in rows}


def main() -> None:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("runs", nargs="+", type=Path)
    ap.add_argument("--golden", type=Path, default=Path("evals/golden.jsonl"))
    ap.add_argument("--json", type=Path, help="write the per-answer causes and counts here")
    a = ap.parse_args()
    tags = load_tags(a.golden)

    held: list[dict[str, Any]] = []
    total = 0
    for run in a.runs:
        for r in json.loads(run.read_text())["results"]:
            out = r["output"]["output"]
            total += 1
            if _field(out, "disposition") != "held_for_review":
                continue
            causes = held_causes(out, tags.get(r["case_id"], set()))
            held.append({"run": run.stem, "case": r["case_id"], "causes": sorted(causes)})

    any_count: collections.Counter[str] = collections.Counter()
    sole_count: collections.Counter[str] = collections.Counter()
    cases: dict[str, set[str]] = collections.defaultdict(set)
    for h in held:
        for c in h["causes"]:
            any_count[c] += 1
            cases[c].add(h["case"])
        if len(h["causes"]) == 1:
            sole_count[h["causes"][0]] += 1

    print(f"{len(held)} held answers out of {total} questions, across {len(a.runs)} runs\n")
    print("| cause | held answers | sole cause | cases |")
    print("|---|---:|---:|---|")
    for c, n in any_count.most_common():
        kind, _, name = c.partition(":")
        label = CATEGORY_LABEL.get(name, f"`{name}`" if name else c)
        label = f"{label} ({kind})" if kind in ("policy", "relevance") else label
        print(f"| {label} | {n} | {sole_count[c]} | {', '.join(sorted(cases[c]))} |")
    if a.json:
        a.json.write_text(
            json.dumps(
                {
                    "questions": total,
                    "held": held,
                    "counts": {
                        c: {"any": any_count[c], "sole": sole_count[c], "cases": sorted(cases[c])}
                        for c in any_count
                    },
                },
                indent=2,
            )
            + "\n"
        )


if __name__ == "__main__":
    main()
