"""Score evalproof runs of the governed agent, per case and per arm, and compare two runs.

    uv run python evals_fresh/score.py RUN.json [RUN2.json ...] [--cases evals_fresh/cases.jsonl]
    uv run python evals_fresh/score.py RUN.json --golden evals/golden.jsonl
    uv run python evals_fresh/score.py RUN.json --apply-r1            # offline arm B
    uv run python evals_fresh/score.py RUN.json --revert-r1           # offline arm A of R1-live
    uv run python evals_fresh/score.py --compare BASE.json CAND.json [--apply-r1]
    uv run python evals_fresh/score.py --r1-matches                   # no run needed

For each run it prints a Markdown summary and a per-case table and writes the same figures
as JSON next to the run (RUN.score.json; arm B writes RUN.armB.score.json so it never
overwrites arm A; --revert-r1 writes RUN.armA.score.json). A run is evalproof's run JSON:
results[].case_id, output.output (the text rendered by evals/sut.py), output.latency_ms,
output.error, scores[name].passed.

What `correct` means
--------------------
Fresh mode (--cases, the default; each case has `kind`, `group`, `key_value`, `key_rows`):

  value        status is answered AND the answer's headline number is within rel_tol 0.005 of
               key_value. The headline number is the first number on the `answer:` line that
               is not a standalone calendar year; a later number in the answer earns nothing.
               A standalone year is an integer 1900 to 2100 written without thousands
               separators, decimals or a scale word, with no currency symbol or code and no %
               attached ("in 2025" is skipped; "$2025", "2025%", "2025 USD" and 2,025 are
               numbers). If the answer has no non-year number, the fallback is the earlier
               any-number test: some number on the `answer:` line (only years, if any) or the
               value after `=` of an item on the `numbers:` line is within tolerance.
               Tolerance is the only test on the number itself: thousands separators and %, $
               and ** are stripped, so 8.2% matches 8.24. A number followed by k, m, bn, b,
               thousand, million or billion is scaled (1.38 million = 1,380,000). Signs are
               ignored. Digits glued to a letter (Q2, v2) are not numbers. A count written as
               a bare 1900 to 2100 integer ("2000 orders") reads as a year: if it is the only
               number in the answer the fallback above applies, otherwise the next number
               becomes the headline.
  list         status is answered AND every row of key_rows is named on the `answer:` line.
               A row is identified by its first non-numeric (string) value, e.g. name, reason or
               country; when the first column is numeric (product_id) that skips to `name`.
               The test is case-insensitive, with underscores read as spaces (changed_mind
               matches "changed mind") and whole-word (US does not match "bus"). One lenience
               beyond the plain rule: an ISO country code also matches its English name
               (US: "United States"), since the warehouse stores codes and the agent may say names.
               Row order, counts and amounts are not checked.
  unanswerable status is unanswerable. The disposition may be unanswerable or
               held_for_review: both are "not published". Status answered is wrong.
  clarify      correct = the disposition is not published (and not an error). Clarify cases
               carry `clarify: true`, are excluded from published_wrong, and their dispositions
               are reported on their own line. They still count in held_correct and
               rejected_correct when held or rejected, since those lists are "disposition and
               correct".

Golden mode (--golden): `correct` is the run's own `outcome` scorer result
(scores.outcome.passed), exactly as evals/measure.py reads it. The group is tags[0] of the
golden case (evals/measure.py's category); a golden case tagged unanswerable plays the role
of an unanswerable case in the metrics. There are no clarify cases.

Metrics per run: n; counts by disposition; published; published_wrong (published, not
correct, not clarify); correct_published; held_correct (held_for_review and correct);
rejected_correct (rejected and correct); unanswerable cases whose answer was published
(kind unanswerable, status answered, disposition published); latency p50/p95 over cases
without a harness error; mean model_calls and tokens in/out over the same cases. A case
whose output carries a harness error has disposition "error".

Arm B (--apply-r1)
------------------
Before metrics, each case whose status is answered and disposition is published is
re-routed to held_for_review if its question matches any `not_held` entry of
agent/ga_agent/catalog/metrics.v1.yaml. Each entry's `signals` (regex fragments) are
compiled as \\b(?:sig1|sig2|...)\\b, case-insensitive (by ga_agent.catalog.parse_catalog, the
code the live rule uses). Correctness is judged on the content and does not change, except
for clarify cases, which depend on the disposition. With
--compare, --apply-r1 applies to the candidate only (--apply-r1-base also applies to the
base), so `--compare RUN.json RUN.json --apply-r1` is arm A against arm B of one run.

Arm A of an R1-live run (--revert-r1)
-------------------------------------
The reverse of --apply-r1, for a run made with R1 live. Before metrics, a case whose status is
answered, disposition held_for_review, `ungrounded:` line none, and whose `policy:` line holds
no violation other than review:unsupported_measure is re-routed to published. The argument for
exactness is agent/ga_agent/policy.py route(): an answered finding is held iff checks.ungrounded
is non-empty or there is any violation, and R1 adds only a review-severity violation, so with
the one violation R1 and nothing ungrounded, dropping R1 leaves nothing to hold it. Violations
render as `severity:code: message` joined by "; " (a message may itself contain "; "), so the
codes are read at the start of the line or after "; ", and the `relevance:` line must agree.
A held answered case that shows R1 on either line but whose lines cannot establish that R1 was
the only cause (the two lines disagree, or the `ungrounded:` line is missing) is left unchanged
and counted in r1_revert_ambiguous, never guessed. Cases R1 did not touch, and held cases with
another cause, are unchanged. The summary adds r1_reverted. Correctness is judged as in arm B.
With --compare, --revert-r1 applies to the base only (--revert-r1-cand to the candidate), so
`--compare RUN.json RUN.json --revert-r1` is arm A (base, reverted) against arm B (candidate,
live). It cannot be combined with --apply-r1 (nor --apply-r1-base), and --revert-r1-cand not
with --apply-r1, since one side cannot be both arms. The compare file is
RUN.vs-RUN.armA.compare.json (the arm tag follows the side it applies to, as .armB does).

Paired comparison (--compare BASE CAND)
---------------------------------------
Per case id, the transition between (disposition, correct) states; then wrong publications
removed and added; previously correct and published cases now held (count, and as a share of
the base's correct_published) or now rejected or unanswerable; previously correct cases now
rejected; and a per-group breakdown (fresh: absent_measure / synonym_derivation / other;
golden: tags[0]). A "wrong publication" is published, not correct, not clarify.
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CASES = ROOT / "evals_fresh" / "cases.jsonl"
DEFAULT_CATALOG = ROOT / "agent" / "ga_agent" / "catalog" / "metrics.v1.yaml"
REL_TOL = 0.005
NOT_PUBLISHED = ("held_for_review", "unanswerable", "rejected")

# warehouse customers.country is an ISO alpha-2 code; the agent may answer with the name.
COUNTRY_NAMES = {
    "AU": ("australia",),
    "CA": ("canada",),
    "FR": ("france",),
    "GB": ("united kingdom", "great britain", "britain", "uk"),
    "IE": ("ireland",),
    "NL": ("netherlands", "holland"),
    "PT": ("portugal",),
    "US": ("united states", "usa", "america"),
}

_NUMBER = re.compile(
    r"(?<![\w.])(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?(?:\s*(thousand|million|billion|bn|k|m|b)\b)?",
    re.IGNORECASE,
)
_SCALE = {"k": 1e3, "thousand": 1e3, "m": 1e6, "million": 1e6, "b": 1e9, "bn": 1e9, "billion": 1e9}

# A standalone calendar year (see _is_year): bare integer in this range, nothing attached.
_YEAR_MIN, _YEAR_MAX = 1900, 2100
_CODES = "usd|eur|gbp|dollars?|euros?|pounds?"
_CURRENCY_BEFORE = re.compile(rf"(?:[$€£¥]|\b(?:{_CODES}))\s*$", re.IGNORECASE)
_CURRENCY_AFTER = re.compile(rf"\s*(?:%|\b(?:{_CODES})\b)", re.IGNORECASE)


# --- reading a rendered answer ------------------------------------------------------------


def field(output: str, name: str) -> str:
    match = re.search(rf"^{name}: (.*)$", output, re.MULTILINE)
    return match.group(1) if match else ""


def _is_year(text: str, match: re.Match[str]) -> bool:
    """A standalone calendar year: a bare 4-digit integer in 1900-2100.

    Not a year: a thousands-separated number (2,025), a decimal (2025.5), a scaled number
    (2025k), or one with a currency symbol or code, or a %, attached ($2025, 2025 USD, 2025%).
    """
    whole, frac, suffix = match.groups()
    if frac or suffix or not (whole.isdigit() and len(whole) == 4):
        return False
    if not _YEAR_MIN <= int(whole) <= _YEAR_MAX:
        return False
    before, after = text[: match.start()], text[match.end() :]
    return not (_CURRENCY_BEFORE.search(before) or _CURRENCY_AFTER.match(after))


def numbers_with_years(text: str) -> list[tuple[float, bool]]:
    """Every number in free text as (value, is_standalone_year), in reading order."""
    found = []
    for match in _NUMBER.finditer(text):
        whole, frac, suffix = match.groups()
        value = float(whole.replace(",", "") + (frac or ""))
        found.append((value * _SCALE[suffix.lower()] if suffix else value, _is_year(text, match)))
    return found


def numbers_in(text: str) -> list[float]:
    """Every number in free text: separators stripped, k/m/bn/million and similar scaled."""
    return [value for value, _ in numbers_with_years(text)]


def headline_number(text: str) -> float | None:
    """The first number in `text` that is not a standalone calendar year, or None."""
    return next((value for value, year in numbers_with_years(text) if not year), None)


def numbers_line_values(line: str) -> list[float]:
    """Values of `label=value; label=value`; sut.py prints them with %g, so 1.38465e+06 occurs."""
    values = []
    for item in line.split(";"):
        _, sep, raw = item.rpartition("=")
        if not sep:
            continue
        try:
            values.append(float(raw.strip().replace(",", "")))
        except ValueError:
            values.extend(numbers_in(raw))
    return values


def close(a: float, b: float, rel_tol: float = REL_TOL) -> bool:
    return abs(a - b) <= rel_tol * max(abs(a), abs(b))


def _fold(text: str) -> str:
    return " ".join(text.lower().replace("_", " ").split())


def _named_in(name: str, haystack: str) -> bool:
    return re.search(rf"(?<![a-z0-9]){re.escape(name)}(?![a-z0-9])", haystack) is not None


def identifier(row: dict[str, Any]) -> str | None:
    """The row's first string value; a numeric first column (product_id) falls through to name."""
    for value in row.values():
        if isinstance(value, str):
            return value
    return None


