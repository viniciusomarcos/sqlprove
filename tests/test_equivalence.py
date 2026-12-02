"""Tests of the equivalence validator (compare and has_deterministic_order)."""

from __future__ import annotations

import math

import duckdb
import pyarrow as pa
import pytest

from sqlprove.backends.results import result_hash
from sqlprove.equivalence import compare, has_deterministic_order
from sqlprove.metrics import RunResult


def run(data: dict, *, table: bool = True, **kw) -> RunResult:
    t = pa.table(data)
    return RunResult(
        sql="select 1",
        ok=True,
        row_count=t.num_rows,
        columns=t.column_names,
        dtypes=[str(x) for x in t.schema.types],
        result_hash=result_hash(t),
        table=t if table else None,
        **kw,
    )


def test_identical():
    r = compare(run({"a": [1, 2]}), run({"a": [1, 2]}), ordered=True)
    assert r.equivalent and r.kind == "equivalent"


def test_order_differs():
    a, b = run({"a": [1, 2, 3]}), run({"a": [3, 1, 2]})
    assert compare(a, b, ordered=False).equivalent
    r = compare(a, b, ordered=True)
    assert r.kind == "different_result" and "linha 1" in r.reason


def test_duplicate_row_counts():
    a = run({"a": [1, 1, 2]})
    b = run({"a": [1, 2, 2]})
    assert compare(a, b, ordered=False).kind == "different_result"


def test_float_noise_within_and_outside_rel_tol():
    a = run({"k": ["x", "y"], "v": [1.0, 2.0]})
    assert compare(
        a, run({"k": ["y", "x"], "v": [2.0 * (1 + 1e-12), 1.0]}), ordered=False
    ).equivalent
    r = compare(a, run({"k": ["x", "y"], "v": [1.0, 2.0 * (1 + 1e-6)]}), ordered=False)
    assert r.kind == "different_result" and "'v'" in r.reason
    assert compare(
        a, run({"k": ["x", "y"], "v": [1.0, 2.0001]}), ordered=False, rel_tol=1e-3
    ).equivalent


def test_noise_around_zero_uses_abs_tol():
    assert compare(run({"v": [0.0]}), run({"v": [1e-15]}), ordered=True).equivalent
    assert not compare(run({"v": [0.0]}), run({"v": [1e-9]}), ordered=True).equivalent


def test_integer_vs_double_and_decimal():
    import decimal

    a = run({"v": pa.array([1, 2], pa.int64())})
    assert compare(a, run({"v": pa.array([2.0, 1.0], pa.float64())}), ordered=False).equivalent
    dec = pa.array([decimal.Decimal("1.00"), decimal.Decimal("2.00")], pa.decimal128(10, 2))
    assert compare(a, run({"v": dec}), ordered=True).equivalent
    assert not compare(a, run({"v": pa.array([1.0, 2.5])}), ordered=True).equivalent


def test_numeric_vs_string_column_differs():
    r = compare(run({"v": [1]}), run({"v": ["1"]}), ordered=True)
    assert r.kind == "different_result" and "tipo" in r.reason


def test_approximate_within_and_outside_tolerance():
    a = run({"n": [1000.0]})
    b = run({"n": [1030.0]})
    assert not compare(a, b, ordered=True).equivalent
    assert compare(a, b, ordered=True, approximate=True, tolerance=0.05).equivalent
    assert not compare(a, b, ordered=True, approximate=True, tolerance=0.01).equivalent
    # non-numeric cells must still be equal
    s = compare(
        run({"s": ["a"], "n": [1.0]}),
        run({"s": ["b"], "n": [1.0]}),
        ordered=True,
        approximate=True,
        tolerance=0.5,
    )
    assert s.kind == "different_result"


def test_null_and_nan():
    assert compare(run({"v": [None, 1.0]}), run({"v": [1.0, None]}), ordered=False).equivalent
    assert not compare(run({"v": [None]}), run({"v": [0.0]}), ordered=True).equivalent
    assert not compare(run({"v": [None]}), run({"v": [math.nan]}), ordered=True).equivalent
    nan = float("nan")
    assert compare(run({"v": [nan, 1.0]}), run({"v": [1.0, nan]}), ordered=False).equivalent
    assert not compare(run({"v": [nan]}), run({"v": [1.0]}), ordered=True).equivalent
    assert compare(run({"s": [None, "a"]}), run({"s": ["a", None]}), ordered=False).equivalent


def test_columns_differ():
    assert compare(run({"a": [1]}), run({"A": [1]}), ordered=True).equivalent
    r = compare(run({"a": [1]}), run({"b": [1]}), ordered=True)
    assert r.kind == "different_result" and "nome" in r.reason
    r = compare(run({"a": [1]}), run({"a": [1], "b": [2]}), ordered=True)
    assert r.kind == "different_result" and "colunas" in r.reason


