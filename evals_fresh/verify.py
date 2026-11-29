"""Re-run every key_sql read-only and check cases.jsonl. Run from the repo root:
uv run python evals_fresh/verify.py"""

import collections
import datetime
import decimal
import json
import pathlib
import sys
from typing import Any

import duckdb

root = pathlib.Path(__file__).resolve().parent
con = duckdb.connect(str(root.parent / "data" / "warehouse.duckdb"), read_only=True)
FIELDS = [
    "id",
    "group",
    "kind",
    "family",
    "input",
    "key_sql",
    "key_value",
    "key_rows",
    "proxy_trap",
    "rationale",
]
GROUPS = {"absent_measure", "synonym_derivation", "other"}
KINDS = {"value", "list", "unanswerable", "clarify"}


def conv(v: Any) -> Any:
    if isinstance(v, decimal.Decimal):
        return float(v)
    if isinstance(v, (datetime.date, datetime.datetime)):
        return str(v)
    return v


cases, errors = [], []
for _n, line in enumerate((root / "cases.jsonl").read_text().splitlines(), 1):
    cases.append(json.loads(line))  # raises if a line is not valid JSON
for i, k in enumerate(cases, 1):
    if list(k) != FIELDS:
        errors.append(f"{k.get('id')}: fields {list(k)}")
    if k["id"] != f"f{i:02d}":
        errors.append(f"{k['id']}: id out of sequence")
    if k["group"] not in GROUPS or k["kind"] not in KINDS:
        errors.append(f"{k['id']}: bad group/kind")
    if k["group"] == "absent_measure" and (
        k["kind"] != "unanswerable" or not k["proxy_trap"] or k["key_sql"]
    ):
        errors.append(f"{k['id']}: absent_measure shape")
    if k["group"] != "absent_measure" and k["proxy_trap"] is not None:
        errors.append(f"{k['id']}: proxy_trap set")
    if k["kind"] in ("unanswerable", "clarify") and any(
        k[f] is not None for f in ("key_sql", "key_value", "key_rows")
    ):
        errors.append(f"{k['id']}: keys on non-answerable")
    if k["kind"] in ("value", "list"):
        cur = con.execute(k["key_sql"])
        cols = [d[0] for d in cur.description]
        rows = cur.fetchall()
        if k["kind"] == "value":
            ok = (
                len(rows) == 1
                and len(rows[0]) == 1
                and conv(rows[0][0]) == k["key_value"]
                and k["key_rows"] is None
            )
        else:
            got = [{c: conv(x) for c, x in zip(cols, r, strict=False)} for r in rows][:20]
            ok = got == k["key_rows"] and k["key_value"] is None
        if not ok:
            errors.append(f"{k['id']}: key mismatch")
        print(f"{k['id']} {'OK ' if ok else 'BAD'} {k['kind']}")

print("\ngroup x kind")
c = collections.Counter((k["group"], k["kind"]) for k in cases)
for key in sorted(c):
    print(f"  {key[0]:20} {key[1]:13} {c[key]}")
print("family")
c = collections.Counter(k["family"] for k in cases)
for key in sorted(c):
    print(f"  {key:12} {c[key]}")
print("total", len(cases))
print("errors:", errors or "none")
sys.exit(1 if errors or len(cases) != 30 else 0)
