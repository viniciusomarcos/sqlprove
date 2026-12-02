"""CLI on the mini dataset with a 3-query catalog in a temp folder (provider off)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from sqlprove import benchmark
from sqlprove.cli import app

runner = CliRunner()

COUNT_BY_TYPE = "SELECT event_type, count(*) AS c FROM events GROUP BY event_type"
DAY_COUNT = "SELECT count(*) AS c FROM events WHERE dt = DATE '2024-01-05'"
# Slow on any machine (10^10 row pairs); a plain range() ends in <1 s on fast runners.
SLOW_SQL = "SELECT count(*) AS c FROM range(100000) a(x), range(100000) b(y) WHERE (x + y) % 7 = 3"


@pytest.fixture(autouse=True)
def _no_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SQLPROVE_LLM_PROVIDER", raising=False)


@pytest.fixture
def catalog(tmp_path: Path) -> Path:
    d = tmp_path / "queries"
    d.mkdir()
    items = [("q_1", "small_files", COUNT_BY_TYPE), ("q_2", "late_filter", DAY_COUNT)]
    text = "queries:\n"
    for qid, cat, sql in items:
        (d / f"{qid}.sql").write_text(sql, encoding="utf-8")
        text += (
            f"- id: {qid}\n  category: {cat}\n  problem: p\n  tables: [events]\n"
            "  expected: 'use_compacted_table: menos arquivos'\n"
        )
    (d / "manifest.yaml").write_text(text, encoding="utf-8")
    return d


def test_bench_writes_three_files(catalog: Path, mini_data: Path, tmp_path: Path) -> None:
    out = tmp_path / "reports"
    r = runner.invoke(
        app,
        [
            "bench", "--queries", str(catalog), "--data", str(mini_data), "--out", str(out),
            "--repeat", "1", "--memory-limit", "512MB", "--jobs", "1",
        ],
    )  # fmt: skip
    assert r.exit_code == 0, r.output
    assert (out / "results.json").is_file()
    assert (out / "report.md").is_file()
    assert (out / "savings.png").read_bytes()[:4] == b"\x89PNG"
    last = r.output.strip().splitlines()[-1]
    assert last.startswith("Melhoradas: ")
    assert "/2 (" in last
    data = json.loads((out / "results.json").read_text(encoding="utf-8"))
    assert data["summary"]["total"] == 2


def test_bench_writes_html_too(catalog: Path, mini_data: Path, tmp_path: Path) -> None:
    out = tmp_path / "reports"
    r = runner.invoke(
        app,
        [
            "bench", "--queries", str(catalog), "--data", str(mini_data), "--out", str(out),
            "--repeat", "1", "--memory-limit", "512MB", "--jobs", "1", "--threads", "2",
        ],
    )  # fmt: skip
    assert r.exit_code == 0, r.output
    for name in ("results.json", "report.md", "report.html", "savings.png"):
        assert (out / name).is_file(), name
    assert "<!DOCTYPE html>" in (out / "report.html").read_text(encoding="utf-8")


def test_report_command_from_saved_results(tmp_path: Path) -> None:
    from test_report import _with_improved

    src = benchmark.write_results_json(_with_improved(2, 3), tmp_path / "src")
    out = tmp_path / "out"
    r = runner.invoke(app, ["report", "--results", str(src), "--out", str(out)])
    assert r.exit_code == 0, r.output
    assert sorted(p.name for p in out.iterdir()) == ["report.html"]
    assert "2/3 (66,6%)" in (out / "report.html").read_text(encoding="utf-8")


def test_report_command_missing_or_invalid(tmp_path: Path) -> None:
    r = runner.invoke(app, ["report", "--results", str(tmp_path / "no.json"), "--out", "x"])
    assert r.exit_code != 0
    assert "no.json" in r.output
    assert "Traceback" not in r.output
    bad = tmp_path / "bad.json"
    bad.write_text("{nao e json", encoding="utf-8")
    r = runner.invoke(app, ["report", "--results", str(bad), "--out", str(tmp_path / "o")])
    assert r.exit_code != 0
    assert "invalido" in r.output
    assert "Traceback" not in r.output
    assert not (tmp_path / "o").exists()


def test_analyze_html(mini_data: Path, tmp_path: Path) -> None:
    p = _sql(tmp_path, COUNT_BY_TYPE, "meu_id.sql")
    r = runner.invoke(app, ["analyze", str(p), "--data", str(mini_data), "--format", "html"])
    assert r.exit_code == 0, r.output
    assert r.output.startswith("<!DOCTYPE html>")
    assert "<h1>meu_id</h1>" in r.output
    assert "<script" not in r.output.lower()


def test_bench_threads_and_warmup_reach_meta(
    catalog: Path, mini_data: Path, tmp_path: Path
) -> None:
    out = tmp_path / "reports"
    r = runner.invoke(
        app,
        [
            "bench", "--queries", str(catalog), "--data", str(mini_data), "--out", str(out),
            "--repeat", "1", "--warmup", "0", "--threads", "2", "--memory-limit", "512MB",
            "--jobs", "1",
        ],
    )  # fmt: skip
    assert r.exit_code == 0, r.output
    meta = json.loads((out / "results.json").read_text(encoding="utf-8"))["meta"]
    assert meta["backend_params"]["threads"] == 2
    assert meta["backend_params"]["warmup"] == 0
    assert "- threads: 2" in (out / "report.md").read_text(encoding="utf-8")


def test_analyze_accepts_memory_limit_and_threads(mini_data: Path, tmp_path: Path) -> None:
    p = _sql(tmp_path, COUNT_BY_TYPE)
    r = runner.invoke(
        app,
        ["analyze", str(p), "--data", str(mini_data), "--memory-limit", "512MB", "--threads", "2"],
    )
    assert r.exit_code == 0, r.output
    assert "bytes_estimated" in r.output


def test_bench_missing_data(catalog: Path, tmp_path: Path) -> None:
    r = runner.invoke(
        app, ["bench", "--queries", str(catalog), "--data", str(tmp_path / "no"), "--out", "x"]
    )
    assert r.exit_code != 0
    assert "sqlprove datagen" in r.output
    assert "Traceback" not in r.output
    assert not Path("x").exists()


def test_bench_missing_catalog(mini_data: Path, tmp_path: Path) -> None:
    r = runner.invoke(
        app,
        ["bench", "--queries", str(tmp_path / "none"), "--data", str(mini_data), "--out", "x"],
    )
    assert r.exit_code != 0
    assert "manifest" in r.output
    assert "Traceback" not in r.output


def _sql(tmp_path: Path, text: str, name: str = "q.sql") -> Path:
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return p


def test_analyze_markdown(mini_data: Path, tmp_path: Path) -> None:
    p = _sql(tmp_path, COUNT_BY_TYPE, "meu_id.sql")
    r = runner.invoke(app, ["analyze", str(p), "--data", str(mini_data)])
    assert r.exit_code == 0, r.output
    assert "### meu_id" in r.output
    assert "bytes_estimated" in r.output


def test_analyze_json(mini_data: Path, tmp_path: Path) -> None:
    p = _sql(tmp_path, DAY_COUNT)
    r = runner.invoke(app, ["analyze", str(p), "--data", str(mini_data), "--format", "json"])
    assert r.exit_code == 0, r.output
    data = json.loads(r.output)
    assert data["id"] == "q"
    assert data["original"]["ok"] is True


def test_analyze_original_fails_exits_zero(mini_data: Path, tmp_path: Path) -> None:
    p = _sql(tmp_path, "SELECT * FROM tabela_que_nao_existe")
    r = runner.invoke(app, ["analyze", str(p), "--data", str(mini_data)])
    assert r.exit_code == 0, r.output
    assert "falhou" in r.output
    assert "tabela_que_nao_existe" in r.output


def test_analyze_no_valid_candidate_exits_zero(mini_data: Path, tmp_path: Path) -> None:
    p = _sql(tmp_path, "SELECT 1 AS x")
    r = runner.invoke(app, ["analyze", str(p), "--data", str(mini_data)])
    assert r.exit_code == 0, r.output
    assert "nenhuma candidata" in r.output


def test_analyze_missing_data_and_file(mini_data: Path, tmp_path: Path) -> None:
    p = _sql(tmp_path, "SELECT 1")
    r = runner.invoke(app, ["analyze", str(p), "--data", str(tmp_path / "no")])
    assert r.exit_code != 0
    assert "sqlprove datagen" in r.output
    r = runner.invoke(app, ["analyze", str(tmp_path / "x.sql"), "--data", str(mini_data)])
    assert r.exit_code != 0
    assert "x.sql" in r.output
    assert "Traceback" not in r.output
    r = runner.invoke(app, ["analyze", str(p), "--data", str(mini_data), "--format", "xml"])
    assert r.exit_code != 0


def test_candidate_timeout_is_discarded_not_recommended(mini_data: Path) -> None:
    """B12: a candidate that times out (SELECT over a huge range) is never recommended."""
    from sqlprove.backends import DuckDBBackend
    from sqlprove.candidates.base import Candidate
    from sqlprove.report import format_query_result

    slow = Candidate(
        sql=SLOW_SQL,
        strategy="partition_range",
        source="rule",
        rationale="lento",
    )
    with DuckDBBackend(mini_data, memory_limit="512MB", threads=2, repeat=1, warmup=0) as b:
        qr = benchmark.evaluate_sql(
            b, DAY_COUNT, query_id="t", timeout_s=1, candidates=[slow], schema=b.schema()
        )
    assert qr.candidates[0].metrics is not None
    assert qr.candidates[0].metrics.timed_out
    assert not qr.candidates[0].valid
    assert qr.best_index is None
    md = format_query_result(qr)
    assert "nenhuma candidata válida" in md
    assert "range(100000) a(x)" not in md
