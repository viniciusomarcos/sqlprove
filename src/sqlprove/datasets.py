"""Table layouts of the generated dataset and the DuckDB views over them.

Shared contract. FROZEN after the F1b contract fix: phase 2 workers must not edit this file.
A change goes through the conductor.

Partition columns are Hive directories (`l_ship_year=1995/l_ship_month=3/part-0.parquet`).
Here they are typed (INTEGER, DATE). On Athena the partition column is usually a string, so
queries that compare it with numbers or dates behave differently there.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import duckdb
from pydantic import BaseModel, Field

# Columns of `events` (data files). The partition column `dt` is the date of `event_ts`
# (dt = CAST(event_ts AS DATE)); it is stored in the Hive directory, not in the files of
# `events`. datagen, the catalog queries and the tests must use exactly these names.
EVENTS_COLUMNS: dict[str, str] = {
    "event_id": "BIGINT",
    "user_id": "BIGINT",
    "event_type": "VARCHAR",
    "amount": "DOUBLE",
    "event_ts": "TIMESTAMP",
}


class PartitionDerivation(BaseModel):
    """A partition column is derived from `source_column` with `transform`."""

    source_column: str
    transform: Literal["year", "month", "date"]


class TableLayout(BaseModel):
    name: str
    path_glob: str  # relative to the data folder, always with '/'
    hive_partitioning: bool = False
    partition_columns: dict[str, str] = Field(default_factory=dict)  # name -> DuckDB type
    # partition column -> how it is derived from a data column
    partition_derivations: dict[str, PartitionDerivation] = Field(default_factory=dict)
    compacted_variant: str | None = None


class ColumnInfo(BaseModel):
    name: str
    type: str


class TableSchema(BaseModel):
    """Schema of one table as seen by a backend (columns include the partition columns)."""

    name: str
    columns: list[ColumnInfo]
    partition_columns: list[str] = Field(default_factory=list)
    partition_derivations: dict[str, PartitionDerivation] = Field(default_factory=dict)
    compacted_variant: str | None = None


def _part(
    name: str,
    cols: dict[str, str],
    derivations: dict[str, PartitionDerivation],
    compacted: str | None = None,
) -> TableLayout:
    return TableLayout(
        name=name,
        path_glob=f"{name}/**/*.parquet",
        hive_partitioning=True,
        partition_columns=cols,
        partition_derivations=derivations,
        compacted_variant=compacted,
    )


def _flat(name: str) -> TableLayout:
    return TableLayout(name=name, path_glob=f"{name}/*.parquet")


_DT = {"dt": PartitionDerivation(source_column="event_ts", transform="date")}

TABLES: dict[str, TableLayout] = {
    t.name: t
    for t in [
        _part(
            "lineitem",
            {"l_ship_year": "INTEGER", "l_ship_month": "INTEGER"},
            {
                "l_ship_year": PartitionDerivation(source_column="l_shipdate", transform="year"),
                "l_ship_month": PartitionDerivation(source_column="l_shipdate", transform="month"),
            },
        ),
        _part(
            "orders",
            {"o_order_year": "INTEGER"},
            {"o_order_year": PartitionDerivation(source_column="o_orderdate", transform="year")},
        ),
        # Many small files on purpose; events_compact holds the same rows in few files.
        _part("events", {"dt": "DATE"}, _DT, compacted="events_compact"),
        _part("events_compact", {"dt": "DATE"}, _DT),
        _flat("customer"),
        _flat("nation"),
        _flat("region"),
        _flat("part"),
        _flat("partsupp"),
        _flat("supplier"),
    ]
}


def create_views(con: duckdb.DuckDBPyConnection, data_dir: Path) -> None:
    """Create one VIEW per table in TABLES over read_parquet, with explicit hive types."""
    base = Path(data_dir).resolve().as_posix()
    for t in TABLES.values():
        glob = f"{base}/{t.path_glob}"
        args = [f"'{glob}'"]
        if t.hive_partitioning:
            types = ", ".join(f"'{c}': '{ty}'" for c, ty in t.partition_columns.items())
            args += [
                "hive_partitioning=true",
                f"hive_types={{{types}}}",
                "hive_types_autocast=false",
            ]
        else:
            args.append("hive_partitioning=false")
        scan = f"read_parquet({', '.join(args)})"
        con.execute(f"CREATE OR REPLACE VIEW {t.name} AS SELECT * FROM {scan}")


def describe_schema(con: duckdb.DuckDBPyConnection) -> dict[str, TableSchema]:
    """Schema of every table in TABLES, from DESCRIBE on its view (create_views first)."""
    out: dict[str, TableSchema] = {}
    for t in TABLES.values():
        rows = con.execute(f"DESCRIBE {t.name}").fetchall()
        out[t.name] = TableSchema(
            name=t.name,
            columns=[ColumnInfo(name=r[0], type=r[1]) for r in rows],
            partition_columns=list(t.partition_columns),
            partition_derivations=dict(t.partition_derivations),
            compacted_variant=t.compacted_variant,
        )
    return out
