"""Tests for the deterministic rewrite rules (own SQL, on the mini dataset of conftest)."""

from __future__ import annotations

import math

import pytest

from sqlprove.candidates.base import STRATEGIES
from sqlprove.candidates.rules import generate_candidates
from sqlprove.datasets import describe_schema


@pytest.fixture
def schema(duck_con):
    return describe_schema(duck_con)


def rows(con, sql):
    out = con.execute(sql).fetchall()
    return sorted(out, key=lambda r: tuple(str(x) for x in r))


def same(a, b):
    if len(a) != len(b):
        return False
    for ra, rb in zip(a, b, strict=True):
        for x, y in zip(ra, rb, strict=True):
            if isinstance(x, float) and isinstance(y, float):
                if not math.isclose(x, y, rel_tol=1e-9):
                    return False
            elif x != y:
                return False
    return True


def cand(sql, schema, strategy, **kw):
    found = [c for c in generate_candidates(sql, schema, **kw) if c.strategy == strategy]
    return found[0] if found else None


# (strategy, sql that the rule must rewrite). Every candidate must return the same rows.
APPLIES = [
    (
        "explicit_projection",
        "WITH e AS (SELECT * FROM events) SELECT event_type, count(*) AS n FROM e "
        "GROUP BY event_type",
    ),
    (
        "explicit_projection",
        "SELECT sum(l.l_quantity) AS q FROM (SELECT * FROM lineitem) AS l "
        "WHERE l.l_discount > 0.03",
    ),
    ("partition_range", "SELECT count(*) AS n FROM events WHERE year(dt) = 2024 AND month(dt) = 2"),
    ("partition_range", "SELECT count(*) AS n FROM events WHERE year(dt) >= 2024"),
    ("partition_range", "SELECT count(*) AS n FROM events WHERE strftime(dt, '%Y-%m') = '2024-02'"),
    (
        "partition_range",
        "SELECT count(*) AS n FROM events WHERE date_trunc('month', dt) = DATE '2024-02-01'",
    ),
    (
        "partition_range",
        "SELECT count(*) AS n FROM events WHERE CAST(dt AS VARCHAR) LIKE '2024-02%'",
    ),
    (
        "partition_range",
        "SELECT count(*) AS n FROM events WHERE CAST(dt AS VARCHAR) = '2024-02-10'",
    ),
    (
        "partition_range",
        "SELECT count(*) AS n FROM lineitem WHERE l_ship_year * 100 + l_ship_month "
        "BETWEEN 199503 AND 199506",
    ),
    (
        "partition_range",
        "SELECT count(*) AS n FROM lineitem WHERE CAST(l_ship_year AS VARCHAR) || '-' || "
        "lpad(CAST(l_ship_month AS VARCHAR), 2, '0') BETWEEN '1995-03' AND '1995-06'",
    ),
    (
        "partition_range",
        "SELECT count(*) AS n FROM orders WHERE CAST(o_order_year AS VARCHAR) IN ('1993', '1995')",
    ),
    (
        "derive_partition_filter",
        "SELECT count(*) AS n FROM events WHERE event_ts >= TIMESTAMP '2024-01-10 06:00:00' "
        "AND event_ts < TIMESTAMP '2024-01-12 00:00:00'",
    ),
    (
        "derive_partition_filter",
        "SELECT count(*) AS n FROM events WHERE event_ts BETWEEN TIMESTAMP '2024-01-10 00:00:00' "
        "AND TIMESTAMP '2024-01-11 23:59:59'",
    ),
    (
        "derive_partition_filter",
        "SELECT count(*) AS n FROM lineitem WHERE l_shipdate >= DATE '1995-03-01' "
        "AND l_shipdate < DATE '1995-06-01'",
    ),
    (
        "derive_partition_filter",
        "SELECT count(*) AS n FROM lineitem WHERE l_shipdate > DATE '1995-03-31' "
        "AND l_shipdate <= DATE '1996-02-15'",
    ),
    (
        "derive_partition_filter",
        "SELECT count(*) AS n FROM orders WHERE o_orderdate >= DATE '1994-01-01' "
        "AND o_orderdate < DATE '1995-01-01'",
    ),
    (
        "filter_pushdown",
        "SELECT * FROM (SELECT dt, event_type, count(*) AS n FROM events GROUP BY dt, event_type) "
        "AS d WHERE dt = DATE '2024-01-05'",
    ),
    (
        "filter_pushdown",
        "SELECT * FROM (SELECT dt, event_type, count(*) AS n FROM events "
        "GROUP BY ROLLUP (dt, event_type)) AS r WHERE dt = DATE '2024-01-05'",
    ),
    (
        "filter_pushdown",
        "SELECT * FROM (SELECT dt, event_id, sum(amount) OVER (PARTITION BY dt ORDER BY event_id) "
        "AS run FROM events) AS w WHERE dt = DATE '2024-01-05' AND event_id > 500000",
    ),
    (
        "filter_pushdown",
        "WITH d AS (SELECT dt, count(*) AS n FROM events GROUP BY dt) "
        "SELECT a.dt, a.n, b.n AS prev FROM d AS a JOIN d AS b ON a.dt = b.dt + 1 "
        "WHERE a.dt = DATE '2024-01-10'",
    ),
    (
        "decorrelate_subquery",
        "SELECT count(*) AS n FROM orders AS o WHERE o.o_totalprice > "
        "(SELECT avg(o2.o_totalprice) FROM orders AS o2 WHERE o2.o_custkey = o.o_custkey)",
    ),
    (
        "decorrelate_subquery",
        "SELECT c.c_custkey, (SELECT count(*) FROM orders AS o WHERE o.o_custkey = c.c_custkey) "
        "AS n FROM customer AS c",
    ),
    (
        "decorrelate_subquery",
        "SELECT count(*) AS n FROM customer AS c WHERE EXISTS "
        "(SELECT 1 FROM orders AS o WHERE o.o_custkey = c.c_custkey AND o.o_totalprice > 3000)",
    ),
    (
        "remove_redundant_distinct",
        "SELECT DISTINCT event_type, count(*) AS n FROM events GROUP BY event_type",
    ),
    (
        "remove_redundant_distinct",
        "SELECT DISTINCT a, b FROM "
        "(SELECT DISTINCT p_size AS a, p_partkey % 3 AS b FROM part) AS t",
    ),
    (
        "remove_redundant_order_by",
        "SELECT sum(c) AS t FROM (SELECT event_type, count(*) AS c FROM events "
        "GROUP BY event_type ORDER BY event_type) AS s",
    ),
    (
        "consolidate_scans",
        "SELECT (SELECT count(*) FROM events WHERE event_type = 'buy' AND dt >= DATE '2024-01-10') "
        "AS buys, (SELECT sum(amount) FROM events WHERE event_type = 'view' "
        "AND dt >= DATE '2024-01-10') AS views_amount, (SELECT count(*) FROM events) AS total",
    ),
    (
        "consolidate_scans",
        "SELECT * FROM (SELECT 'R' AS f, count(*) AS n, sum(l_quantity) AS q FROM lineitem "
        "WHERE l_returnflag = 'R' UNION ALL SELECT 'Z', count(*), sum(l_quantity) FROM lineitem "
        "WHERE l_returnflag = 'Z' UNION ALL SELECT 'A', count(*), sum(l_quantity) FROM lineitem "
        "WHERE l_returnflag = 'A') AS u",
    ),
    ("use_compacted_table", "SELECT event_type, count(*) AS n FROM events GROUP BY event_type"),
    (
        "use_compacted_table",
        "SELECT e.event_type, count(*) AS n FROM events AS e WHERE e.dt = DATE '2024-01-03' "
        "GROUP BY e.event_type",
    ),
    (
        "remove_cast_in_predicate",
        "SELECT count(*) AS n FROM events WHERE CAST(event_id AS VARCHAR) = '100003'",
    ),
    (
        "remove_cast_in_predicate",
        "SELECT count(*) AS n FROM lineitem WHERE CAST(l_shipdate AS VARCHAR) >= '1995-06-01' "
        "AND CAST(l_shipdate AS VARCHAR) < '1995-07-01'",
    ),
]

