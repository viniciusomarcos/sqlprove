"""Result equivalence between original and candidate. Implemented by W-equiv."""

from __future__ import annotations

import math
from decimal import Decimal
from typing import Any, Literal

import pyarrow as pa
import sqlglot
from pydantic import BaseModel
from sqlglot import exp

from sqlprove.metrics import RunResult

EquivalenceKind = Literal[
    "equivalent",
    "different_result",
    "execution_error",
    "timeout",
    "unverifiable",
]


class EquivalenceResult(BaseModel):
    equivalent: bool
    kind: EquivalenceKind
    reason: str | None = None


_ABS_TOL = 1e-12
_SORT_DIGITS = 10  # sort keys round floats like result_hash, so noise rarely reorders rows


def _res(kind: EquivalenceKind, reason: str | None = None) -> EquivalenceResult:
    return EquivalenceResult(equivalent=kind == "equivalent", kind=kind, reason=reason)


def _is_numeric_type(t: pa.DataType) -> bool:
    return pa.types.is_integer(t) or pa.types.is_floating(t) or pa.types.is_decimal(t)


def _columns(r: RunResult) -> list[str]:
    if r.columns:
        return list(r.columns)
    return list(r.table.column_names) if r.table is not None else []


def _row_count(r: RunResult) -> int | None:
    if r.row_count is not None:
        return r.row_count
    return r.table.num_rows if r.table is not None else None


def _is_nan(v: Any) -> bool:
    return (isinstance(v, float) and math.isnan(v)) or (isinstance(v, Decimal) and v.is_nan())


def _num_equal(a: Any, b: Any, rel_tol: float) -> bool:
    if a is None or b is None:
        return a is None and b is None
    na, nb = _is_nan(a), _is_nan(b)
    if na or nb:
        return na and nb
    if a == b:  # exact (int, Decimal, float, inf) without float conversion
        return True
    fa, fb = float(a), float(b)
    if math.isinf(fa) or math.isinf(fb):
        return fa == fb
    return math.isclose(fa, fb, rel_tol=rel_tol, abs_tol=_ABS_TOL)


def _cell_equal(a: Any, b: Any, numeric: bool, rel_tol: float) -> bool:
    if numeric:
        return _num_equal(a, b, rel_tol)
    if a is None or b is None:
        return a is None and b is None
    return bool(a == b)


def _num_key(v: Any) -> tuple[int, float]:
    if v is None:
        return (0, 0.0)
    if _is_nan(v):
        return (1, 0.0)
    f = float(v)
    if math.isinf(f) or f == 0.0:
        return (2, f)
    return (2, float(f"{f:.{_SORT_DIGITS - 1}e}"))


def _plain_key(v: Any) -> tuple[int, str]:
    return (0, "") if v is None else (1, f"{type(v).__name__}:{v!r}")


def _sorted_rows(cols: list[list[Any]], numeric: list[bool]) -> list[tuple[Any, ...]]:
    """Rows ordered by the non-numeric columns first, then by the numeric ones."""
    order = [i for i, n in enumerate(numeric) if not n] + [i for i, n in enumerate(numeric) if n]
    n_rows = len(cols[0]) if cols else 0

    def key(i: int) -> tuple[Any, ...]:
        return tuple(_num_key(cols[c][i]) if numeric[c] else _plain_key(cols[c][i]) for c in order)

    idx = sorted(range(n_rows), key=key)
    return [tuple(c[i] for c in cols) for i in idx]


def _fmt(v: Any) -> str:
    return "NULL" if v is None else repr(v)


