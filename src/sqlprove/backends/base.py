"""Backend interface. Shared contract.

FROZEN after the F1b contract fix: phase 2 workers must not edit this file. A change goes
through the conductor. Measurement helpers belong in backends/duckdb_backend.py or in a new
module under backends/.

To add a backend (for example Athena or Trino), create a class with these three methods in a
new module under sqlprove/backends/. No registration is needed: the benchmark receives any
object that satisfies this Protocol.

run(sql, timeout_s=...) executes the SQL (`repeat` timed runs after `warmup` runs) and returns
a RunResult with wall_times_s, result_hash, row_count, columns, dtypes and table (only when
row_count <= MAX_COMPARE_ROWS). result_hash follows the definition in sqlprove.metrics.
`timeout_s` applies to EACH execution (every warm-up and every timed run), not to the total.
The plan (explain_analyze) runs in an execution separate from the timed ones, so measuring
bytes never inflates the timings.

explain_analyze(sql) returns PlanStats with the meaning defined in sqlprove.metrics.PlanStats.
For Athena, map bytes_estimated to the query statistics "DataScannedInBytes" and files_scanned
to the "$path" count; for Trino, use EXPLAIN ANALYZE input statistics.

schema() returns the table schemas the backend can query, keyed by table name. A DuckDB
backend reads them from its views (see sqlprove.datasets.describe_schema); an Athena or Trino
backend would read them from the catalog (Glue / information_schema), including partition keys.
"""

from __future__ import annotations

from typing import Protocol

from sqlprove.datasets import TableSchema
from sqlprove.metrics import PlanStats, RunResult


class Backend(Protocol):
    def run(self, sql: str, *, timeout_s: int) -> RunResult: ...

    def explain_analyze(self, sql: str) -> PlanStats: ...

    def schema(self) -> dict[str, TableSchema]: ...
