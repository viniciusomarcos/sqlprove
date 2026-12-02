"""DuckDBBackend: safety, timeout, result_hash and plan measurement (mini dataset)."""

from __future__ import annotations

import statistics
from pathlib import Path

import duckdb
import pyarrow as pa
import pytest

from sqlprove import metrics
from sqlprove.backends import DuckDBBackend
from sqlprove.backends.results import result_hash
from sqlprove.datasets import TABLES

FILES_PER_DAY = 3
DAY = "2024-01-05"


@pytest.fixture(scope="module")
def backend(mini_data: Path):
    with DuckDBBackend(mini_data, memory_limit="512MB", threads=2, repeat=3, warmup=1) as b:
        yield b


def _files(root: Path, table: str, dt: str | None = None) -> list[Path]:
    base = root / table / (f"dt={dt}" if dt else "")
    return sorted(base.rglob("*.parquet"))


def _size(files: list[Path]) -> int:
    return sum(f.stat().st_size for f in files)


# ---- security ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO events VALUES (1, 1, 'a', 1.0, TIMESTAMP '2024-01-01 00:00:00')",
        "CREATE TABLE t AS SELECT 1",
        "DROP VIEW events",
        "UPDATE nation SET n_name = 'x'",
        "DELETE FROM nation",
        "COPY (SELECT 1) TO 'out.csv'",
        "ATTACH 'x.db' AS x",
        "INSTALL httpfs",
        "LOAD httpfs",
        "SET threads = 1",
        "PRAGMA enable_profiling",
        "CALL enable_logging('FileSystem')",
        "SELECT 1; SELECT 2",
        "SELECT 1; DROP VIEW events",
        "EXPLAIN SELECT 1",
        "DESCRIBE events",
        "",
    ],
)
def test_rejects_non_select(backend: DuckDBBackend, sql: str) -> None:
    r = backend.run(sql, timeout_s=5)
    assert not r.ok
    assert r.error and r.error.startswith("rejeitado:")
    assert r.wall_times_s == []


def test_accepts_select_forms(backend: DuckDBBackend) -> None:
    for sql in [
        "SELECT 1;",
        "WITH x AS (SELECT 1 AS a) SELECT * FROM x",
        "SELECT 1 UNION SELECT 2",
        "SELECT 1 INTERSECT SELECT 1",
        "SELECT 1 EXCEPT SELECT 2",
        "(SELECT 1)",
    ]:
        r = backend.run(sql, timeout_s=5)
        assert r.ok, (sql, r.error)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM duckdb_logs",
        "SELECT * FROM duckdb_logs()",
        "SELECT * FROM truncate_duckdb_logs()",
        "SELECT * FROM events WHERE EXISTS (SELECT 1 FROM duckdb_settings())",
        "SELECT enable_logging()",
        "SELECT disable_logging()",
    ],
)
def test_rejects_log_and_config_functions(backend: DuckDBBackend, sql: str) -> None:
    r = backend.run(sql, timeout_s=5)
    assert not r.ok
    assert r.error and r.error.startswith("rejeitado:")


def test_explain_analyze_rejects_non_select(backend: DuckDBBackend) -> None:
    with pytest.raises(ValueError, match="rejeitado"):
        backend.explain_analyze("DROP VIEW events")


def test_read_outside_data_dir_fails(backend: DuckDBBackend, tmp_path: Path) -> None:
    outside = tmp_path / "secret.csv"
    outside.write_text("a\n1\n")
    r = backend.run(f"SELECT * FROM read_csv('{outside.as_posix()}')", timeout_s=5)
    assert not r.ok and not r.error.startswith("rejeitado")
    r = backend.run(f"SELECT * FROM read_parquet('{outside.as_posix()}')", timeout_s=5)
    assert not r.ok
    assert backend.run("SELECT count(*) FROM nation", timeout_s=5).ok


def test_configuration_is_locked(backend: DuckDBBackend) -> None:
    with pytest.raises(duckdb.Error):
        backend.con.execute("SET enable_external_access=true")
    with pytest.raises(duckdb.Error):
        backend.con.execute("SET allowed_directories=['/']")