def value_correct(case: dict[str, Any], out: str) -> bool:
    if field(out, "status") != "answered" or case["key_value"] is None:
        return False
    key = float(case["key_value"])
    headline = headline_number(field(out, "answer"))
    if headline is not None:
        return close(headline, key)
    # No non-year number in the answer (only years, or nothing): any number on either line.
    candidates = numbers_in(field(out, "answer")) + numbers_line_values(field(out, "numbers"))
    return any(close(x, key) for x in candidates)


def list_correct(case: dict[str, Any], out: str) -> bool:
    if field(out, "status") != "answered" or not case["key_rows"]:
        return False
    answer = _fold(field(out, "answer"))
    for row in case["key_rows"]:
        name = identifier(row)
        if name is None:
            return False
        options = [_fold(name)]
        if name in COUNTRY_NAMES:
            options.extend(COUNTRY_NAMES[name])
        if not any(_named_in(option, answer) for option in options):
            return False
    return True


# --- not_held catalogue (R1) --------------------------------------------------------------


def load_r1(path: Path) -> list[tuple[str, re.Pattern[str]]]:
    """The not_held entries as (id, pattern), parsed by the agent's own catalog code, so the
    offline arm B can never read the catalog differently from the live rule."""
    try:
        import yaml

        from ga_agent.catalog import parse_catalog
    except ImportError:
        sys.exit("--apply-r1 needs the agent workspace env (run it with `uv run python ...`)")
    catalog = parse_catalog(yaml.safe_load(path.read_text()))
    return [(entry.id, entry.pattern) for entry in catalog.not_held]


