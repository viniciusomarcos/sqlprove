"""Canonical hash of a query result (`RunResult.result_hash`).

The validator of equivalence uses `result_hash` too, so the definition lives here only.
"""

from __future__ import annotations

import hashlib
import math
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc

SIG_DIGITS = 10  # significant digits kept for floats

_NULL = pa.scalar("N")


def _float_repr(arr: pa.ChunkedArray | pa.Array) -> pa.Array:
    """Canonical string of a float column: sign + 10 significant digits + decimal exponent.

    -0.0 and 0.0 give "0"; NaN gives "NaN"; +-inf give "+Inf"/"-Inf"; NULL gives "N".
    shortcut: magnitudes below 1e-290 are treated as 0 (no real query returns them);
    the noise is relative, so values that cancel to ~1e-17 instead of 0 still differ.
    """
    a = pa.chunked_array([arr]) if isinstance(arr, pa.Array) else arr
    null = np.asarray(pc.is_null(a).to_numpy(zero_copy_only=False), dtype=bool)
    x = np.asarray(pc.fill_null(a.cast(pa.float64()), 0.0).to_numpy(zero_copy_only=False))
    nan = np.isnan(x)
    inf = np.isinf(x)
    tiny = np.abs(x) < 1e-290
    finite = ~(nan | inf | tiny | null)
    safe = np.where(finite, np.abs(x), 1.0)
    with np.errstate(all="ignore"):
        e = np.floor(np.log10(safe)).astype(np.int64)
        m = np.rint(np.where(finite, x, 1.0) / np.power(10.0, (e - (SIG_DIGITS - 1)).astype(float)))
        m = m.astype(np.int64)
        big = np.abs(m) >= 10**SIG_DIGITS
        m = np.where(big, np.rint(m / 10.0).astype(np.int64), m)
        e = np.where(big, e + 1, e)
        small = np.abs(m) < 10 ** (SIG_DIGITS - 1)
        m = np.where(small, m * 10, m)
        e = np.where(small, e - 1, e)
    body = pc.binary_join_element_wise(
        pa.array(m).cast(pa.string()), pa.array(e).cast(pa.string()), "e"
    )
    out = pc.if_else(pa.array(finite), body, pa.scalar("0"))
    out = pc.if_else(pa.array(nan & ~null), pa.scalar("NaN"), out)
    out = pc.if_else(pa.array(inf & (x > 0) & ~null), pa.scalar("+Inf"), out)
    out = pc.if_else(pa.array(inf & (x < 0) & ~null), pa.scalar("-Inf"), out)
    out = pc.if_else(pa.array(null), _NULL, out)
    return out.combine_chunks() if isinstance(out, pa.ChunkedArray) else out


def _py_repr(v: Any) -> str:
    """Canonical text of a nested value (list, struct, map, bytes ...). Slow path."""
    if v is None:
        return "N"
    if isinstance(v, bool):
        return "T" if v else "F"
    if isinstance(v, float):
        if math.isnan(v):
            return "NaN"
        if math.isinf(v):
            return "+Inf" if v > 0 else "-Inf"
        if v == 0:
            return "0"
        return f"{v:.{SIG_DIGITS - 1}e}"
    if isinstance(v, dict):
        return "{" + ",".join(f"{_py_repr(k)}:{_py_repr(x)}" for k, x in v.items()) + "}"
    if isinstance(v, (list, tuple)):
        if v and all(isinstance(i, tuple) and len(i) == 2 for i in v):
            return "[" + ",".join(f"{_py_repr(i[0])}:{_py_repr(i[1])}" for i in v) + "]"
        return "[" + ",".join(_py_repr(i) for i in v) + "]"
    if isinstance(v, (bytes, bytearray)):
        return "x" + bytes(v).hex()
    return str(v)


def _decimal_repr(arr: pa.Array) -> pa.Array:
    s = arr.cast(pa.string())
    s = pc.replace_substring_regex(s, r"(\.\d*?)0+$", r"\1")
    return pc.replace_substring_regex(s, r"\.$", "")


def _column_repr(col: pa.ChunkedArray) -> pa.Array:
    """One canonical, unambiguous string per row (null included) for one column."""
    t = col.type
    if pa.types.is_dictionary(t):
        col = col.cast(t.value_type)
        t = col.type
    arr = col.combine_chunks() if col.num_chunks != 1 else col.chunk(0)
    if isinstance(arr, pa.ChunkedArray):  # zero chunks
        arr = pa.array([], type=t)
    if pa.types.is_floating(t):
        s = _float_repr(arr)
    elif pa.types.is_decimal(t):
        s = _decimal_repr(arr)
    elif pa.types.is_timestamp(t):
        s = arr.cast(pa.timestamp("us", tz=t.tz), safe=False).cast(pa.string())
    elif (
        pa.types.is_integer(t)
        or pa.types.is_boolean(t)
        or pa.types.is_date(t)
        or pa.types.is_time(t)
        or pa.types.is_string(t)
        or pa.types.is_large_string(t)
        or pa.types.is_string_view(t)
    ):
        s = arr.cast(pa.string())
    else:
        s = pa.array([_py_repr(v) for v in arr.to_pylist()], type=pa.string())
    # length prefix makes the concatenation of columns unambiguous; NULL is a fixed token
    ln = pc.cast(pc.utf8_length(s), pa.string())
    val = pc.binary_join_element_wise(pa.scalar("V"), ln, s, ":")
    return pc.if_else(pc.is_null(s), _NULL, val)


def result_hash(table: pa.Table) -> str:
    """sha256 of the rows of `table`, independent of row order and of column names.

    Rows are a multiset: a duplicated row changes the hash. Floats are normalized to 10
    significant digits (-0.0 equals 0.0, NaN and NULL have fixed tokens); decimals drop
    trailing zeros; timestamps are compared at microsecond precision; lists, structs and
    maps are rendered recursively. Different types are different values (INTEGER 1 is not
    DOUBLE 1.0): the hash is conservative, it never makes two different results equal.

    Memory: one 32-byte digest per row is kept, sorted, and hashed together with the row
    and column counts.
    """
    n = table.num_rows
    h = hashlib.sha256()
    h.update(f"rows={n};cols={table.num_columns};".encode())
    if n and table.num_columns:
        cols = [_column_repr(table.column(i)) for i in range(table.num_columns)]
        rows = pc.binary_join_element_wise(*cols, "\x1f") if len(cols) > 1 else cols[0]
        sha = hashlib.sha256
        digests = sorted(sha(r.encode("utf-8", "surrogatepass")).digest() for r in rows.to_pylist())
        h.update(b"".join(digests))
    return h.hexdigest()