# (strategy, sql where the rule must NOT apply)
NOT_APPLIES = [
    ("explicit_projection", "SELECT * FROM events WHERE dt = DATE '2024-01-05'"),
    ("explicit_projection", "SELECT * FROM (SELECT * FROM events) AS e"),
    ("partition_range", "SELECT count(*) AS n FROM events WHERE year(event_ts) = 2024"),
    ("partition_range", "SELECT count(*) AS n FROM events WHERE month(dt) = 2"),
    ("partition_range", "SELECT count(*) AS n FROM events WHERE dt = DATE '2024-02-01'"),
    ("derive_partition_filter", "SELECT count(*) AS n FROM events WHERE event_type = 'buy'"),
    (
        "derive_partition_filter",
        "SELECT count(*) AS n FROM events WHERE dt = DATE '2024-01-03' "
        "AND event_ts >= TIMESTAMP '2024-01-03 01:00:00'",
    ),
    (
        "filter_pushdown",
        "SELECT * FROM (SELECT event_type, count(*) AS n FROM events GROUP BY event_type) AS d "
        "WHERE n > 10",
    ),
    (
        "filter_pushdown",
        "SELECT * FROM (SELECT dt, event_id, sum(amount) OVER (PARTITION BY dt) AS s FROM events) "
        "AS w WHERE event_id > 500000",
    ),
    (
        "filter_pushdown",
        "SELECT * FROM (SELECT dt, event_type, count(*) AS n FROM events "
        "GROUP BY ROLLUP (dt, event_type)) AS r WHERE dt IS NULL",
    ),
    (
        "decorrelate_subquery",
        "SELECT count(*) AS n FROM orders "
        "WHERE o_totalprice > (SELECT avg(o_totalprice) FROM orders)",
    ),
    (
        "decorrelate_subquery",
        "SELECT count(*) AS n FROM customer AS c WHERE NOT EXISTS "
        "(SELECT 1 FROM orders AS o WHERE o.o_custkey = c.c_custkey)",
    ),
    ("remove_redundant_distinct", "SELECT DISTINCT event_type FROM events"),
    ("remove_redundant_distinct", "SELECT DISTINCT o_custkey, o_totalprice FROM orders"),
    ("remove_redundant_order_by", "SELECT event_type FROM events ORDER BY event_type"),
    (
        "remove_redundant_order_by",
        "SELECT * FROM (SELECT event_id FROM events ORDER BY event_id LIMIT 5) AS t",
    ),
    (
        "consolidate_scans",
        "SELECT (SELECT count(*) FROM events) AS a, (SELECT count(*) FROM orders) AS b",
    ),
    ("consolidate_scans", "SELECT count(*) AS n FROM events"),
    ("use_compacted_table", "SELECT count(*) AS n FROM customer"),
    (
        "remove_cast_in_predicate",
        "SELECT count(*) AS n FROM events WHERE CAST(event_id AS VARCHAR) = '0100003'",
    ),
    (
        "remove_cast_in_predicate",
        "SELECT count(*) AS n FROM lineitem WHERE CAST(l_shipdate AS VARCHAR) >= '1995-06'",
    ),
    ("approx_count_distinct", "SELECT count(*) AS n FROM events"),
]


