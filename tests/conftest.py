"""Shared fixtures.

FROZEN for phase 2: workers must not edit this file; add fixtures in your own test file.
"""

from __future__ import annotations

from pathlib import Path

import duckdb
import pytest

from sqlprove.datasets import create_views

EVENT_DAYS = 60
FILES_PER_DAY = 3
ROWS_PER_DAY = 150
LINEITEM_ROWS = 6000
ORDERS_ROWS = 1500


def _copy(con, query: str, target: Path, partition_by: str | None = None) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    opts = "FORMAT parquet, COMPRESSION zstd"
    if partition_by:
        opts += f", PARTITION_BY ({partition_by}), OVERWRITE_OR_IGNORE"
    con.execute(f"COPY ({query}) TO '{target.as_posix()}' ({opts})")


def build_mini_data(root: Path) -> Path:
    """Deterministic tiny dataset in the layout of sqlprove.datasets.TABLES (pure DuckDB)."""
    con = duckdb.connect()
    con.execute("SET memory_limit='512MB'; SET threads=2")

    # lineitem: partitioned by l_ship_year/l_ship_month, derived from l_shipdate
    q = f"""
        SELECT i AS l_orderkey, (i * 7) % 200 + 1 AS l_partkey, (i * 13) % 50 + 1 AS l_suppkey,
               (i % 50) + 1 AS l_quantity, ((i * 37) % 10000) / 10.0 AS l_extendedprice,
               ((i % 11) / 100.0) AS l_discount,
               CASE WHEN i % 3 = 0 THEN 'R' WHEN i % 3 = 1 THEN 'A' ELSE 'N' END AS l_returnflag,
               DATE '1995-01-01' + CAST((i * 5) % 700 AS INTEGER) AS l_shipdate
        FROM range({LINEITEM_ROWS}) t(i)
    """
    _copy(
        con,
        "SELECT *, year(l_shipdate)::INTEGER AS l_ship_year, "
        f"month(l_shipdate)::INTEGER AS l_ship_month FROM ({q})",
        root / "lineitem",
        "l_ship_year, l_ship_month",
    )

    q = f"""
        SELECT i AS o_orderkey, (i * 3) % 150 + 1 AS o_custkey,
               ((i * 91) % 50000) / 10.0 AS o_totalprice,
               DATE '1993-01-01' + CAST((i * 11) % 1500 AS INTEGER) AS o_orderdate
        FROM range({ORDERS_ROWS}) t(i)
    """
    _copy(
        con,
        f"SELECT *, year(o_orderdate)::INTEGER AS o_order_year FROM ({q})",
        root / "orders",
        "o_order_year",
    )

    # events: EVENT_DAYS partitions x FILES_PER_DAY small files; events_compact: same rows
    ev = f"""
        SELECT d * 100000 + r AS event_id, (r * 17) % 500 AS user_id,
               ['view','click','buy','scroll'][(r % 4) + 1] AS event_type,
               ((r * 29) % 1000) / 10.0 AS amount,
               CAST(DATE '2024-01-01' + CAST(d AS INTEGER) AS TIMESTAMP)
                   + to_seconds(r * 500) AS event_ts,
               DATE '2024-01-01' + CAST(d AS INTEGER) AS dt, r AS r
        FROM range({EVENT_DAYS}) a(d), range({ROWS_PER_DAY}) b(r)
    """
    con.execute(f"CREATE TABLE ev AS {ev}")
    for d in range(EVENT_DAYS):
        for f in range(FILES_PER_DAY):
            day = con.execute("SELECT DATE '2024-01-01' + ?", [d]).fetchone()[0]
            target = root / "events" / f"dt={day.isoformat()}" / f"part-{f}.parquet"
            _copy(
                con,
                f"SELECT event_id, user_id, event_type, amount, event_ts FROM ev "
                f"WHERE dt = DATE '{day.isoformat()}' AND r % {FILES_PER_DAY} = {f}",
                target,
            )
    _copy(
        con,
        "SELECT event_id, user_id, event_type, amount, event_ts, dt FROM ev",
        root / "events_compact",
        "dt",
    )

    # small dimension tables
    dims = {
        "customer": "SELECT i AS c_custkey, 'Customer#' || i AS c_name, i % 25 AS c_nationkey "
        "FROM range(1, 151) t(i)",
        "nation": "SELECT i AS n_nationkey, 'NATION' || i AS n_name, i % 5 AS n_regionkey "
        "FROM range(25) t(i)",
        "region": "SELECT i AS r_regionkey, 'REGION' || i AS r_name FROM range(5) t(i)",
        "part": "SELECT i AS p_partkey, 'Part#' || i AS p_name, i % 40 AS p_size "
        "FROM range(1, 201) t(i)",
        "partsupp": "SELECT i AS ps_partkey, (i * 3) % 50 + 1 AS ps_suppkey, "
        "(i * 7) % 1000 AS ps_availqty FROM range(1, 201) t(i)",
        "supplier": "SELECT i AS s_suppkey, 'Supplier#' || i AS s_name, i % 25 AS s_nationkey "
        "FROM range(1, 51) t(i)",
    }
    for name, query in dims.items():
        _copy(con, query, root / name / "data.parquet")
    con.close()
    return root


@pytest.fixture(scope="session")
def mini_data(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return build_mini_data(tmp_path_factory.mktemp("mini_data"))


@pytest.fixture
def duck_con(mini_data: Path):
    con = duckdb.connect()
    con.execute("SET memory_limit='512MB'; SET threads=2")
    create_views(con, mini_data)
    yield con
    con.close()