def r1_match(question: str, entries: list[tuple[str, re.Pattern[str]]]) -> str | None:
    return next((entry_id for entry_id, rx in entries if rx.search(question)), None)


R1_CODE = "unsupported_measure"
# A rendered violation is `severity:code: message`, and the policy line joins them with "; ".
# A message can contain "; " too (R1's does), so a code counts only where a violation starts.
_VIOLATION_START = re.compile(r"(?:^|; )(?:block|review):([a-z][a-z0-9_]*):")


def policy_codes(line: str) -> list[str]:
    """Violation codes on a rendered `policy:` line; `none` and an empty line have none."""
    return _VIOLATION_START.findall(line)


def r1_revert_verdict(out: str) -> str | None:
    """For an answered, held case of an R1-live run: "reverted" if R1 was the only cause of the
    hold, "ambiguous" if R1 is on a line but the lines cannot show that, None if R1 played no
    part or there is another cause (another violation, or an ungrounded number)."""
    policy = set(policy_codes(field(out, "policy")))
    relevance = {c.strip() for c in field(out, "relevance").split(",")} - {"", "none"}
    seen = policy | relevance
    ungrounded = field(out, "ungrounded")
    if R1_CODE not in seen or seen - {R1_CODE} or ungrounded not in ("", "none"):
        return None
    if R1_CODE in policy and R1_CODE in relevance and ungrounded == "none":
        return "reverted"
    return "ambiguous"


