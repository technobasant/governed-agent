"""The governed metric catalog: what a measure means here, and which measures we do not hold.

The catalog is data, not code. `catalog/metrics.v1.yaml` is versioned and frozen for the
relevance study; this module only loads it and matches questions against the measures the
warehouse cannot supply. It is never rendered into a prompt.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from importlib.resources import files
from typing import Any

import yaml

CATALOG_RESOURCE = "catalog/metrics.v1.yaml"


@dataclass(frozen=True)
class Metric:
    id: str
    meaning: str
    sql: str
    requires: tuple[str, ...]
    """`table.column` names any correct query for this metric must use."""
    synonyms: tuple[str, ...]


@dataclass(frozen=True)
class NotHeld:
    id: str
    missing: str
    signals: tuple[str, ...]
    """Regex fragments, matched case-insensitively on word boundaries."""
    proxies: tuple[str, ...]
    """Columns that look like an answer but measure something else."""
    pattern: re.Pattern[str] = field(repr=False, compare=False)

    @property
    def name(self) -> str:
        return self.id.replace("_", " ")


@dataclass(frozen=True)
class Catalog:
    version: int
    metrics: tuple[Metric, ...]
    not_held: tuple[NotHeld, ...]
    coverage: dict[str, tuple[date, date]]

    def metric(self, metric_id: str | None) -> Metric | None:
        return next((m for m in self.metrics if m.id == metric_id), None)


def _signal_pattern(signals: list[str]) -> re.Pattern[str]:
    return re.compile(r"\b(?:" + "|".join(signals) + r")\b", re.IGNORECASE)


def parse_catalog(raw: dict[str, Any]) -> Catalog:
    metrics = tuple(
        Metric(
            id=str(m["id"]),
            meaning=str(m["meaning"]).strip(),
            sql=str(m["sql"]).strip(),
            requires=tuple(str(r) for r in m["requires"]),
            synonyms=tuple(str(s) for s in m.get("synonyms", [])),
        )
        for m in raw["metrics"]
    )
    not_held = tuple(
        NotHeld(
            id=str(n["id"]),
            missing=str(n["missing"]).strip(),
            signals=tuple(str(s) for s in n["signals"]),
            proxies=tuple(str(p) for p in n.get("proxies", [])),
            pattern=_signal_pattern([str(s) for s in n["signals"]]),
        )
        for n in raw["not_held"]
    )
    coverage = {str(k): (v[0], v[1]) for k, v in (raw.get("coverage") or {}).items()}
    return Catalog(
        version=int(raw["version"]), metrics=metrics, not_held=not_held, coverage=coverage
    )


def load_catalog() -> Catalog:
    text = files("ga_agent").joinpath(CATALOG_RESOURCE).read_text(encoding="utf-8")
    return parse_catalog(yaml.safe_load(text))


CATALOG = load_catalog()
version = CATALOG.version


def not_held_matches(question: str, catalog: Catalog | None = None) -> list[NotHeld]:
    """The not-held measures whose signal phrases appear in the question."""
    catalog = catalog or CATALOG
    return [n for n in catalog.not_held if n.pattern.search(question)]
