"""Catalog in queries/: shape of the manifest and every query runs on generated data."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

import duckdb
import pytest

from sqlprove.catalog import CATEGORIES, QuerySpec, load_catalog
from sqlprove.datagen import generate
from sqlprove.datasets import create_views

QUERIES = Path(__file__).resolve().parent.parent / "queries"


@pytest.fixture(scope="session")
def catalog() -> list[QuerySpec]:
    return load_catalog(QUERIES)


@pytest.fixture(scope="session")
def catalog_data(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("catalog_data")
    generate(0.001, out, seed=42)
    return out


def test_catalog_size_and_categories(catalog: list[QuerySpec]) -> None:
    assert len(catalog) >= 50
    counts = Counter(q.category for q in catalog)
    assert set(counts) == set(CATEGORIES)
    assert all(counts[c] >= 3 for c in CATEGORIES), counts


def test_approximate_queries_have_tolerance(catalog: list[QuerySpec]) -> None:
    approx = [q for q in catalog if q.approximate]
    assert len(approx) >= 3
    assert all(q.tolerance and 0 < q.tolerance < 1 for q in approx)
    assert {q.category for q in approx} == {"count_distinct_heavy"}


def test_every_sql_file_is_in_manifest_and_vice_versa(catalog: list[QuerySpec]) -> None:
    assert {p.stem for p in QUERIES.glob("*.sql")} == {q.id for q in catalog}


def test_tables_field_matches_sql(catalog: list[QuerySpec]) -> None:
    for q in catalog:
        for t in q.tables:
            assert t in q.sql, f"{q.id}: {t} not used in SQL"


def test_every_query_runs(catalog: list[QuerySpec], catalog_data: Path) -> None:
    con = duckdb.connect()
    con.execute("SET memory_limit='512MB'; SET threads=2")
    create_views(con, catalog_data)
    for q in catalog:
        try:
            rows = con.execute(q.sql).fetchall()
        except Exception as exc:  # report which query failed
            pytest.fail(f"{q.id}: {exc}")
        assert len(rows) < 200_000, q.id
    con.close()
