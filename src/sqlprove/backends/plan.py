"""PlanStats from the DuckDB profile (EXPLAIN ANALYZE JSON) and the FileSystem log.

Rule that turns files into bytes_estimated, per scan operator (see `scan_operators` and
`attribute_bytes`):

1. Each Parquet scan operator reports "Scanning Files" "read/total" (or only "Total Files Read"
   when there is no filter: read = total) and "Filename(s)", which lists only the FIRST 5 files
   of its pruned list. Its table is the folder of the data folder those names live in.
2. Operator with all its files listed (read <= 5): bytes = sum of os.path.getsize of them.
   Exact, and a table scanned twice counts twice.
3. Operator with more files than listed: the remaining `need = read - listed` files come from
   the FileSystem log: files of that table with a READ, minus the listed ones. The file that
   DuckDB opens only to infer the schema of the glob while planning (the paths read by a
   plain EXPLAIN of the same SQL) is dropped when there are more candidates than `need`.
   If candidates == need the result is exact.
4. Limits (marked exact=False in raw_profile["scan_ops"]): when the same table is scanned by
   several truncated operators with different file sets, or a scan did not read every file it
   listed (LIMIT, dynamic filters), the candidates do not match `need`. Then the missing or
   surplus files are priced at the mean size of the candidate files (or of the table's files
   on disk when there is no candidate). The error is bounded by file-size dispersion within
   one table, small for the generated layout (same-sized partition files).
5. Scans that are not Parquet (range(), generate_series) are ignored.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlprove.metrics import PlanStats

_SCANNING = re.compile(r"^\s*(\d+)\s*/\s*(\d+)\s*$")


@dataclass
class ScanOp:
    table: str | None
    files_read: int
    files_total: int
    rows: int
    listed: list[str]
    bytes: int = 0
    exact: bool = True
    extra: dict[str, Any] = field(default_factory=dict)


def _norm(p: str) -> str:
    return os.path.normcase(p).replace("\\", "/")


class Layout:
    """Maps file paths to table names for one data folder."""

    def __init__(self, data_dir: Path, tables: list[str]) -> None:
        self.base = _norm(Path(data_dir).resolve().as_posix()).rstrip("/")
        self.tables = tables
        self._files: dict[str, list[str]] = {}

    def table_of(self, path: str) -> str | None:
        p = _norm(path)
        for t in self.tables:
            if p.startswith(f"{self.base}/{t}/"):
                return t
        return None

    def files_of(self, table: str) -> list[str]:
        if table not in self._files:
            root = Path(self.base) / table
            self._files[table] = [str(f) for f in root.rglob("*.parquet")] if root.is_dir() else []
        return self._files[table]


def _find_scans(node: Any, out: list[dict]) -> list[dict]:
    if isinstance(node, dict):
        if node.get("type") == "TABLE_SCAN":
            out.append(node)
        for c in node.get("children", []):
            _find_scans(c, out)
    elif isinstance(node, list):
        for c in node:
            _find_scans(c, out)
    return out


def _split_names(text: str) -> list[str]:
    parts = [p.strip() for p in text.split(", ")]
    # without a file filter DuckDB prints the glob itself instead of file names
    return [p for p in parts if p.lower().endswith(".parquet") and "*" not in p]


def scan_operators(profile: dict[str, Any], layout: Layout) -> list[ScanOp]:
    ops: list[ScanOp] = []
    for node in _find_scans(profile.get("operator", []), []):
        info = node.get("extra_info", {}) or {}
        if "PARQUET" not in str(info.get("Function", "")).upper():
            continue
        raw = str(info.get("Filename(s)", ""))
        listed = _split_names(raw)
        m = _SCANNING.match(str(info.get("Scanning Files", "")))
        if m:
            read, total = int(m.group(1)), int(m.group(2))
        else:
            read = int(info.get("Total Files Read", len(listed)) or 0)
            total = read
        table = layout.table_of(raw.split(", ")[0].strip()) if raw else None
        ops.append(ScanOp(table, read, total, int(node.get("rows_scanned", 0) or 0), listed))
    return ops


def _size(path: str) -> int:
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def attribute_bytes(
    ops: list[ScanOp], read_paths: set[str], bind_paths: set[str], layout: Layout
) -> None:
    """Fill `bytes` and `exact` of each operator (rules 2 to 4 of the module docstring)."""
    read_by_table: dict[str, set[str]] = {}
    for p in read_paths:
        t = layout.table_of(p)
        if t:
            read_by_table.setdefault(t, set()).add(p)
    bind_norm = {_norm(p) for p in bind_paths}
    for op in ops:
        listed_bytes = sum(_size(p) for p in op.listed)
        need = op.files_read - len(op.listed)
        if need <= 0 or op.table is None:
            op.bytes = listed_bytes
            op.exact = need <= 0 and op.table is not None or not op.files_read
            continue
        listed_norm = {_norm(p) for p in op.listed}
        cand = [p for p in read_by_table.get(op.table, set()) if _norm(p) not in listed_norm]
        if len(cand) > need:
            cand = [p for p in cand if _norm(p) not in bind_norm]
        sizes = [_size(p) for p in cand]
        op.exact = len(cand) == need
        if op.exact:
            extra = sum(sizes)
        else:
            pool = sizes or [_size(p) for p in layout.files_of(op.table)]
            mean = sum(pool) / len(pool) if pool else 0
            known = sum(sizes) if len(cand) < need else 0
            extra = known + round(mean * (need - min(len(cand), need)))
        op.bytes = listed_bytes + extra


def parse_log(rows: list[str]) -> tuple[set[str], int]:
    """(paths with at least one READ, sum of READ bytes) from FileSystem log messages."""
    paths: set[str] = set()
    total = 0
    for msg in rows:
        try:
            d = json.loads(msg)
        except ValueError:
            continue
        if d.get("op") == "READ" and "path" in d:
            paths.add(d["path"])
            try:
                total += int(d.get("bytes", 0))
            except (TypeError, ValueError):
                pass
    return paths, total


def build_plan_stats(
    profile: dict[str, Any],
    layout: Layout,
    read_paths: set[str],
    bytes_read: int,
    bind_paths: set[str],
) -> PlanStats:
    ops = scan_operators(profile, layout)
    attribute_bytes(ops, read_paths, bind_paths, layout)
    peak = (profile.get("system", {}) or {}).get("peak_buffer_memory")
    return PlanStats(
        rows_scanned=sum(o.rows for o in ops),
        files_scanned=sum(o.files_read for o in ops),
        files_total=sum(o.files_total for o in ops),
        bytes_estimated=sum(o.bytes for o in ops),
        bytes_read=bytes_read,
        peak_memory_mb=round(peak / (1024 * 1024), 2) if peak else None,
        raw_profile={
            "profile": profile,
            "scan_ops": [
                {
                    "table": o.table,
                    "files_read": o.files_read,
                    "files_total": o.files_total,
                    "bytes": o.bytes,
                    "exact": o.exact,
                }
                for o in ops
            ],
        },
    )