# ---- timeout ----------------------------------------------------------------------------
def test_timeout_then_connection_still_works(mini_data: Path) -> None:
    with DuckDBBackend(mini_data, memory_limit="512MB", threads=2, repeat=2, warmup=1) as b:
        sql = "SELECT count(*) FROM range(100000) a(x), range(100000) b(y) WHERE (x + y) % 7 = 3"
        r = b.run(sql, timeout_s=1)
        assert r.timed_out and not r.ok
        assert "timeout" in (r.error or "")
        ok = b.run("SELECT count(*) AS n FROM events", timeout_s=10)
        assert ok.ok and ok.table.column(0)[0].as_py() == 60 * 150


# ---- run() ------------------------------------------------------------------------------
def test_run_measurements(mini_data: Path) -> None:
    with DuckDBBackend(mini_data, memory_limit="512MB", threads=2, repeat=3, warmup=2) as b:
        r = b.run("SELECT event_type, count(*) AS n FROM events GROUP BY 1", timeout_s=10)
    assert r.ok
    assert len(r.wall_times_s) == 3
    assert r.wall_time_s == statistics.median(r.wall_times_s)
    assert r.row_count == 4 and r.columns == ["event_type", "n"]
    assert len(r.dtypes) == 2
    assert r.result_hash and r.table is not None and r.plan is not None


def test_sql_error_is_a_result_not_an_exception(backend: DuckDBBackend) -> None:
    r = backend.run("SELECT no_such_column FROM events", timeout_s=5)
    assert not r.ok and not r.timed_out and "no_such_column" in r.error
    assert backend.run("SELECT 1", timeout_s=5).ok