def compare(
    original: RunResult,
    candidate: RunResult,
    *,
    ordered: bool,
    approximate: bool = False,
    tolerance: float | None = None,
    rel_tol: float = 1e-9,
) -> EquivalenceResult:
    """Decide whether `candidate` returns the same result as `original`.

    kind: "equivalent", "different_result", "execution_error" (a run has ok=False),
    "timeout" (a run has timed_out) or "unverifiable"; `reason` is free text for humans.

    Rules:
    - Columns are compared by position: same count and same names (case-insensitive).
    - Row order and tolerance use only `table`. Without `table` (above MAX_COMPARE_ROWS) only
      result_hash decides, with no tolerance. If `ordered` is true and `table` is missing,
      the candidate is discarded as kind="unverifiable", reason "ordem não verificável".
    - result_hash is the sha256 of the rows in canonical order (independent of row order),
      floats normalized to 10 significant digits, without column names (see metrics).
    - approximate=True: `tolerance` is relative, per numeric cell; non-numeric cells must be
      equal. Otherwise numeric cells match within `rel_tol`.

    Conservative: it may reject equal results at a boundary (unordered rows that differ only
    by noisy floats can sort differently), but it never accepts different results.
    """
    if original.timed_out or candidate.timed_out:
        who = "original" if original.timed_out else "candidata"
        return _res("timeout", f"timeout na {who}")
    if not original.ok:
        return _res("execution_error", f"a query original falhou: {original.error}")
    if not candidate.ok:
        return _res("execution_error", f"a candidata falhou: {candidate.error}")

    oc, cc = _columns(original), _columns(candidate)
    if len(oc) != len(cc):
        return _res("different_result", f"quantidade de colunas: {len(oc)} x {len(cc)}")
    for i, (a, b) in enumerate(zip(oc, cc, strict=True)):
        if a.lower() != b.lower():
            return _res("different_result", f"coluna {i + 1} com nome diferente: {a!r} x {b!r}")
    orc, crc = _row_count(original), _row_count(candidate)
    if orc != crc:
        return _res("different_result", f"row_count: {orc} x {crc}")

    ot, ct = original.table, candidate.table
    if ot is None or ct is None:
        if ordered:
            return _res("unverifiable", "ordem não verificável")
        if original.result_hash is None or candidate.result_hash is None:
            return _res("unverifiable", "sem tabela e sem result_hash")
        if original.result_hash == candidate.result_hash:
            return _res("equivalent", "result_hash igual (sem tabela)")
        return _res("different_result", "result_hash diferente (sem tabela, sem tolerância)")

    if ot.num_columns != len(oc) or ct.num_columns != len(cc):
        return _res("unverifiable", "tabela inconsistente com as colunas")
    if ot.num_rows != ct.num_rows:
        return _res("different_result", f"linhas na tabela: {ot.num_rows} x {ct.num_rows}")
    tol = tolerance if approximate and tolerance is not None else rel_tol

    numeric: list[bool] = []
    for i, name in enumerate(oc):
        a, b = _is_numeric_type(ot.column(i).type), _is_numeric_type(ct.column(i).type)
        if a != b and ot.num_rows:
            return _res(
                "different_result",
                f"coluna {name!r} com tipo diferente: {ot.column(i).type} x {ct.column(i).type}",
            )
        numeric.append(a)
    ocols = [ot.column(i).to_pylist() for i in range(ot.num_columns)]
    ccols = [ct.column(i).to_pylist() for i in range(ct.num_columns)]

    if ordered:
        orows = list(zip(*ocols, strict=True)) if ocols else []
        crows = list(zip(*ccols, strict=True)) if ccols else []
        where = "linha {}"
    else:
        orows, crows = _sorted_rows(ocols, numeric), _sorted_rows(ccols, numeric)
        where = "linha {} (na ordenação canônica)"
    for r, (ra, rb) in enumerate(zip(orows, crows, strict=True), start=1):
        for c, (a, b) in enumerate(zip(ra, rb, strict=True)):
            if not _cell_equal(a, b, numeric[c], tol):
                return _res(
                    "different_result",
                    f"{where.format(r)}, coluna {oc[c]!r}: {_fmt(a)} x {_fmt(b)}",
                )
    return _res("equivalent")


def _unwrap(node: exp.Expression) -> exp.Expression:
    while isinstance(node, exp.Subquery) and not node.args.get("order"):
        node = node.this
    return node


def _leftmost_select(node: exp.Expression) -> exp.Select | None:
    node = _unwrap(node)
    while isinstance(node, exp.SetOperation):
        node = _unwrap(node.this)
    return node if isinstance(node, exp.Select) else None


def _strip(e: exp.Expression) -> exp.Expression:
    while isinstance(e, (exp.Alias, exp.Ordered, exp.Paren)):
        e = e.this
    return e


def has_deterministic_order(sql: str) -> bool:
    """True when the query has an ORDER BY that fixes the row order completely.

    Conservative: the ORDER BY must cover every projected column or every GROUP BY key.
    """
    try:
        top = _unwrap(sqlglot.parse_one(sql, dialect="duckdb"))
        sel = _leftmost_select(top)
        order = top.args.get("order")
        if sel is None or not order:
            return False
        projs = list(sel.expressions)
        if not projs or any(_strip(p).is_star for p in projs):
            return False

        alias_of = {p.alias.lower(): _strip(p) for p in projs if isinstance(p, exp.Alias)}
        col_of = {
            _strip(p).name.lower(): _strip(p)
            for p in projs
            if isinstance(_strip(p), exp.Column) and not isinstance(p, exp.Alias)
        }

        def resolve(e: exp.Expression) -> str | None:
            e = _strip(e)
            if isinstance(e, exp.Literal) and not e.is_string:
                try:
                    i = int(e.name)
                except ValueError:
                    return None
                return _strip(projs[i - 1]).sql("duckdb") if 1 <= i <= len(projs) else None
            if isinstance(e, exp.Column) and not e.table:
                name = e.name.lower()
                if name in alias_of:
                    return alias_of[name].sql("duckdb")
                if name in col_of:
                    return col_of[name].sql("duckdb")
            return e.sql("duckdb")

        keys = [resolve(o) for o in order.expressions]
        if any(k is None for k in keys):
            return False
        covered = set(keys)
        proj_keys = {_strip(p).sql("duckdb") for p in projs}
        if proj_keys <= covered:
            return True
        group = sel.args.get("group") if top is sel else None
        if group is not None:
            if group.args.get("all") or any(
                group.args.get(k) for k in ("grouping_sets", "rollup", "cube", "totals")
            ):
                return False
            gkeys = [resolve(g) for g in group.expressions]
            return bool(gkeys) and None not in gkeys and set(gkeys) <= covered
        return False
    except Exception:  # noqa: BLE001 - unparseable or unexpected SQL is never "deterministic"
        return False