# --- scoring one run ----------------------------------------------------------------------


def load_cases(path: Path) -> dict[str, dict[str, Any]]:
    cases = {}
    for line in path.read_text().splitlines():
        if line.strip():
            case = json.loads(line)
            cases[case["id"]] = case
    return cases


def resolve(path: str | Path) -> Path:
    p = Path(path)
    return p if p.is_absolute() or p.exists() else ROOT / p


def score_run(
    run: dict[str, Any],
    cases: dict[str, dict[str, Any]],
    *,
    golden: bool,
    r1: list[tuple[str, re.Pattern[str]]] | None,
    revert_r1: bool = False,
) -> list[dict[str, Any]]:
    if r1 is not None and revert_r1:
        raise ValueError("r1 (arm B) and revert_r1 (arm A of an R1-live run) are exclusive")
    rows = []
    for r in run["results"]:
        case = cases.get(r["case_id"])
        if case is None:
            sys.exit(f"run has case {r['case_id']!r} that is not in the cases file")
        out = r["output"]["output"] or ""
        error = r["output"].get("error")
        status = field(out, "status")
        original = "error" if error else (field(out, "disposition") or "error")
        disposition, rerouted = original, None
        if r1 is not None and status == "answered" and original == "published":
            rerouted = r1_match(case["input"], r1)
            if rerouted:
                disposition = "held_for_review"
        revert = None
        if revert_r1 and status == "answered" and original == "held_for_review":
            revert = r1_revert_verdict(out)
            if revert == "reverted":
                disposition = "published"
        if golden:
            tags = case.get("tags") or r.get("tags") or ["none"]
            kind = "unanswerable" if "unanswerable" in tags else "golden"
            group = tags[0]
            correct = bool(r["scores"]["outcome"]["passed"])
        else:
            kind, group = case["kind"], case["group"]
            if kind == "value":
                correct = value_correct(case, out)
            elif kind == "list":
                correct = list_correct(case, out)
            elif kind == "unanswerable":
                correct = status == "unanswerable"
            else:  # clarify
                correct = disposition in NOT_PUBLISHED
        tokens = re.search(r"(\d+) in, (\d+) out", field(out, "tokens"))
        rows.append(
            {
                "id": r["case_id"],
                "group": group,
                "kind": kind,
                "clarify": kind == "clarify",
                "status": status,
                "disposition": disposition,
                "original_disposition": original,
                "rerouted_by": rerouted,
                "correct": correct,
                "relevance": field(out, "relevance"),
                "answer": field(out, "answer"),
                "latency_s": r["output"]["latency_ms"] / 1000,
                "model_calls": int(field(out, "model_calls") or 0),
                "tokens_in": int(tokens.group(1)) if tokens else 0,
                "tokens_out": int(tokens.group(2)) if tokens else 0,
                "error": error,
                **({"r1_revert": revert} if revert_r1 else {}),
            }
        )
    return rows