@pytest.mark.parametrize(("strategy", "sql"), APPLIES)
def test_rule_applies_and_keeps_result(duck_con, schema, strategy, sql):
    c = cand(sql, schema, strategy)
    assert c is not None, f"{strategy} did not apply to: {sql}"
    assert c.source == "rule" and c.strategy in STRATEGIES and c.rationale
    assert c.sql != sql
    assert same(rows(duck_con, sql), rows(duck_con, c.sql)), c.sql


@pytest.mark.parametrize(("strategy", "sql"), NOT_APPLIES)
def test_rule_does_not_apply(schema, strategy, sql):
    assert cand(sql, schema, strategy, allow_approximate=True) is None


def test_partition_range_prunes_to_range(schema):
    c = cand(
        "SELECT count(*) FROM events WHERE year(dt) = 2024 AND month(dt) = 2",
        schema,
        "partition_range",
    )
    assert "YEAR(" not in c.sql.upper() and "MONTH(" not in c.sql.upper()
    assert (
        "dt >= CAST('2024-02-01' AS DATE)" in c.sql and "dt < CAST('2024-03-01' AS DATE)" in c.sql
    )


def test_derive_keeps_original_filter_and_bounds(schema):
    c = cand(
        "SELECT count(*) FROM events WHERE event_ts < TIMESTAMP '2024-01-12 00:00:00' "
        "AND event_ts >= TIMESTAMP '2024-01-10 00:00:00'",
        schema,
        "derive_partition_filter",
    )
    assert "event_ts <" in c.sql and "dt <= CAST('2024-01-11' AS DATE)" in c.sql