def test_table_dropped_above_max_compare_rows(
    backend: DuckDBBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(metrics, "MAX_COMPARE_ROWS", 10)
    big = backend.run("SELECT * FROM events", timeout_s=10)
    small = backend.run("SELECT * FROM region", timeout_s=10)
    assert big.ok and big.table is None and big.result_hash
    assert big.row_count > 10
    assert small.table is not None and small.row_count == 5


def test_metadata_and_close(mini_data: Path) -> None:
    b = DuckDBBackend(mini_data, memory_limit="512MB", threads=2, repeat=2, warmup=0, timeout_s=7)
    assert b.version == duckdb.__version__
    assert b.params() == {
        "memory_limit": "512MB",
        "threads": 2,
        "repeat": 2,
        "warmup": 0,
        "timeout": 7,
    }
    schema = b.schema()
    assert set(schema) == set(TABLES)
    assert schema["events"].partition_columns == ["dt"]
    assert "dt" in [c.name for c in schema["events"].columns]
    b.close()
    b.close()


# ---- result_hash ------------------------------------------------------------------------
def _tbl(rows: list[tuple], names=("a", "b", "c")) -> pa.Table:
    cols = list(zip(*rows, strict=True))
    return pa.table(dict(zip(names, cols, strict=True)))


ROWS = [(1, "x", 0.3), (2, "y", 123456.789), (3, None, float("nan")), (4, "z", None)]


def test_hash_ignores_row_order_and_float_noise_and_names() -> None:
    base = result_hash(_tbl(ROWS))
    assert result_hash(_tbl(list(reversed(ROWS)))) == base
    noisy = [(1, "x", 0.1 + 0.2), (2, "y", 123456.789 * (1 + 1e-14)), *ROWS[2:]]
    assert result_hash(_tbl(noisy)) == base
    assert result_hash(_tbl(ROWS, names=("p", "q", "r"))) == base
    assert result_hash(_tbl([(0, "k", -0.0)])) == result_hash(_tbl([(0, "k", 0.0)]))


def test_hash_detects_changes() -> None:
    base = result_hash(_tbl(ROWS))
    changed = [ROWS[0], (2, "y", 123456.790), *ROWS[2:]]
    assert result_hash(_tbl(changed)) != base
    assert result_hash(_tbl([*ROWS, ROWS[0]])) != base
    assert result_hash(_tbl([*ROWS[:3], (4, "z", 0.0)])) != base
    assert result_hash(_tbl([(1, "ab", "c"), (2, "d", "e")])) != result_hash(
        _tbl([(1, "a", "bc"), (2, "d", "e")])
    )


def test_hash_canonical_types() -> None:
    import datetime as dt
    from decimal import Decimal

    t1 = pa.table(
        {
            "d": pa.array([Decimal("1.50"), Decimal("2.00")], pa.decimal128(10, 2)),
            "t": pa.array([dt.datetime(2024, 1, 1, 1, 2, 3)] * 2, pa.timestamp("us")),
            "l": pa.array([[1, 2], [3]], pa.list_(pa.int64())),
        }
    )
    t2 = pa.table(
        {
            "d": pa.array([Decimal("1.5"), Decimal("2")], pa.decimal128(12, 4)),
            "t": pa.array([dt.datetime(2024, 1, 1, 1, 2, 3)] * 2, pa.timestamp("ms")),
            "l": pa.array([[1, 2], [3]], pa.list_(pa.int64())),
        }
    )
    assert result_hash(t1) == result_hash(t2)
    t3 = t2.set_column(2, "l", pa.array([[1, 2], [4]], pa.list_(pa.int64())))
    assert result_hash(t3) != result_hash(t2)
    assert result_hash(pa.table({"a": pa.array([], pa.int64())})) == result_hash(
        pa.table({"z": pa.array([], pa.int64())})
    )


# ---- plan -------------------------------------------------------------------------------
def test_partition_filter_counts_exact_files_and_bytes(
    backend: DuckDBBackend, mini_data: Path
) -> None:
    files = _files(mini_data, "events", DAY)
    assert len(files) == FILES_PER_DAY
    sql = f"SELECT count(*) FROM events WHERE dt = DATE '{DAY}'"
    p = backend.explain_analyze(sql)
    assert p.files_scanned == 3
    assert p.files_total == len(_files(mini_data, "events")) == 180
    assert p.bytes_estimated == _size(files)
    assert p.rows_scanned == 150
    assert p.bytes_read and p.bytes_read > 0
    assert backend.run(sql, timeout_s=10).plan.bytes_estimated == _size(files)


def test_table_read_twice_counts_twice(backend: DuckDBBackend, mini_data: Path) -> None:
    size = _size(_files(mini_data, "events", DAY))
    p = backend.explain_analyze(
        f"SELECT count(*) FROM events a JOIN events b ON a.event_id = b.event_id "
        f"WHERE a.dt = DATE '{DAY}' AND b.dt = DATE '{DAY}'"
    )
    assert p.files_scanned == 6 and p.bytes_estimated == 2 * size
    q = backend.explain_analyze(
        f"SELECT (SELECT count(*) FROM events WHERE dt = DATE '{DAY}') + "
        f"(SELECT sum(amount) FROM events WHERE dt = DATE '{DAY}')"
    )
    assert q.files_scanned == 6 and q.bytes_estimated == 2 * size


def test_compacted_table_reads_one_file(backend: DuckDBBackend, mini_data: Path) -> None:
    files = _files(mini_data, "events_compact", DAY)
    assert len(files) == 1
    p = backend.explain_analyze(f"SELECT count(*) FROM events_compact WHERE dt = DATE '{DAY}'")
    assert p.files_scanned == 1
    assert p.files_total == len(_files(mini_data, "events_compact"))
    assert p.bytes_estimated == _size(files)


def test_truncated_filename_list_uses_log(backend: DuckDBBackend, mini_data: Path) -> None:
    days = ["2024-01-05", "2024-01-06", "2024-01-07"]
    files = [f for d in days for f in _files(mini_data, "events", d)]
    p = backend.explain_analyze(
        f"SELECT count(*) FROM events WHERE dt BETWEEN DATE '{days[0]}' AND DATE '{days[-1]}'"
    )
    assert p.files_scanned == 9
    assert p.bytes_estimated == _size(files)
    assert p.raw_profile["scan_ops"][0]["exact"] is True


def test_full_scan_and_no_scan(backend: DuckDBBackend, mini_data: Path) -> None:
    p = backend.explain_analyze("SELECT count(*), sum(amount) FROM events")
    assert p.files_scanned == p.files_total == 180
    assert p.bytes_estimated == _size(_files(mini_data, "events"))
    z = backend.explain_analyze("SELECT 1")
    assert z.files_scanned == 0 and z.bytes_estimated == 0
