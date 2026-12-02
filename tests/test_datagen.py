"""datagen: layout, partition types, events files, determinism and _meta.json."""

from __future__ import annotations

import json
from pathlib import Path

import duckdb
import pytest

from sqlprove.datagen import generate
from sqlprove.datagen.core import EVENT_DAYS, FILES_PER_DAY
from sqlprove.datasets import EVENTS_COLUMNS, TABLES, create_views

SCALE = 0.001  # smallest useful scale: ~10k events, TPC-H sf 0.001


@pytest.fixture(scope="session")
def gen_data(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("gen_data")
    generate(SCALE, out, seed=42)
    return out


def _con(data: Path) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.execute("SET memory_limit='512MB'; SET threads=2")
    create_views(con, data)
    return con


def _files(data: Path, table: str) -> list[Path]:
    return sorted((data / table).rglob("*.parquet"))


def test_every_table_has_files(gen_data: Path) -> None:
    for name in TABLES:
        assert _files(gen_data, name), name


def test_partition_directories(gen_data: Path) -> None:
    li = {p.parent.relative_to(gen_data / "lineitem").parts for p in _files(gen_data, "lineitem")}
    assert all(
        len(parts) == 2
        and parts[0].startswith("l_ship_year=")
        and parts[1].startswith("l_ship_month=")
        for parts in li
    )
    od = {p.parent.name for p in _files(gen_data, "orders")}
    assert all(d.startswith("o_order_year=") for d in od)
    for t in ("events", "events_compact"):
        dirs = {p.parent.name for p in _files(gen_data, t)}
        assert len(dirs) == EVENT_DAYS and all(d.startswith("dt=") for d in dirs)


def test_partition_types_and_columns_only_in_path(gen_data: Path) -> None:
    con = _con(gen_data)
    types = {
        "lineitem": {"l_ship_year": "INTEGER", "l_ship_month": "INTEGER"},
        "orders": {"o_order_year": "INTEGER"},
        "events": {"dt": "DATE"},
        "events_compact": {"dt": "DATE"},
    }
    for table, cols in types.items():
        described = {r[0]: r[1] for r in con.execute(f"DESCRIBE {table}").fetchall()}
        for col, typ in cols.items():
            assert described[col] == typ
        # partition columns are not stored inside the Parquet files
        raw = con.execute(
            f"SELECT name FROM parquet_schema('{_files(gen_data, table)[0].as_posix()}')"
        ).fetchall()
        assert not set(cols) & {r[0] for r in raw}
    con.close()


def test_events_columns_and_dt(gen_data: Path) -> None:
    con = _con(gen_data)
    for table in ("events", "events_compact"):
        cols = {r[0]: r[1] for r in con.execute(f"DESCRIBE {table}").fetchall()}
        assert {k: cols[k] for k in EVENTS_COLUMNS} == EVENTS_COLUMNS
        bad = con.execute(f"SELECT count(*) FROM {table} WHERE dt <> CAST(event_ts AS DATE)")
        assert bad.fetchone()[0] == 0
    con.close()


def test_events_file_counts(gen_data: Path) -> None:
    assert len(_files(gen_data, "events")) == EVENT_DAYS * FILES_PER_DAY >= 1000
    compact = _files(gen_data, "events_compact")
    assert len(compact) == EVENT_DAYS
    assert len({p.parent for p in compact}) == EVENT_DAYS  # one file per dt


def test_events_and_compact_have_same_rows(gen_data: Path) -> None:
    con = _con(gen_data)
    n = con.execute("SELECT count(*) FROM events").fetchone()[0]
    assert n >= 5000
    diff = con.execute(
        "SELECT count(*) FROM ((SELECT * FROM events EXCEPT SELECT * FROM events_compact) "
        "UNION ALL (SELECT * FROM events_compact EXCEPT SELECT * FROM events))"
    ).fetchone()[0]
    assert diff == 0
    con.close()


def test_meta_json(gen_data: Path) -> None:
    meta = json.loads((gen_data / "_meta.json").read_text(encoding="utf-8"))
    assert meta["scale"] == SCALE
    assert meta["seed"] == 42
    assert meta["duckdb_version"] == duckdb.__version__


def _fingerprint(data: Path) -> dict[str, tuple]:
    con = _con(data)
    out = {}
    for table, expr in {
        "events": "hash(event_id, user_id, event_type, amount, event_ts, dt)",
        "lineitem": "hash(l_orderkey, l_linenumber, l_extendedprice, l_shipdate)",
        "orders": "hash(o_orderkey, o_totalprice, o_orderdate)",
    }.items():
        out[table] = con.execute(f"SELECT count(*), sum(({expr})::HUGEINT) FROM {table}").fetchone()
    con.close()
    return out


def test_deterministic_same_seed_and_different_seed(gen_data: Path, tmp_path: Path) -> None:
    second = tmp_path / "second"
    generate(SCALE, second, seed=42)
    assert _fingerprint(second) == _fingerprint(gen_data)
    third = tmp_path / "third"
    generate(SCALE, third, seed=7)
    assert _fingerprint(third)["events"] != _fingerprint(gen_data)["events"]
