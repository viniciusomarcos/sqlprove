from __future__ import annotations

import importlib
from pathlib import Path

import pytest
import yaml

from sqlprove.candidates.base import CandidateProviderError
from sqlprove.catalog import CATEGORIES, CatalogError, load_catalog
from sqlprove.datasets import (
    EVENTS_COLUMNS,
    TABLES,
    ColumnInfo,
    PartitionDerivation,
    TableSchema,
    describe_schema,
)
from sqlprove.equivalence import EquivalenceResult
from sqlprove.metrics import PlanStats, RunResult, classify_improvement

MODULES = [
    "sqlprove",
    "sqlprove.cli",
    "sqlprove.metrics",
    "sqlprove.equivalence",
    "sqlprove.benchmark",
    "sqlprove.report",
    "sqlprove.catalog",
    "sqlprove.datasets",
    "sqlprove.datagen",
    "sqlprove.backends",
    "sqlprove.backends.base",
    "sqlprove.backends.duckdb_backend",
    "sqlprove.candidates",
    "sqlprove.candidates.base",
    "sqlprove.candidates.rules",
    "sqlprove.candidates.llm",
    "sqlprove.github",
]


@pytest.mark.parametrize("name", MODULES)
def test_imports(name: str) -> None:
    importlib.import_module(name)


