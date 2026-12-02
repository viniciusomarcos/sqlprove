"""Report and one-query formatter on hand-built results (no DuckDB)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sqlprove.benchmark import (
    BenchmarkMeta,
    BenchmarkResult,
    CandidateResult,
    Metrics,
    QueryResult,
    _summarize,
)
from sqlprove.metrics import Improvement
from sqlprove.report import (
    format_fraction,
    format_query_result,
    goal_met,
    render_report,
    write_reports,
)


def _m(b: int = 1000, t: float = 1.0) -> Metrics:
    return Metrics(
        ok=True,
        bytes_estimated=b,
        rows_scanned=10 * b,
        row_count=5,
        wall_time_s=t,
        wall_times_s=[t],
        files_scanned=1,
    )


def _cand(
    b: int = 500,
    t: float = 0.5,
    *,
    valid: bool = True,
    improved: bool = True,
    compacted: bool = False,
    kind: str = "equivalent",
    reason: str | None = None,
    strategy: str = "partition_range",
) -> CandidateResult:
    imp = Improvement(io_improved=improved, time_improved=False, improved=improved)
    return CandidateResult(
        strategy=strategy,
        source="rule",
        rationale="porque sim",
        sql=f"SELECT {b} FROM t",
        equivalence_kind=kind if not valid else "equivalent",
        equivalence_reason=reason,
        metrics=_m(b, t),
        improvement=imp if valid else None,
        valid=valid,
        improved=valid and improved,
        uses_compacted=compacted,
    )


def _query(qid: str, cat: str = "a", cands: list[CandidateResult] | None = None) -> QueryResult:
    cands = cands or []
    qr = QueryResult(id=qid, category=cat, sql="SELECT 1", original=_m(), candidates=cands)
    for i, c in enumerate(cands):
        if c.valid and c.improved:
            qr.best_index, qr.best_strategy = i, c.strategy
            qr.improved = qr.io_improved = True
            qr.bytes_reduction_pct = 50.0
            qr.time_reduction_pct = 50.0
            qr.uses_compacted = c.uses_compacted
            break
    return qr


def _result(queries: list[QueryResult], scale: float | None = 0.01) -> BenchmarkResult:
    meta = BenchmarkMeta(
        sqlprove_version="9.9",
        duckdb_version="8.8",
        backend_params={"memory_limit": "512MB", "repeat": 3, "warmup": 1},
        scale=scale,
        seed=42,
        provider=None,
        started_at="2026-11-30T10:00:00+00:00",
        finished_at="2026-11-30T10:01:00+00:00",
        python_version="3.11.0",
        platform="x",
        queries_dir="q",
        data_dir="d",
    )
    return BenchmarkResult(meta=meta, summary=_summarize(queries), queries=queries)


def _with_improved(n: int, total: int) -> BenchmarkResult:
    qs = [_query(f"q{i}", cands=[_cand()] if i < n else []) for i in range(total)]
    return _result(qs)


# ---- fraction and goal ----------------------------------------------------------------------
@pytest.mark.parametrize(
    ("n", "total", "text", "met"),
    [
        (37, 59, "37/59 (62,7%)", False),
        (41, 59, "41/59 (69,4%)", False),
        (42, 59, "42/59 (71,1%)", True),
        (7, 10, "7/10 (70,0%)", True),
        (2, 3, "2/3 (66,6%)", False),  # 66,666... truncated, not 66,7
        (0, 5, "0/5 (0,0%)", False),
        (0, 0, "0/0 (n/d)", False),
    ],
)
def test_fraction_and_goal(n: int, total: int, text: str, met: bool) -> None:
    assert format_fraction(n, total) == text
    assert goal_met(n, total) is met


@pytest.mark.parametrize(("n", "pct", "met"), [(37, "62,7%", False), (41, "69,4%", False)])
def test_report_not_reached(n: int, pct: str, met: bool) -> None:
    md = render_report(_with_improved(n, 59))
    assert f"{n}/59 ({pct})" in md
    assert "meta de 70%: não atingida" in md


def test_report_reached_at_42() -> None:
    md = render_report(_with_improved(42, 59))
    assert "42/59 (71,1%)" in md
    assert "meta de 70%: atingida" in md


def test_report_first_line_has_scale_and_date() -> None:
    first = render_report(_with_improved(1, 2)).splitlines()[0]
    assert "0,01" in first
    assert "2026-11-30" in first
    assert "desconhecida" in render_report(_result([], scale=None)).splitlines()[0]


def test_report_zero_improved_and_empty() -> None:
    md = render_report(_with_improved(0, 3))
    assert "0/3 (0,0%)" in md
    assert "não atingida" in md
    assert "Sem melhoria: 3" in md
    empty = render_report(_result([]))
    assert "0/0 (n/d)" in empty
    assert "não atingida" in empty


# ---- counts ---------------------------------------------------------------------------------
def test_io_time_and_without_compacted_counts() -> None:
    io = _query("io", cands=[_cand()])
    comp = _query("comp", cands=[_cand(compacted=True)])
    t_only = _query("tm", cands=[_cand()])
    t_only.io_improved, t_only.time_improved = False, True
    md = render_report(_result([io, comp, t_only, _query("none")]))
    assert "Por I/O (bytes estimados): 2/4 (50,0%)" in md
    assert "Por tempo: 1/4 (25,0%)" in md
    assert "sem a tabela compactada" in md
    assert "vence): 2/4 (50,0%)" in md
    assert "Queries melhoradas: **3/4 (75,0%)**" in md


def test_counts_ignore_a_recommended_candidate_that_is_not_valid() -> None:
    bad = _query("bad", cands=[_cand(valid=False, kind="different_result", reason="x")])
    bad.best_index, bad.improved, bad.io_improved = 0, True, True
    md = render_report(_result([bad]))
    assert "0/1 (0,0%)" in md


# ---- medians and means ----------------------------------------------------------------------
def test_median_and_mean_count_zeros_and_improved_only_view() -> None:
    qs = [
        _query("a1", "a", [_cand()]),
        _query("a2", "a", [_cand()]),
        _query("a3", "a"),
        _query("b1", "b"),
    ]
    qs[0].bytes_reduction_pct = 40.0
    qs[1].bytes_reduction_pct = 21.0
    md = render_report(_result(qs))
    all_view, improved_view = md.split("### Só sobre as melhoradas")
    # all queries: values 40, 21, 0, 0 -> median 10,5, mean 15,2 (15,25 truncated)
    assert "| Geral | 4 | 10,5% | 15,2% |" in all_view
    # improved only: 40 and 21 -> median 30,5, mean 30,5
    assert "| Geral | 2 | 30,5% | 30,5% |" in improved_view
    # category with no improved query
    assert "| b | 0 | - | - | - | - |" in improved_view
    assert "| b | 1 | 0,0% | 0,0% | 0,0% | 0,0% |" in all_view


def test_mean_is_truncated_never_rounded_up() -> None:
    qs = [_query("q1", cands=[_cand()]), _query("q2"), _query("q3")]
    qs[0].bytes_reduction_pct = 100.0  # mean 33,33...
    qs[0].time_reduction_pct = 50.0  # mean 16,66...
    md = render_report(_result(qs))
    assert "| Geral | 3 | 0,0% | 33,3% | 0,0% | 16,6% |" in md


# ---- tables ---------------------------------------------------------------------------------
def test_per_query_table_and_discarded_list() -> None:
    q1 = _query(
        "q1",
        cands=[
            _cand(valid=False, kind="different_result", reason="hashes diferentes"),
            _cand(valid=False, kind="error", reason="Binder | erro", strategy="s2"),
            _cand(valid=False, kind="error", reason="timeout de 1s", strategy="s3"),
            _cand(compacted=True),
        ],
    )
    q2 = _query("q2", cands=[_cand(valid=False, kind="different_result", reason="r2")])
    md = render_report(_result([q1, q2, _query("q3")]))
    assert (
        "| q1 | a | partition_range | 1.000 | 500 | 50,0% | 1,000 s | 0,500 s | 50,0% | sim |" in md
    )
    assert "| q2 | a | nenhuma | 1.000 | - | - | 1,000 s | - | - | |" in md
    assert "Sem candidata válida: 2 (q2, q3)" in md
    assert "| q1 | partition_range (#0, rule) | different_result | hashes diferentes |" in md
    assert "| q1 | s2 (#1, rule) | error | Binder \\| erro |" in md
    assert "| q1 | s3 (#2, rule) | error | timeout de 1s |" in md
    assert "| q2 | partition_range (#0, rule) | different_result | r2 |" in md


def test_discarded_same_strategy_is_told_apart_by_index() -> None:
    q = _query("q", cands=[_cand(valid=False, kind="error"), _cand(valid=False, kind="error")])
    md = render_report(_result([q]))
    assert "partition_range (#0, rule)" in md and "partition_range (#1, rule)" in md


def test_environment_section() -> None:
    md = render_report(_with_improved(1, 1))
    for text in (
        "DuckDB: 8.8",
        "sqlprove: 9.9",
        "Python: 3.11.0",
        "repeat: 3, warmup: 1",
        "seed: 42",
    ):
        assert text in md
    assert "memory_limit" in md
    assert "nenhum (só regras)" in md


def test_write_reports_files(tmp_path: Path) -> None:
    out = tmp_path / "new" / "reports"
    write_reports(_with_improved(2, 3), out)
    assert (out / "report.md").read_text(encoding="utf-8").startswith("# sqlprove")
    assert (out / "savings.png").read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    assert not (out / "results.json").exists()


def test_write_reports_without_queries(tmp_path: Path) -> None:
    write_reports(_result([]), tmp_path)
    assert (tmp_path / "savings.png").read_bytes()[:4] == b"\x89PNG"


# ---- one query ------------------------------------------------------------------------------
def test_format_markdown_recommended() -> None:
    qr = _query("q", cands=[_cand()])
    md = format_query_result(qr)
    assert "| bytes_estimated | 1.000 | 500 | 50,0% |" in md
    assert "linhas lidas" in md
    assert "linhas do resultado" in md
    assert "| tempo | 1,000 s | 0,500 s | 50,0% |" in md
    assert "```sql\nSELECT\n  500\nFROM t\n```" in md  # pretty-printed, several lines
    assert "linhas lidas depois do filtro empurrado" in md
    assert "ruído" not in md  # original took 1 s
    assert "Justificativa: porque sim" in md
    assert "`partition_range`" in md
    assert "Aviso" not in md


def test_format_warns_when_compacted() -> None:
    md = format_query_result(_query("q", cands=[_cand(compacted=True)]))
    assert "tabela compactada" in md
    assert "500" in md


def test_pretty_falls_back_to_original_when_sqlglot_fails() -> None:
    c = _cand()
    c.sql = "SELECT FROM WHERE ((("
    md = format_query_result(_query("q", cands=[c]))
    assert "```sql\nSELECT FROM WHERE (((\n```" in md


def test_note_when_original_is_faster_than_50ms() -> None:
    qr = _query("q", cands=[_cand()])
    qr.original = _m(1000, 0.03)
    assert "ruído" in format_query_result(qr)


def test_original_error_is_cut_before_line_1() -> None:
    qr = _query("q")
    qr.original = Metrics(ok=False, error="Binder Error: coluna x\n\nLINE 1: SELECT x FROM t\n ^")
    md = format_query_result(qr)
    assert "Binder Error: coluna x" in md
    assert "LINE 1" not in md


def test_environment_shows_threads() -> None:
    assert "threads: padrão do DuckDB" in render_report(_with_improved(1, 1))
    r = _with_improved(1, 1)
    r.meta.backend_params["threads"] = 2
    assert "- threads: 2" in render_report(r)


def test_format_warns_when_no_valid_candidate_and_never_suggests_sql() -> None:
    qr = _query("q", cands=[_cand(valid=False, kind="different_result", reason="x")])
    md = format_query_result(qr)
    assert "nenhuma candidata válida" in md
    assert "```sql" not in md
    assert "SELECT 500" not in md
    md0 = format_query_result(_query("q"))
    assert "nenhuma candidata válida" in md0


def test_format_valid_but_not_better() -> None:
    md = format_query_result(_query("q", cands=[_cand(improved=False)]))
    assert "Mantenha a query original" in md
    assert "```sql" not in md


@pytest.mark.parametrize(("timed_out", "word"), [(False, "falhou"), (True, "estourou o timeout")])
def test_format_original_failed(timed_out: bool, word: str) -> None:
    qr = _query("q")
    qr.original = Metrics(ok=False, error="Table x does not exist", timed_out=timed_out)
    md = format_query_result(qr)
    assert word in md
    assert "Table x does not exist" in md
    assert "```sql" not in md


def test_non_equivalent_improved_candidate_is_never_recommended() -> None:
    bad = _cand(valid=False, kind="different_result", reason="x")
    bad.improved = True  # inconsistent on purpose
    qr = _query("q", cands=[bad])
    qr.best_index, qr.best_strategy, qr.improved = 0, bad.strategy, True
    md = format_query_result(qr)
    assert "```sql" not in md
    assert "SELECT 500" not in md
    data = json.loads(format_query_result(qr, "json"))
    assert data["best_index"] is None
    assert data["improved"] is False
    assert "0/1 (0,0%)" in render_report(_result([qr]))


def test_format_json_and_bad_format() -> None:
    qr = _query("q", cands=[_cand()])
    data = json.loads(format_query_result(qr, "json"))
    assert data["id"] == "q"
    assert data["best_index"] == 0
    with pytest.raises(ValueError):
        format_query_result(qr, "xml")


def test_sql_with_backticks_gets_longer_fence() -> None:
    c = _cand()
    c.sql = "SELECT '```'"
    md = format_query_result(_query("q", cands=[c]))
    assert "````sql\nSELECT\n  '```'\n````" in md