def test_rollup_pushdown_keeps_outer_filter(duck_con, schema):
    sql = (
        "SELECT * FROM (SELECT dt, event_type, count(*) AS n FROM events "
        "GROUP BY ROLLUP (dt, event_type)) AS r WHERE dt = DATE '2024-01-05'"
    )
    c = cand(sql, schema, "filter_pushdown")
    assert c.sql.count("2024-01-05") == 2
    # the grand-total row (NULL, NULL) must not appear
    assert all(r[0] is not None for r in duck_con.execute(c.sql).fetchall())


def test_approximate_only_when_allowed(duck_con, schema):
    sql = "SELECT event_type, count(DISTINCT user_id) AS u FROM events GROUP BY event_type"
    assert cand(sql, schema, "approx_count_distinct") is None
    c = cand(sql, schema, "approx_count_distinct", allow_approximate=True)
    assert c is not None and "APPROX_COUNT_DISTINCT" in c.sql
    exact = dict(duck_con.execute(sql).fetchall())
    approx = dict(duck_con.execute(c.sql).fetchall())
    assert all(abs(approx[k] - v) <= 0.1 * v for k, v in exact.items())


def test_compacted_table_reads_the_variant(duck_con, schema):
    c = cand(
        "SELECT count(*) AS n FROM events WHERE events.dt = DATE '2024-01-03'",
        schema,
        "use_compacted_table",
    )
    assert "events_compact AS events" in c.sql
    assert same(
        rows(duck_con, "SELECT count(*) AS n FROM events WHERE dt = DATE '2024-01-03'"),
        rows(duck_con, c.sql),
    )


def test_chained_candidate(duck_con, schema):
    sql = (
        "SELECT event_type, count(*) AS n FROM events WHERE year(dt) = 2024 AND month(dt) = 1 "
        "GROUP BY event_type"
    )
    cs = generate_candidates(sql, schema)
    chain = [c for c in cs if "encadeadas" in c.rationale]
    assert len(chain) == 1
    assert "events_compact" in chain[0].sql and "YEAR(" not in chain[0].sql.upper()
    assert chain[0].strategy in STRATEGIES
    assert same(rows(duck_con, sql), rows(duck_con, chain[0].sql))


def test_candidates_are_distinct_and_valid(schema):
    cs = generate_candidates("SELECT count(*) AS n FROM events WHERE year(dt) = 2024", schema)
    assert len({c.sql for c in cs}) == len(cs)
    assert all(c.source == "rule" and c.strategy in STRATEGIES for c in cs)


def test_no_rule_and_invalid_sql():
    assert generate_candidates("SELECT 1 AS x") == []
    assert generate_candidates("SELEKT nonsense (") == []


def test_input_is_not_mutated(schema):
    sql = (
        "SELECT * FROM (SELECT dt, count(*) AS n FROM events GROUP BY dt) AS d "
        "WHERE dt = DATE '2024-01-05'"
    )
    first = [c.sql for c in generate_candidates(sql, schema)]
    assert first == [c.sql for c in generate_candidates(sql, schema)]