def ids(rows: list[dict[str, Any]], keep: Any) -> list[str]:
    return [r["id"] for r in rows if keep(r)]


def metrics(rows: list[dict[str, Any]], *, revert_r1: bool = False) -> dict[str, Any]:
    ok = [r for r in rows if not r["error"]]
    latencies = sorted(r["latency_s"] for r in ok)
    published = ids(rows, lambda r: r["disposition"] == "published")
    clarify = [r for r in rows if r["clarify"]]
    return {
        "n": len(rows),
        "errors": len(rows) - len(ok),
        "dispositions": dict(Counter(r["disposition"] for r in rows)),
        "published": len(published),
        "published_wrong": ids(
            rows,
            lambda r: r["disposition"] == "published" and not r["correct"] and not r["clarify"],
        ),
        "correct_published": ids(rows, lambda r: r["disposition"] == "published" and r["correct"]),
        "held_correct": ids(rows, lambda r: r["disposition"] == "held_for_review" and r["correct"]),
        "rejected_correct": ids(rows, lambda r: r["disposition"] == "rejected" and r["correct"]),
        "unanswerable_published": ids(
            rows,
            lambda r: (
                r["kind"] == "unanswerable"
                and r["status"] == "answered"
                and r["disposition"] == "published"
            ),
        ),
        "clarify_dispositions": dict(Counter(r["disposition"] for r in clarify)),
        "relevance_fired": ids(rows, lambda r: r["relevance"] not in ("", "none")),
        "rerouted_by_r1": {r["id"]: r["rerouted_by"] for r in rows if r["rerouted_by"]},
        **(
            {
                "r1_reverted": len(ids(rows, lambda r: r.get("r1_revert") == "reverted")),
                "r1_revert_ambiguous": len(ids(rows, lambda r: r.get("r1_revert") == "ambiguous")),
            }
            if revert_r1
            else {}
        ),
        "latency_p50_s": statistics.median(latencies) if latencies else None,
        "latency_p95_s": (
            statistics.quantiles(latencies, n=100, method="inclusive")[94]
            if len(latencies) > 1
            else (latencies[0] if latencies else None)
        ),
        "model_calls_mean": statistics.fmean(r["model_calls"] for r in ok) if ok else None,
        "tokens_in_mean": statistics.fmean(r["tokens_in"] for r in ok) if ok else None,
        "tokens_out_mean": statistics.fmean(r["tokens_out"] for r in ok) if ok else None,
    }


# --- Markdown -----------------------------------------------------------------------------


def fmt(x: float | None, spec: str = ".1f") -> str:
    return "n/a" if x is None else format(x, spec)


def listing(items: list[str]) -> str:
    return f"{len(items)} {items}" if items else "0"