def _r(times=None, bytes_=None, files=None) -> RunResult:
    times = times or []
    med = sorted(times)[len(times) // 2] if times else None
    plan = PlanStats(bytes_estimated=bytes_, files_scanned=files)
    return RunResult(sql="x", ok=True, wall_time_s=med, wall_times_s=times, plan=plan)


def test_io_improvement() -> None:
    imp = classify_improvement(_r(bytes_=1000, files=10), _r(bytes_=900, files=5))
    assert imp.io_improved and imp.improved and not imp.time_improved
    assert imp.bytes_reduction_pct == pytest.approx(10.0)


def test_io_below_threshold_or_more_files() -> None:
    assert not classify_improvement(_r(bytes_=1000, files=10), _r(bytes_=960, files=5)).improved
    assert not classify_improvement(_r(bytes_=1000, files=10), _r(bytes_=500, files=11)).io_improved


def test_time_improvement() -> None:
    imp = classify_improvement(_r([0.20, 0.21, 0.22]), _r([0.10, 0.11, 0.12]))
    assert imp.time_improved and imp.improved and not imp.io_improved
    assert imp.time_reduction_pct == pytest.approx(47.62, abs=0.01)


def test_time_original_too_fast() -> None:
    assert not classify_improvement(_r([0.04, 0.04, 0.04]), _r([0.01, 0.01, 0.01])).time_improved


def test_time_overlapping_ranges() -> None:
    imp = classify_improvement(_r([0.10, 0.20, 0.30]), _r([0.05, 0.15, 0.17]))
    assert not imp.time_improved  # median ratio ok (0.15/0.20) but ranges overlap


def test_none_never_improves() -> None:
    imp = classify_improvement(_r(), _r())
    assert not imp.improved
    assert imp.bytes_reduction_pct is None and imp.time_reduction_pct is None
    assert not classify_improvement(_r(bytes_=1000, files=None), _r(bytes_=1, files=1)).improved


def _manifest(tmp: Path, entries: list[dict], sql_ids: list[str]) -> Path:
    (tmp / "manifest.yaml").write_text(yaml.safe_dump({"queries": entries}), encoding="utf-8")
    for i in sql_ids:
        (tmp / f"{i}.sql").write_text("SELECT 1", encoding="utf-8")
    return tmp


def _entry(qid: str, **kw) -> dict:
    base = {
        "id": qid,
        "category": "select_star",
        "problem": "p",
        "tables": ["events"],
        "expected": "explicit_projection: fewer bytes",
    }
    return base | kw


def test_load_catalog_ok(tmp_path: Path) -> None:
    _manifest(tmp_path, [_entry("a"), _entry("b", approximate=True, tolerance=0.02)], ["a", "b"])
    specs = load_catalog(tmp_path)
    assert [s.id for s in specs] == ["a", "b"]
    assert specs[0].sql == "SELECT 1" and specs[0].expected_gain is True
    assert len(CATEGORIES) == 11


def test_load_catalog_missing_sql(tmp_path: Path) -> None:
    _manifest(tmp_path, [_entry("a")], [])
    with pytest.raises(CatalogError, match="not found"):
        load_catalog(tmp_path)


def test_load_catalog_duplicate_id(tmp_path: Path) -> None:
    _manifest(tmp_path, [_entry("a"), _entry("a")], ["a"])
    with pytest.raises(CatalogError, match="duplicate"):
        load_catalog(tmp_path)


def test_load_catalog_invalid_category(tmp_path: Path) -> None:
    _manifest(tmp_path, [_entry("a", category="nope")], ["a"])
    with pytest.raises(CatalogError, match="invalid category"):
        load_catalog(tmp_path)


def test_approximate_requires_tolerance(tmp_path: Path) -> None:
    _manifest(tmp_path, [_entry("a", approximate=True)], ["a"])
    with pytest.raises(CatalogError, match="tolerance"):
        load_catalog(tmp_path)


def test_create_views_counts(duck_con) -> None:
    expected = {
        "lineitem": 6000,
        "orders": 1500,
        "events": 60 * 150,
        "events_compact": 60 * 150,
        "region": 5,
        "nation": 25,
        "customer": 150,
    }
    for table, n in expected.items():
        assert duck_con.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == n, table


def test_events_many_small_files(mini_data: Path) -> None:
    small = list((mini_data / "events").rglob("*.parquet"))
    compact = list((mini_data / "events_compact").rglob("*.parquet"))
    assert len(small) == 180 and len(compact) <= 60
    assert sum(p.stat().st_size for p in mini_data.rglob("*.parquet")) < 10_000_000


def test_partition_filter_query(duck_con) -> None:
    n = duck_con.execute("SELECT count(*) FROM events WHERE dt = DATE '2024-01-05'").fetchone()[0]
    assert n == 150
    n = duck_con.execute(
        "SELECT count(*) FROM lineitem WHERE l_ship_year = 1995 AND l_ship_month = 3"
    ).fetchone()[0]
    assert (
        n
        == duck_con.execute(
            "SELECT count(*) FROM lineitem WHERE l_shipdate >= DATE '1995-03-01' "
            "AND l_shipdate < DATE '1995-04-01'"
        ).fetchone()[0]
        > 0
    )


def test_load_catalog_empty_expected_prefix(tmp_path: Path) -> None:
    _manifest(tmp_path, [_entry("a", expected=": nothing")], ["a"])
    with pytest.raises(CatalogError, match="strategy"):
        load_catalog(tmp_path)


def test_load_catalog_unknown_table(tmp_path: Path) -> None:
    _manifest(tmp_path, [_entry("a", tables=["events", "nope"])], ["a"])
    with pytest.raises(CatalogError, match="unknown tables"):
        load_catalog(tmp_path)


def test_describe_schema(duck_con) -> None:
    schema = describe_schema(duck_con)
    assert set(schema) == set(TABLES)
    li = schema["lineitem"]
    assert isinstance(li, TableSchema)
    cols = {c.name: c.type for c in li.columns}
    assert {"l_shipdate", "l_ship_year", "l_ship_month"} <= set(cols)
    assert cols["l_ship_year"] == "INTEGER"
    assert li.partition_columns == ["l_ship_year", "l_ship_month"]
    assert li.partition_derivations["l_ship_month"] == PartitionDerivation(
        source_column="l_shipdate", transform="month"
    )
    assert schema["orders"].partition_derivations["o_order_year"].source_column == "o_orderdate"
    ev = schema["events"]
    assert ev.compacted_variant == "events_compact"
    assert ev.partition_derivations["dt"] == PartitionDerivation(
        source_column="event_ts", transform="date"
    )
    ev_cols = {c.name: c.type for c in ev.columns}
    assert set(EVENTS_COLUMNS) | {"dt"} == set(ev_cols)
    assert ev_cols["dt"] == "DATE" and ev_cols["event_ts"].startswith("TIMESTAMP")
    assert schema["nation"].partition_columns == []
    assert ColumnInfo(name="a", type="INTEGER").type == "INTEGER"


def test_events_event_ts_matches_dt(duck_con) -> None:
    for table in ("events", "events_compact"):
        bad = duck_con.execute(
            f"SELECT count(*) FROM {table} WHERE CAST(event_ts AS DATE) <> dt OR event_ts IS NULL"
        ).fetchone()[0]
        assert bad == 0, table
        n = duck_con.execute(
            f"SELECT count(*) FROM {table} "
            "WHERE event_ts >= TIMESTAMP '2024-01-05 00:00:00' "
            "AND event_ts < TIMESTAMP '2024-01-06 00:00:00'"
        ).fetchone()[0]
        assert n == 150, table


def test_equivalence_result_kind() -> None:
    r = EquivalenceResult(equivalent=False, kind="unverifiable", reason="ordem não verificável")
    assert r.kind == "unverifiable" and not r.equivalent
    with pytest.raises(ValueError):
        EquivalenceResult(equivalent=False, kind="other")


def test_candidate_provider_error() -> None:
    assert issubclass(CandidateProviderError, Exception)
