"""report.html on hand-built results (no DuckDB)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from sqlprove.html_report import format_query_html, render_html, write_html_report
from sqlprove.report import format_fraction, format_query_result, render_report
from test_report import _cand, _query, _result, _with_improved


@pytest.mark.parametrize(("n", "met"), [(37, False), (41, False), (42, True)])
def test_numbers_match_markdown(n: int, met: bool) -> None:
    r = _with_improved(n, 59)
    page, md = render_html(r), render_report(r)
    frac = format_fraction(n, 59)
    assert frac in md and frac in page
    assert ("atingida" if met else "não atingida") in page
    assert f"meta de 70%: {'atingida' if met else 'não atingida'}" in md
    # the overall medians are the "Geral" row of the markdown table
    geral = next(line for line in md.splitlines() if line.startswith("| Geral | 59"))
    cells = [c.strip() for c in geral.strip("|").split("|")]
    assert f'<div class="n ">{cells[2]}</div>' in page  # bytes median
    assert f'<div class="n ">{cells[4]}</div>' in page  # time median


def test_file_written_and_offline(tmp_path: Path) -> None:
    out = tmp_path / "new"
    path = write_html_report(_with_improved(2, 3), out)
    assert path == out / "report.html"
    text = path.read_text(encoding="utf-8")
    assert text.startswith("<!DOCTYPE html>")
    assert not re.search(r"""(src|href)\s*=\s*["']?\s*https?:""", text, re.I)
    assert "<script" not in text.lower()
    assert "<link" not in text.lower()
    assert "@import" not in text


def test_title_has_scale_and_date() -> None:
    page = render_html(_with_improved(1, 2))
    assert "escala do dataset 0,01, rodada de 2026-11-30" in page


def test_sql_and_ids_are_escaped() -> None:
    c = _cand()
    c.sql = "SELECT '<script>alert(1)</script>' AS x"
    c.rationale = "<b>x</b>"
    q = _query(
        "q<img src=x>", cands=[c, _cand(valid=False, kind="error", reason="<script>r</script>")]
    )
    page = render_html(_result([q]))
    assert "<script" not in page.lower()
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page
    assert "q&lt;img src=x&gt;" in page
    assert "&lt;script&gt;r&lt;/script&gt;" in page
    one = format_query_html(q)
    assert "<script" not in one.lower()
    assert "&lt;b&gt;x&lt;/b&gt;" in one


def test_non_equivalent_candidate_is_never_recommended() -> None:
    bad = _cand(valid=False, kind="different_result", reason="x", b=123)
    bad.improved = True
    qr = _query("q", cands=[bad])
    qr.best_index, qr.best_strategy, qr.improved = 0, bad.strategy, True
    page = render_html(_result([qr]))
    assert "<details>" not in page
    assert "SELECT" not in page.split("<h2>Por query</h2>")[1].split("<h2>Candidatas")[0]
    assert "<td>nenhuma</td>" in page
    assert "0/1 (0,0%)" in page
    one = format_query_html(qr)
    assert "<pre>" not in one
    assert "nenhuma candidata válida" in one


def test_recommended_row_has_sql_in_details_and_compacted_mark() -> None:
    page = render_html(_result([_query("q", cands=[_cand(compacted=True)])]))
    assert "<details><summary>ver SQL</summary><pre>" in page
    assert "<td>sim</td>" in page
    assert "partition_range" in page


def test_zero_queries_does_not_break() -> None:
    page = render_html(_result([]))
    assert "0/0 (n/d)" in page
    assert "não atingida" in page
    assert "Nenhuma candidata descartada." in page


def test_zero_improved() -> None:
    page = render_html(_with_improved(0, 3))
    assert "0/3 (0,0%)" in page


def test_analyze_html_matches_markdown_decision() -> None:
    qr = _query("q", cands=[_cand()])
    one = format_query_html(qr)
    assert "50,0%" in one and "50,0%" in format_query_result(qr)
    assert format_query_result(qr, "html") == one
