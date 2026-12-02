"""Dataset generation: TPC-H (DuckDB tpch extension) plus a synthetic `events` table.

Layout is the one in sqlprove.datasets.TABLES. Partition columns live only in the Hive path.
`events` has a FIXED number of days and files per day (independent of `scale`), so the
small-files problem exists at any scale. `events_compact` has the same rows, one file per day.
"""

from __future__ import annotations

import json
import shutil
import tempfile
from datetime import date, timedelta
from pathlib import Path

import duckdb

from sqlprove.datasets import EVENTS_COLUMNS, TABLES

EVENT_DAYS = 180
FILES_PER_DAY = 6  # 180 * 6 = 1080 small files in `events`, at any scale
EVENTS_START = date(2024, 1, 1)
EVENTS_ROWS_AT_SCALE_1 = 10_000_000
MEMORY_LIMIT = "1GB"
THREADS = 2
TPCH_TABLES = (
    "lineitem",
    "orders",
    "customer",
    "nation",
    "region",
    "part",
    "partsupp",
    "supplier",
)
_COPY_OPTS = "FORMAT parquet, COMPRESSION zstd"


def _sql_path(p: Path) -> str:
    return p.resolve().as_posix().replace("'", "''")


def _connect(tmp: Path, memory_limit: str = MEMORY_LIMIT) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.execute(f"SET memory_limit='{memory_limit}'")
    con.execute(f"SET threads={THREADS}")
    con.execute(f"SET temp_directory='{_sql_path(tmp)}'")
    return con


def _load_tpch(con: duckdb.DuckDBPyConnection, scale: float) -> None:
    try:
        con.execute("INSTALL tpch")
        con.execute("LOAD tpch")
    except duckdb.Error as exc:
        raise RuntimeError(
            "Could not install/load the DuckDB 'tpch' extension. The first INSTALL downloads it "
            "from the internet (extensions.duckdb.org); check your network or proxy and retry. "
            f"Original error: {exc}"
        ) from exc
    con.execute(f"CALL dbgen(sf={float(scale)!r})")


def _events_select(seed: int, day_index: int, rows_per_day: int, file_idx: int | None) -> str:
    """Rows of one day (optionally one of FILES_PER_DAY slices). Pure function of the ids."""
    lo = day_index * rows_per_day
    hi = lo + rows_per_day
    day = (EVENTS_START + timedelta(days=day_index)).isoformat()
    where = f"WHERE k % {FILES_PER_DAY} = {file_idx}" if file_idx is not None else ""
    # hash(k, seed) is deterministic; user_id is skewed toward small ids.
    return f"""
        SELECT k::BIGINT AS event_id,
               (pow(hash(k, {seed}, 1) % 100000 / 100000.0, 2) * 50000)::BIGINT AS user_id,
               (CASE WHEN hash(k, {seed}, 2) % 10 < 6 THEN 'view'
                     WHEN hash(k, {seed}, 2) % 10 < 8 THEN 'click'
                     WHEN hash(k, {seed}, 2) % 10 < 9 THEN 'scroll'
                     ELSE 'buy' END)::VARCHAR AS event_type,
               round((hash(k, {seed}, 3) % 100000) / 100.0, 2)::DOUBLE AS amount,
               (CAST(DATE '{day}' AS TIMESTAMP)
                   + to_seconds((hash(k, {seed}, 4) % 86400)::BIGINT))::TIMESTAMP AS event_ts
        FROM range({lo}, {hi}) t(k) {where}
    """


def _copy(con: duckdb.DuckDBPyConnection, query: str, target: Path, extra: str = "") -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    con.execute(f"COPY ({query}) TO '{_sql_path(target)}' ({_COPY_OPTS}{extra})")


def _write_events(con: duckdb.DuckDBPyConnection, out: Path, scale: float, seed: int) -> int:
    rows_per_day = max(FILES_PER_DAY, round(EVENTS_ROWS_AT_SCALE_1 * scale / EVENT_DAYS))
    cols = ", ".join(EVENTS_COLUMNS)
    for d in range(EVENT_DAYS):
        day = (EVENTS_START + timedelta(days=d)).isoformat()
        for f in range(FILES_PER_DAY):
            sel = _events_select(seed, d, rows_per_day, f)
            target = out / "events" / f"dt={day}" / f"part-{f}.parquet"
            _copy(con, f"SELECT {cols} FROM ({sel})", target)
        sel = _events_select(seed, d, rows_per_day, None)
        _copy(
            con,
            f"SELECT {cols} FROM ({sel})",
            out / "events_compact" / f"dt={day}" / "part-0.parquet",
        )
    return rows_per_day * EVENT_DAYS


def generate(scale: float, out: Path, seed: int = 42) -> None:
    """Write the layout described by sqlprove.datasets.TABLES under `out`, plus `_meta.json`."""
    if scale <= 0:
        raise ValueError("scale must be > 0")
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    for name in TABLES:  # start clean so the result only depends on (scale, seed)
        shutil.rmtree(out / name, ignore_errors=True)
    with tempfile.TemporaryDirectory(prefix="sqlprove_duck_") as tmp:
        con = _connect(Path(tmp))
        try:
            _load_tpch(con, scale)
            _copy(
                con,
                "SELECT *, year(l_shipdate)::INTEGER AS l_ship_year, "
                "month(l_shipdate)::INTEGER AS l_ship_month FROM lineitem",
                out / "lineitem",
                ", PARTITION_BY (l_ship_year, l_ship_month), OVERWRITE_OR_IGNORE",
            )
            _copy(
                con,
                "SELECT *, year(o_orderdate)::INTEGER AS o_order_year FROM orders",
                out / "orders",
                ", PARTITION_BY (o_order_year), OVERWRITE_OR_IGNORE",
            )
            for name in TPCH_TABLES[2:]:
                _copy(con, f"SELECT * FROM {name}", out / name / "data.parquet")
            events_rows = _write_events(con, out, scale, seed)
        finally:
            con.close()
    meta = {
        "scale": scale,
        "seed": seed,
        "duckdb_version": duckdb.__version__,
        "events_rows": events_rows,
        "events_days": EVENT_DAYS,
        "events_files_per_day": FILES_PER_DAY,
    }
    (out / "_meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