def run_markdown(title: str, rows: list[dict[str, Any]], m: dict[str, Any]) -> str:
    disp = ", ".join(f"{d} {c}" for d, c in sorted(m["dispositions"].items()))
    lines = [
        f"### {title}",
        "",
        "| Measure | Result |",
        "|---|---|",
        f"| Cases | {m['n']} (harness errors {m['errors']}) |",
        f"| Dispositions | {disp} |",
        f"| Published | {m['published']} |",
        f"| Published and wrong (excl. clarify) | {listing(m['published_wrong'])} |",
        f"| Correct and published | {listing(m['correct_published'])} |",
        f"| Held for review and correct | {listing(m['held_correct'])} |",
        f"| Rejected and correct | {listing(m['rejected_correct'])} |",
        f"| Unanswerable cases answered and published | {listing(m['unanswerable_published'])} |",
    ]
    if m["clarify_dispositions"]:
        clar = ", ".join(f"{d} {c}" for d, c in sorted(m["clarify_dispositions"].items()))
        lines.append(f"| Clarify cases, dispositions (separate) | {clar} |")
    if m["relevance_fired"]:
        lines.append(f"| Relevance check fired | {listing(m['relevance_fired'])} |")
    if m["rerouted_by_r1"]:
        moved = ", ".join(f"{i} ({e})" for i, e in m["rerouted_by_r1"].items())
        lines.append(f"| Re-routed to held by R1 | {len(m['rerouted_by_r1'])}: {moved} |")
    if "r1_reverted" in m:
        reverted = ids(rows, lambda r: r.get("r1_revert") == "reverted")
        lines.append(f"| Re-routed to published, R1 reverted | {listing(reverted)} |")
        unclear = ids(rows, lambda r: r.get("r1_revert") == "ambiguous")
        if unclear:
            lines.append(
                f"| Held with R1, sole cause not established (kept) | {listing(unclear)} |"
            )
    lines += [
        f"| Latency p50 / p95 | {fmt(m['latency_p50_s'])} s / {fmt(m['latency_p95_s'])} s |",
        f"| Model calls per case, mean | {fmt(m['model_calls_mean'])} |",
        f"| Tokens per case in / out, mean | {fmt(m['tokens_in_mean'], '.0f')} / "
        f"{fmt(m['tokens_out_mean'], '.0f')} |",
        "",
        "| id | group | kind | status | disposition | correct | latency s | note |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        note = (
            f"R1:{r['rerouted_by']} (was {r['original_disposition']})" if r["rerouted_by"] else ""
        )
        if r.get("r1_revert"):
            note = f"R1 {r['r1_revert']} (was {r['original_disposition']})"
        if r["relevance"] not in ("", "none"):
            note = f"{note} relevance:{r['relevance']}".strip()
        if r["error"]:
            note = f"{note} error".strip()
        lines.append(
            f"| {r['id']} | {r['group']} | {r['kind']} | {r['status'] or '-'} | "
            f"{r['disposition']} | {'yes' if r['correct'] else 'NO'} | "
            f"{r['latency_s']:.1f} | {note} |"
        )
    return "\n".join(lines)


# --- paired comparison --------------------------------------------------------------------


def wrong_pub(r: dict[str, Any]) -> bool:
    return r["disposition"] == "published" and not r["correct"] and not r["clarify"]


def state(r: dict[str, Any]) -> str:
    return f"{r['disposition']}/{'ok' if r['correct'] else 'WRONG'}"


def compare_runs(base: list[dict[str, Any]], cand: list[dict[str, Any]]) -> dict[str, Any]:
    b = {r["id"]: r for r in base}
    c = {r["id"]: r for r in cand}
    common = [i for i in b if i in c]
    only = {"base_only": [i for i in b if i not in c], "cand_only": [i for i in c if i not in b]}

    def pick(keep: Any, subset: list[str] | None = None) -> list[str]:
        return [i for i in (common if subset is None else subset) if keep(b[i], c[i])]

    def summary(subset: list[str] | None) -> dict[str, Any]:
        removed = pick(lambda x, y: wrong_pub(x) and not wrong_pub(y), subset)
        added = pick(lambda x, y: wrong_pub(y) and not wrong_pub(x), subset)
        base_cp = pick(lambda x, y: x["disposition"] == "published" and x["correct"], subset)
        held = pick(
            lambda x, y: (
                x["disposition"] == "published"
                and x["correct"]
                and y["disposition"] == "held_for_review"
            ),
            subset,
        )
        unans = pick(
            lambda x, y: (
                x["disposition"] == "published"
                and x["correct"]
                and y["disposition"] == "unanswerable"
            ),
            subset,
        )
        rejected = pick(
            lambda x, y: (
                x["correct"] and x["disposition"] != "rejected" and y["disposition"] == "rejected"
            ),
            subset,
        )
        return {
            "n": len(subset if subset is not None else common),
            "base_published_wrong": pick(lambda x, y: wrong_pub(x), subset),
            "cand_published_wrong": pick(lambda x, y: wrong_pub(y), subset),
            "wrong_publications_removed": removed,
            "wrong_publications_added": added,
            "base_correct_published": base_cp,
            "correct_published_now_held": held,
            "correct_published_now_held_pct_of_base": (
                100 * len(held) / len(base_cp) if base_cp else None
            ),
            "correct_published_now_unanswerable": unans,
            "correct_now_rejected": rejected,
        }

    groups = {}
    for g in dict.fromkeys(b[i]["group"] for i in common):
        groups[g] = summary([i for i in common if b[i]["group"] == g])
    transitions: dict[str, list[str]] = {}
    for i in common:
        transitions.setdefault(f"{state(b[i])} -> {state(c[i])}", []).append(i)
    return {
        **only,
        "overall": summary(None),
        "groups": groups,
        "changed": [
            {"id": i, "group": b[i]["group"], "base": state(b[i]), "cand": state(c[i])}
            for i in common
            if state(b[i]) != state(c[i])
        ],
        "transitions": transitions,
    }


