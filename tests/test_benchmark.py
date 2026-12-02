"""Benchmark core on the mini dataset: selection, evaluation of one SQL, run_benchmark."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from sqlprove.backends import DuckDBBackend
from sqlprove.benchmark import (
    BenchmarkResult,
    CandidateResult,
    Metrics,
    evaluate_sql,
    run_benchmark,
    select_best,
    write_results_json,
)
from sqlprove.candidates.base import Candidate, CandidateProviderError
from sqlprove.metrics import Improvement, PlanStats, RunResult

COUNT_BY_TYPE = "SELECT event_type, count(*) AS c FROM events GROUP BY event_type"
DAY_COUNT = "SELECT count(*) AS c FROM events WHERE dt = DATE '2024-01-05'"
# Slow on any machine (10^10 row pairs); a plain range() ends in <1 s on fast runners.
SLOW_SQL = "SELECT count(*) AS c FROM range(100000) a(x), range(100000) b(y) WHERE (x + y) % 7 = 3"


# ---- select_best (pure) -----------------------------------------------------------------
def _run(bytes_: int | None, t: float = 1.0) -> RunResult:
    plan = PlanStats(bytes_estimated=bytes_, files_scanned=1) if bytes_ is not None else None
    return RunResult(sql="x", ok=True, wall_time_s=t, wall_times_s=[t], plan=plan)


def _cand(bytes_: int, t: float, *, io: bool, time: bool = False, valid: bool = True):
    imp = Improvement(io_improved=io, time_improved=time, improved=io or time)
    return CandidateResult(
        strategy="s",
        source="rule",
        rationale="r",
        sql=f"SELECT {bytes_}, {t}",
        equivalence_kind="equivalent" if valid else "different_result",
        metrics=Metrics.from_run(_run(bytes_, t)),
        improvement=imp if valid else None,
        valid=valid,
        improved=valid and imp.improved,
    )


def test_select_best_ignores_time_only_gain_with_more_bytes() -> None:
    assert select_best(_run(1000), [_cand(2000, 0.1, io=False, time=True)]) is None


def test_select_best_ties_on_bytes_go_to_time() -> None:
    cands = [_cand(500, 0.5, io=True), _cand(500, 0.2, io=True), _cand(500, 0.9, io=True)]
    assert select_best(_run(1000), cands) == 1


def test_select_best_io_wins_over_time_only() -> None:
    cands = [_cand(1000, 0.01, io=False, time=True), _cand(900, 0.9, io=True)]
    assert select_best(_run(1000), cands) == 1


def test_select_best_never_picks_non_equivalent() -> None:
    cands = [_cand(10, 0.01, io=True, valid=False), _cand(900, 0.9, io=True)]
    assert select_best(_run(1000), cands) == 1
    assert select_best(_run(1000), [cands[0]]) is None


def test_select_best_none_without_improvement() -> None:
    assert select_best(_run(1000), [_cand(1000, 1.0, io=False)]) is None
    assert select_best(_run(1000), []) is None
    assert select_best(_run(None), [_cand(10, 0.1, io=True)]) is None


# ---- evaluate_sql -----------------------------------------------------------------------
class FakeProvider:
    def __init__(self, sqls: list[str] | None = None, error: str | None = None) -> None:
        self.sqls, self.error = sqls or [], error

    def generate(self, sql, schema, plan_stats, n):
        if self.error:
            raise CandidateProviderError(self.error)
        return [Candidate(sql=s, strategy="llm", rationale="fake", source="llm") for s in self.sqls]


@pytest.fixture(scope="module")
def backend(mini_data: Path):
    with DuckDBBackend(mini_data, memory_limit="512MB", threads=2, repeat=2, warmup=0) as b:
        yield b


def test_evaluate_sql_discards_different_result_and_timeout(backend: DuckDBBackend) -> None:
    prov = FakeProvider(
        [
            "SELECT event_type, count(*) + 1 AS c FROM events GROUP BY event_type",
            SLOW_SQL,
        ]
    )
    r = evaluate_sql(backend, COUNT_BY_TYPE, query_id="q", timeout_s=1, provider=prov)
    by_sql = {c.sql: c for c in r.candidates if c.source == "llm"}
    wrong = by_sql["SELECT event_type, count(*) + 1 AS c FROM events GROUP BY event_type"]
    assert not wrong.valid and wrong.equivalence_kind == "different_result"
    assert wrong.improvement is None and not wrong.improved
    slow = by_sql[SLOW_SQL]
    assert not slow.valid and slow.equivalence_kind == "timeout"
    assert slow.metrics is not None and slow.metrics.timed_out
    chosen = r.candidates[r.best_index] if r.best_index is not None else None
    assert chosen is None or chosen.valid
    assert r.provider_error is None
    assert r.original.ok and r.ordered is False


def test_evaluate_sql_finds_rule_candidate_with_io_gain(backend: DuckDBBackend) -> None:
    r = evaluate_sql(backend, COUNT_BY_TYPE, query_id="q", timeout_s=30)
    assert r.best_index is not None and r.improved and r.io_improved
    assert r.uses_compacted and r.best_strategy == "use_compacted_table"
    assert r.bytes_reduction_pct is not None and r.bytes_reduction_pct > 0


def test_evaluate_sql_provider_error_keeps_rules(backend: DuckDBBackend) -> None:
    r = evaluate_sql(
        backend, COUNT_BY_TYPE, query_id="q", timeout_s=30, provider=FakeProvider(error="sem rede")
    )
    assert r.provider_error == "sem rede"
    assert r.candidates and all(c.source == "rule" for c in r.candidates)


def test_evaluate_sql_explicit_candidates_skip_generation(backend: DuckDBBackend) -> None:
    cand = Candidate(sql=DAY_COUNT, strategy="llm", rationale="same", source="llm")
    r = evaluate_sql(backend, COUNT_BY_TYPE, query_id="q", timeout_s=30, candidates=[cand])
    assert [c.strategy for c in r.candidates] == ["llm"]  # no rule candidates were added
    assert r.candidates[0].equivalence_kind == "different_result"


def test_evaluate_sql_failed_original(backend: DuckDBBackend) -> None:
    r = evaluate_sql(backend, "SELECT * FROM missing_table", query_id="q", timeout_s=5)
    assert not r.original.ok and r.original.error
    assert r.candidates == [] and r.best_index is None and not r.improved
    r = evaluate_sql(backend, SLOW_SQL, query_id="q", timeout_s=1)
    assert r.original.timed_out and r.candidates == []


# ---- run_benchmark ----------------------------------------------------------------------
@pytest.fixture
def mini_catalog(tmp_path: Path) -> Path:
    qdir = tmp_path / "queries"
    qdir.mkdir()
    entries = {
        "a_compact": (COUNT_BY_TYPE, "small_files", "use_compacted_table: one file per day", True),
        "b_day": (DAY_COUNT, "no_partition_filter", "partition_range: already pruned", False),
    }
    manifest = []
    for qid, (sql, cat, expected, gain) in entries.items():
        (qdir / f"{qid}.sql").write_text(sql, encoding="utf-8")
        manifest.append(
            f"- id: {qid}\n  category: {cat}\n  problem: p\n  tables: [events]\n"
            f"  expected: '{expected}'\n  expected_gain: {str(gain).lower()}\n"
        )
    (qdir / "manifest.yaml").write_text("".join(manifest), encoding="utf-8")
    return qdir


def _bench(catalog: Path, data: Path, **kw) -> BenchmarkResult:
    return run_benchmark(
        catalog, data, memory_limit="512MB", threads=2, repeat=2, warmup=0, timeout_s=30, **kw
    )


def test_run_benchmark_summary_and_results_json(
    mini_catalog: Path, mini_data: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SQLPROVE_LLM_PROVIDER", raising=False)
    data = tmp_path / "data"
    shutil.copytree(mini_data, data)
    res = _bench(mini_catalog, data)
    assert [q.id for q in res.queries] == ["a_compact", "b_day"]
    s = res.summary
    assert s.total == 2
    assert s.improved == sum(q.improved for q in res.queries)
    assert s.io_improved == sum(q.io_improved for q in res.queries)
    assert s.improved_without_compacted <= s.improved
    a = res.queries[0]
    assert a.improved and a.uses_compacted and a.category == "small_files"
    assert s.improved_without_compacted < s.improved  # a_compact needs the variant
    discarded = sum(not c.valid for q in res.queries for c in q.candidates)
    assert sum(s.discarded.values()) == discarded
    assert res.meta.data_meta is None and res.meta.scale is None  # mini_data has no _meta.json
    assert res.meta.provider is None and res.meta.backend_params["memory_limit"] == "512MB"

    path = write_results_json(res, tmp_path / "out" / "nested")
    raw = path.read_text(encoding="utf-8")
    assert '"table"' not in raw and "raw_profile" not in raw
    back = BenchmarkResult.model_validate(json.loads(raw))
    assert back == res

    (data / "_meta.json").write_text(json.dumps({"scale": 0.5, "seed": 7}), encoding="utf-8")
    meta = _bench(mini_catalog, data).meta
    assert meta.scale == 0.5 and meta.seed == 7 and meta.data_meta == {"scale": 0.5, "seed": 7}


def test_run_benchmark_provider_config_error_is_recorded(
    mini_catalog: Path, mini_data: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SQLPROVE_LLM_PROVIDER", "nao-existe")
    res = _bench(mini_catalog, mini_data)
    assert all(q.provider_error and "nao-existe" in q.provider_error for q in res.queries)
    assert res.queries[0].improved  # rules still ran


def test_run_benchmark_uses_injected_backend_and_leaves_it_open(
    mini_catalog: Path, mini_data: Path, backend: DuckDBBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SQLPROVE_LLM_PROVIDER", raising=False)
    res = run_benchmark(mini_catalog, mini_data, backend=backend, timeout_s=30)
    assert res.meta.backend_params["repeat"] == 2  # the injected backend's, not the default 3
    assert backend.con is not None  # not closed by run_benchmark
    assert backend.run(DAY_COUNT, timeout_s=30).ok


def test_meta_threads_effective_when_not_passed(
    mini_catalog: Path, mini_data: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SQLPROVE_LLM_PROVIDER", raising=False)
    res = run_benchmark(
        mini_catalog, mini_data, memory_limit="512MB", repeat=1, warmup=0, timeout_s=30
    )
    t = res.meta.backend_params["threads"]
    assert isinstance(t, int) and t >= 1 or t == "padrão do DuckDB"


def test_analyze_passes_memory_limit_and_threads(mini_data: Path, tmp_path: Path) -> None:
    from sqlprove.benchmark import analyze

    p = tmp_path / "q.sql"
    p.write_text(COUNT_BY_TYPE, encoding="utf-8")
    out = analyze(p, mini_data, "json", memory_limit="512MB", threads=2)
    assert json.loads(out)["original"]["ok"] is True


def test_run_benchmark_missing_data_folder(mini_catalog: Path, tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="rode sqlprove datagen"):
        run_benchmark(mini_catalog, tmp_path / "nope")
