"""Metrics model and the improvement criterion.

Shared contract. FROZEN after the F1b contract fix: phase 2 workers must not edit this file.
A change goes through the conductor. Measurement helpers belong in backends/duckdb_backend.py
or in a new module under backends/.
"""

from __future__ import annotations

from typing import Any

import pyarrow as pa
from pydantic import BaseModel, ConfigDict, Field

# Above this row count `table` is not kept and the equivalence check decides by result_hash
# alone (no tolerance; if the query has a deterministic order, the candidate is discarded as
# unverifiable).
MAX_COMPARE_ROWS = 200_000

IO_MIN_REDUCTION = 0.05
TIME_MAX_RATIO = 0.85
TIME_MIN_ORIGINAL_S = 0.050


class PlanStats(BaseModel):
    """Scan statistics of one query plan.

    bytes_estimated approximates the Athena "Data Scanned" metric: the sum, per scan
    operator, of the on-disk size of the files that operator read. A table read twice (for
    example a self-join or a repeated subquery) counts twice. Reads done only to plan the
    query or to infer the schema of a glob do not count.

    files_scanned and files_total are also summed per scan operator (files read by the
    operator, and files that made up the scanned tables before partition pruning).

    bytes_read is the sum of the bytes actually read according to the FileSystem log. It is
    informational only and is NOT part of the improvement criterion.

    How the numbers are measured is up to the backend; this contract only defines what they
    mean.
    """

    rows_scanned: int | None = None
    files_scanned: int | None = None
    files_total: int | None = None
    bytes_estimated: int | None = None
    bytes_read: int | None = None
    peak_memory_mb: float | None = None
    raw_profile: dict[str, Any] | None = Field(default=None, exclude=True)


class RunResult(BaseModel):
    """Outcome of running one SQL statement."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    sql: str
    ok: bool
    error: str | None = None
    timed_out: bool = False
    wall_time_s: float | None = None  # median of wall_times_s
    wall_times_s: list[float] = Field(default_factory=list)
    row_count: int | None = None
    columns: list[str] = Field(default_factory=list)
    dtypes: list[str] = Field(default_factory=list)
    # sha256 over the rows in canonical order (independent of row order), floats normalized
    # to 10 significant digits, column names excluded. Computed by the backend for every
    # successful run, including results above MAX_COMPARE_ROWS.
    result_hash: str | None = None
    # Only present when row_count <= MAX_COMPARE_ROWS. Excluded from JSON. Row order and
    # tolerance comparisons use only this table.
    table: pa.Table | None = Field(default=None, exclude=True)
    plan: PlanStats | None = None


class Improvement(BaseModel):
    io_improved: bool
    time_improved: bool
    improved: bool
    bytes_reduction_pct: float | None = None
    time_reduction_pct: float | None = None


def _reduction_pct(orig: float | int | None, cand: float | int | None) -> float | None:
    if orig is None or cand is None or orig <= 0:
        return None
    return (1.0 - cand / orig) * 100.0


def classify_improvement(original: RunResult, candidate: RunResult) -> Improvement:
    """Decide whether `candidate` improves on `original`. Pure function.

    I/O improvement: candidate bytes_estimated <= (1 - IO_MIN_REDUCTION) x original AND
    candidate files_scanned <= original (see PlanStats for what the numbers mean;
    bytes_read does not take part).

    Time improvement: candidate median <= TIME_MAX_RATIO x original median AND original
    median >= TIME_MIN_ORIGINAL_S AND max(candidate.wall_times_s) < min(original.wall_times_s)
    (the measurement ranges must not overlap).

    A missing (None) field never counts as an improvement.
    """
    op, cp = original.plan, candidate.plan
    ob = op.bytes_estimated if op else None
    cb = cp.bytes_estimated if cp else None
    of = op.files_scanned if op else None
    cf = cp.files_scanned if cp else None
    io = (
        ob is not None
        and cb is not None
        and of is not None
        and cf is not None
        and cb <= (1 - IO_MIN_REDUCTION) * ob
        and cf <= of
    )

    ot, ct = original.wall_time_s, candidate.wall_time_s
    time_ok = (
        ot is not None
        and ct is not None
        and bool(original.wall_times_s)
        and bool(candidate.wall_times_s)
        and ot >= TIME_MIN_ORIGINAL_S
        and ct <= TIME_MAX_RATIO * ot
        and max(candidate.wall_times_s) < min(original.wall_times_s)
    )
    return Improvement(
        io_improved=bool(io),
        time_improved=bool(time_ok),
        improved=bool(io or time_ok),
        bytes_reduction_pct=_reduction_pct(ob, cb),
        time_reduction_pct=_reduction_pct(ot, ct),
    )
