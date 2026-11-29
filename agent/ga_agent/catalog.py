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


class CatalogError(ValueError):
    """The catalog file is malformed.

    Raised when the catalog is loaded, never swallowed: a catalog that does not parse must
    stop the agent from starting, not quietly switch the relevance rules off (or, with an
    empty signal list, make them fire on every question).
    """


def _signal_pattern(signals: list[str]) -> re.Pattern[str]:
    return re.compile(r"\b(?:" + "|".join(signals) + r")\b", re.IGNORECASE)


def _mapping(kind: str, index: int, entry: Any) -> dict[str, Any]:
    if not isinstance(entry, dict):
        raise CatalogError(f"{kind}[{index}] must be a mapping, got {type(entry).__name__}")
    return entry


def _entry_id(kind: str, index: int, entry: dict[str, Any], seen: set[str]) -> str:
    entry_id = entry.get("id")
    if not isinstance(entry_id, str) or not entry_id.strip():
        raise CatalogError(f"{kind}[{index}] needs a non-empty string id")
    if entry_id in seen:
        raise CatalogError(f"{kind} id {entry_id!r} appears more than once")
    seen.add(entry_id)
    return entry_id


def _text(label: str, entry: dict[str, Any], key: str) -> str:
    value = entry.get(key)
    if not isinstance(value, str) or not value.strip():
        raise CatalogError(f"{label}: {key!r} must be a non-empty string")
    return value


def _strings(label: str, entry: dict[str, Any], key: str, *, required: bool) -> list[str]:
    if key not in entry and not required:
        return []
    value = entry.get(key)
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise CatalogError(f"{label}: {key!r} must be a list of strings")
    return value


def _signals(label: str, entry: dict[str, Any]) -> list[str]:
    signals = _strings(label, entry, "signals", required=True)
    if not signals:
        raise CatalogError(f"{label}: 'signals' must not be empty (it would match every question)")
    for signal in signals:
        if not signal.strip():
            raise CatalogError(f"{label}: 'signals' holds an empty signal")
        try:
            compiled = re.compile(signal, re.IGNORECASE)
        except re.error as err:
            raise CatalogError(f"{label}: signal {signal!r} is not a valid regex: {err}") from err
        if compiled.match(""):
            raise CatalogError(f"{label}: signal {signal!r} matches the empty string")
    try:
        _signal_pattern(signals)
    except re.error as err:
        raise CatalogError(f"{label}: the signals do not compile together: {err}") from err
    return signals


def parse_catalog(raw: object) -> Catalog:
    if not isinstance(raw, dict):
        raise CatalogError(f"the catalog must be a mapping, got {type(raw).__name__}")
    version = raw.get("version")
    if not isinstance(version, int) or isinstance(version, bool):
        raise CatalogError(f"'version' must be an integer, got {version!r}")

    metrics_raw = raw.get("metrics", [])
    if not isinstance(metrics_raw, list):
        raise CatalogError("'metrics' must be a list")
    metrics: list[Metric] = []
    seen_metrics: set[str] = set()
    for i, m in enumerate(metrics_raw):
        m = _mapping("metrics", i, m)
        metric_id = _entry_id("metrics", i, m, seen_metrics)
        label = f"metrics[{metric_id}]"
        metrics.append(
            Metric(
                id=metric_id,
                meaning=_text(label, m, "meaning").strip(),
                sql=_text(label, m, "sql").strip(),
                requires=tuple(_strings(label, m, "requires", required=True)),
                synonyms=tuple(_strings(label, m, "synonyms", required=False)),
            )
        )

    not_held_raw = raw.get("not_held")
    if not isinstance(not_held_raw, list):
        raise CatalogError("'not_held' must be a list")
    not_held: list[NotHeld] = []
    seen_not_held: set[str] = set()
    for i, n in enumerate(not_held_raw):
        n = _mapping("not_held", i, n)
        not_held_id = _entry_id("not_held", i, n, seen_not_held)
        label = f"not_held[{not_held_id}]"
        signals = _signals(label, n)
        not_held.append(
            NotHeld(
                id=not_held_id,
                missing=_text(label, n, "missing").strip(),
                signals=tuple(signals),
                proxies=tuple(_strings(label, n, "proxies", required=False)),
                pattern=_signal_pattern(signals),
            )
        )

    coverage_raw = raw.get("coverage") or {}
    if not isinstance(coverage_raw, dict):
        raise CatalogError("'coverage' must be a mapping")
    for column, span in coverage_raw.items():
        if not (
            isinstance(span, list) and len(span) == 2 and all(isinstance(d, date) for d in span)
        ):
            raise CatalogError(f"coverage[{column}] must be a [first, last] pair of dates")
    coverage = {str(k): (v[0], v[1]) for k, v in coverage_raw.items()}
    return Catalog(
        version=version,
        metrics=tuple(metrics),
        not_held=tuple(not_held),
        coverage=coverage,
    )


def load_catalog_text(text: str, resource: str = CATALOG_RESOURCE) -> Catalog:
    """Parse catalog YAML; every failure is a CatalogError that names the resource.

    The version in the file name (`metrics.v1.yaml`) must equal the `version` field, so the
    two cannot disagree. Freezing a version's content is the sha256 in the design doc's job.
    """
    try:
        catalog = parse_catalog(yaml.safe_load(text))
        named = re.search(r"\.v(\d+)\.ya?ml$", resource)
        if named is None:
            raise CatalogError("the file name does not carry a version (expected name.vN.yaml)")
        if int(named.group(1)) != catalog.version:
            raise CatalogError(
                f"the file name says version {int(named.group(1))} but 'version' is "
                f"{catalog.version}"
            )
    except (yaml.YAMLError, CatalogError) as err:
        raise CatalogError(f"{resource}: {err}") from err
    return catalog


def load_catalog() -> Catalog:
    text = files("ga_agent").joinpath(CATALOG_RESOURCE).read_text(encoding="utf-8")
    return load_catalog_text(text, CATALOG_RESOURCE)


CATALOG = load_catalog()
version = CATALOG.version


def not_held_matches(question: str, catalog: Catalog | None = None) -> list[NotHeld]:
    """The not-held measures whose signal phrases appear in the question."""
    catalog = catalog or CATALOG
    return [n for n in catalog.not_held if n.pattern.search(question)]