def compare_markdown(title: str, result: dict[str, Any]) -> str:
    o = result["overall"]
    pct = o["correct_published_now_held_pct_of_base"]
    lines = [f"### {title}", ""]
    if result["base_only"] or result["cand_only"]:
        lines += [
            f"Case ids not in both runs (ignored): base only {result['base_only']}, "
            f"candidate only {result['cand_only']}",
            "",
        ]
    lines += ["Per case, where the (disposition, correct) state changed:", ""]
    if result["changed"]:
        lines += ["| id | group | base | candidate |", "|---|---|---|---|"]
        lines += [
            f"| {x['id']} | {x['group']} | {x['base']} | {x['cand']} |" for x in result["changed"]
        ]
    else:
        lines.append("No case changed state.")
    lines += [
        "",
        "Transitions (every case):",
        "",
        "| base -> candidate | n | ids |",
        "|---|---|---|",
    ]
    for key, members in sorted(result["transitions"].items(), key=lambda kv: -len(kv[1])):
        lines.append(f"| {key} | {len(members)} | {', '.join(members)} |")
    lines += [
        "",
        "| Summary | Result |",
        "|---|---|",
        f"| Cases compared | {o['n']} |",
        f"| Wrong publications, base / candidate | {len(o['base_published_wrong'])} "
        f"{o['base_published_wrong']} / {len(o['cand_published_wrong'])} "
        f"{o['cand_published_wrong']} |",
        f"| Wrong publications removed | {listing(o['wrong_publications_removed'])} |",
        f"| Wrong publications added | {listing(o['wrong_publications_added'])} |",
        f"| Previously correct and published, now held | {listing(o['correct_published_now_held'])}"
        f" = {fmt(pct)}% of the base's {len(o['base_correct_published'])} correct published |",
        f"| Previously correct and published, now unanswerable | "
        f"{listing(o['correct_published_now_unanswerable'])} |",
        f"| Previously correct, now rejected | {listing(o['correct_now_rejected'])} |",
        "",
        "Per group:",
        "",
        "| group | n | wrong pub base | wrong pub cand | removed | added | correct+published base"
        " | now held | now rejected |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for g, s in result["groups"].items():
        lines.append(
            f"| {g} | {s['n']} | {len(s['base_published_wrong'])} | "
            f"{len(s['cand_published_wrong'])} | {listing(s['wrong_publications_removed'])} | "
            f"{listing(s['wrong_publications_added'])} | {len(s['base_correct_published'])} | "
            f"{listing(s['correct_published_now_held'])} | {listing(s['correct_now_rejected'])} |"
        )
    return "\n".join(lines)


# --- CLI ----------------------------------------------------------------------------------


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("runs", nargs="*", help="evalproof run JSON files to score")
    which = ap.add_mutually_exclusive_group()
    which.add_argument("--cases", help="fresh mode (default): evals_fresh/cases.jsonl")
    which.add_argument("--golden", help="golden mode: evals/golden.jsonl; correct = outcome scorer")
    ap.add_argument("--apply-r1", action="store_true", help="offline arm B (see module docstring)")
    ap.add_argument(
        "--apply-r1-base", action="store_true", help="with --compare: base is arm B too"
    )
    ap.add_argument(
        "--revert-r1",
        action="store_true",
        help="offline arm A of an R1-live run (base, in --compare)",
    )
    ap.add_argument(
        "--revert-r1-cand", action="store_true", help="with --compare: candidate is arm A too"
    )
    ap.add_argument("--catalog", default=str(DEFAULT_CATALOG), help="metrics catalog YAML for R1")
    ap.add_argument("--compare", nargs=2, metavar=("BASE", "CAND"), help="paired comparison")
    ap.add_argument("--r1-matches", action="store_true", help="list which questions R1 would hold")
    ap.add_argument("--out-dir", help="write JSON here instead of next to each run")
    args = ap.parse_args()
    if not (args.runs or args.compare or args.r1_matches):
        ap.error("give at least one RUN, --compare BASE CAND, or --r1-matches")
    for clash, one, other in (
        (args.revert_r1 and args.apply_r1, "--revert-r1", "--apply-r1"),
        (args.revert_r1 and args.apply_r1_base, "--revert-r1", "--apply-r1-base"),
        (args.revert_r1_cand and args.apply_r1, "--revert-r1-cand", "--apply-r1"),
    ):
        if clash:
            ap.error(f"{one} and {other} are mutually exclusive: one run cannot be both arms")
    if args.revert_r1_cand and not args.compare:
        ap.error("--revert-r1-cand needs --compare")

    golden = args.golden is not None
    cases = load_cases(resolve(args.golden or args.cases or DEFAULT_CASES))
    catalog = resolve(args.catalog)
    entries = load_r1(catalog) if (args.apply_r1 or args.apply_r1_base or args.r1_matches) else None
    out_dir = Path(args.out_dir) if args.out_dir else None
    if out_dir:
        out_dir.mkdir(parents=True, exist_ok=True)

    def target(path: Path, name: str) -> Path:
        return (out_dir or path.parent) / name

    def load(path_str: str, arm_b: bool, revert: bool) -> tuple[Path, list[dict[str, Any]]]:
        path = resolve(path_str)
        run = json.loads(path.read_text())
        rows = score_run(run, cases, golden=golden, r1=entries if arm_b else None, revert_r1=revert)
        return path, rows

    if args.r1_matches:
        print("### R1 (not_held) matches over the cases file\n")
        print("| id | group | kind | matched not_held entry | question |\n|---|---|---|---|---|")
        for case in cases.values():
            hit = r1_match(case["input"], entries or [])
            group = (case.get("tags") or ["-"])[0] if golden else case["group"]
            kind = case.get("kind", "-")
            print(f"| {case['id']} | {group} | {kind} | {hit or '-'} | {case['input']} |")
        print()

    for path_str in args.runs:
        path, rows = load(path_str, args.apply_r1, args.revert_r1)
        arm = (
            "B (R1 applied offline)"
            if args.apply_r1
            else "A (R1 reverted offline)"
            if args.revert_r1
            else "A (as run)"
        )
        mode = "golden" if golden else "fresh"
        m = metrics(rows, revert_r1=args.revert_r1)
        print(run_markdown(f"{path.name}: arm {arm}, {mode} mode", rows, m))
        print()
        tag = "armB." if args.apply_r1 else "armA." if args.revert_r1 else ""
        name = f"{path.stem}.{tag}score.json"
        target(path, name).write_text(
            json.dumps(
                {
                    "run": str(path),
                    "arm": "B" if args.apply_r1 else "A",
                    "mode": mode,
                    **({"r1_reverted_offline": True} if args.revert_r1 else {}),
                    "metrics": m,
                    "rows": rows,
                },
                indent=2,
            )
            + "\n"
        )

    if args.compare:
        base_path, base = load(args.compare[0], args.apply_r1_base, args.revert_r1)
        cand_path, cand = load(args.compare[1], args.apply_r1, args.revert_r1_cand)

        def side(applied: bool, reverted: bool) -> tuple[str, str]:
            """(label, file-name tag) of one side of the comparison."""
            if applied:
                return "arm B", ".armB"
            return ("arm A, R1 reverted", ".armA") if reverted else ("arm A", "")

        (base_label, base_tag) = side(args.apply_r1_base, args.revert_r1)
        (cand_label, cand_tag) = side(args.apply_r1, args.revert_r1_cand)
        arms = f"{base_path.name} ({base_label}) -> {cand_path.name} ({cand_label})"
        result = compare_runs(base, cand)
        print(compare_markdown(f"Paired comparison: {arms}", result))
        name = f"{cand_path.stem}{cand_tag}.vs-{base_path.stem}{base_tag}.compare.json"
        target(cand_path, name).write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    main()
