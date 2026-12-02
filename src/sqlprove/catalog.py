"""Query catalog: queries/manifest.yaml plus one .sql file per id.

Shared contract. FROZEN after the F1b contract fix: phase 2 workers must not edit this file.
A change goes through the conductor.
"""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, model_validator

from sqlprove.candidates.base import STRATEGIES
from sqlprove.datasets import TABLES

CATEGORIES: tuple[str, ...] = (
    "select_star",
    "no_partition_filter",
    "function_on_partition_col",
    "late_filter",
    "join_order",
    "redundant_distinct",
    "correlated_subquery",
    "repeated_scan",
    "small_files",
    "cast_in_predicate",
    "count_distinct_heavy",
)


class CatalogError(ValueError):
    pass


class QuerySpec(BaseModel):
    id: str
    category: str
    problem: str
    tables: list[str]
    # Expected strategy (one of STRATEGIES) and the effect, e.g. "partition_range: fewer files".
    expected: str
    # False when DuckDB already solves it alone (no gain is expected).
    expected_gain: bool = True
    approximate: bool = False
    tolerance: float | None = None
    sql: str = ""  # filled by load_catalog from <id>.sql

    @model_validator(mode="after")
    def _check(self) -> QuerySpec:
        if self.approximate and self.tolerance is None:
            raise ValueError(f"{self.id}: tolerance is required when approximate is true")
        unknown = [t for t in self.tables if t not in TABLES]
        if unknown:
            raise ValueError(f"{self.id}: unknown tables {unknown}; valid: {sorted(TABLES)}")
        words = self.expected.split(":", 1)[0].split()
        strategy = words[0] if words else ""
        if strategy not in STRATEGIES:
            raise ValueError(f"{self.id}: expected must start with a strategy from STRATEGIES")
        return self


def load_catalog(path: Path) -> list[QuerySpec]:
    """Load `path`/manifest.yaml and each `<id>.sql`.

    Raises CatalogError for a missing file, a duplicate id, an invalid category, an invalid
    `expected` (empty or not starting with a strategy) or a table not in TABLES.
    """
    path = Path(path)
    manifest = path / "manifest.yaml"
    if not manifest.is_file():
        raise CatalogError(f"manifest not found: {manifest}")
    raw = yaml.safe_load(manifest.read_text(encoding="utf-8")) or []
    entries = raw.get("queries", []) if isinstance(raw, dict) else raw
    specs: list[QuerySpec] = []
    seen: set[str] = set()
    for entry in entries:
        qid = entry.get("id")
        if qid in seen:
            raise CatalogError(f"duplicate query id: {qid}")
        seen.add(qid)
        if entry.get("category") not in CATEGORIES:
            raise CatalogError(f"{qid}: invalid category {entry.get('category')!r}")
        sql_file = path / f"{qid}.sql"
        if not sql_file.is_file():
            raise CatalogError(f"{qid}: SQL file not found: {sql_file}")
        try:
            spec = QuerySpec(**entry, sql=sql_file.read_text(encoding="utf-8"))
        except ValueError as exc:
            raise CatalogError(str(exc)) from exc
        specs.append(spec)
    return specs