def test_row_count_differs():
    r = compare(run({"a": [1, 2]}), run({"a": [1]}), ordered=False)
    assert r.kind == "different_result" and "row_count" in r.reason


def test_timeout_and_errors():
    ok = run({"a": [1]})
    to = RunResult(sql="x", ok=False, timed_out=True)
    err = RunResult(sql="x", ok=False, error="BinderException: boom")
    assert compare(ok, to, ordered=False).kind == "timeout"
    assert compare(to, ok, ordered=False).kind == "timeout"
    r = compare(err, ok, ordered=False)
    assert r.kind == "execution_error" and "original" in r.reason
    r = compare(ok, err, ordered=False)
    assert r.kind == "execution_error" and "candidata" in r.reason and "boom" in r.reason
    assert compare(err, to, ordered=False).kind == "timeout"


def test_without_table_hash_decides():
    a = run(
        {"a": [1, 2]},
    ).model_copy(update={"table": None})
    same = run({"a": [2, 1]}).model_copy(update={"table": None})
    other = run({"a": [1, 3]}).model_copy(update={"table": None})
    assert compare(a, same, ordered=False).equivalent
    assert compare(a, other, ordered=False).kind == "different_result"
    r = compare(a, same, ordered=True)
    assert r.kind == "unverifiable" and r.reason == "ordem não verificável"
    # table on one side only is also unverifiable for ordered
    assert compare(a, run({"a": [1, 2]}), ordered=True).kind == "unverifiable"
    # hash has no tolerance
    noisy = run({"a": [1.0]}).model_copy(update={"table": None})
    noisy2 = run({"a": [1.0 + 1e-6]}).model_copy(update={"table": None})
    assert compare(noisy, noisy2, ordered=False, approximate=True, tolerance=0.1).kind == (
        "different_result"
    )


def test_unordered_noisy_float_ties_sorted_by_other_columns():
    a = run({"k": ["a", "a"], "x": [1.0, 1.0 + 1e-13], "y": [1, 2]})
    b = run({"k": ["a", "a"], "x": [1.0 + 1e-13, 1.0], "y": [2, 1]})
    assert compare(a, b, ordered=False).equivalent


def test_with_duckdb_results(duck_con):
    def r(sql: str) -> RunResult:
        t = duck_con.sql(sql).to_arrow_table()
        return RunResult(
            sql=sql,
            ok=True,
            row_count=t.num_rows,
            columns=t.column_names,
            result_hash=result_hash(t),
            table=t,
        )

    a = r("select i, i * 0.5 as v from range(5) t(i)")
    b = r("select i, i / 2 as v from range(5) t(i) order by i desc")
    assert compare(a, b, ordered=False).equivalent
    assert compare(a, b, ordered=True).kind == "different_result"


@pytest.fixture
def duck_con():
    return duckdb.connect()


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("select a, b from t order by a, b", True),
        ("select a, b from t order by b desc, a nulls last", True),
        ("select a, b from t order by a", False),
        ("select a, b from t", False),
        ("select * from t order by a", False),
        ("select a, b from t order by 1, 2", True),
        ("select a, b from t order by 1", False),
        ("select a, b from t order by 3", False),
        ("select a as x, b as y from t order by y, x", True),
        ("select a as x, b from t order by x", False),
        ("select t.a, t.b from t order by t.a, t.b", True),
        ("select t.a, b from t order by a, b", True),
        ("select a, count(*) c from t group by a order by a", True),
        ("select a, count(*) c from t group by 1 order by 1", True),
        ("select a, b, count(*) c from t group by a, b order by a", False),
        ("select a, sum(x) s from t group by a order by s", False),
        ("select a, sum(x) s from t group by rollup(a) order by a", False),
        ("select a, b from t union all select a, b from u order by 1, 2", True),
        ("select a, b from t union select c, d from u order by a", False),
        ("select a, b from t intersect select a, b from u order by 1, 2", True),
        ("select a from (select a, b from t order by a, b) s", False),
        ("with c as (select a from t order by a) select a, b from c", False),
        ("with c as (select a, b from t) select a, b from c order by a, b", True),
        ("(select a from t order by a)", True),
        ("select a from t order by a limit 3", True),
        ("select a from t where a in (select a from u order by a)", False),
        ("select a from t order by random()", False),
        ("selec a from", False),
        ("", False),
    ],
)
def test_has_deterministic_order(sql, expected):
    assert has_deterministic_order(sql) is expected
