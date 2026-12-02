"""Benchmark core: per-query evaluation, best-candidate selection and results.json.

Measurement is always sequential on one DuckDBBackend (the backend is not thread-safe and
parallel runs would disturb the timings). `jobs` only parallelizes candidate generation.
"""

from __future__ import annotations

import json
import platform
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import sqlglot
from pydantic import BaseModel, Field
from sqlglot import exp

from sqlprove import __version__
from sqlprove.backends import DuckDBBackend
from sqlprove.backends.base import Backend
from sqlprove.candidates.base import Candidate, CandidateProvider, CandidateProviderError
from sqlprove.candidates.llm import get_provider
from sqlprove.candidates.rules import generate_candidates
from sqlprove.catalog import load_catalog
from sqlprove.datasets import TableSchema
from sqlprove.equivalence import compare, has_deterministic_order
from sqlprove.metrics import Improvement, RunResult, classify_improvement


# ---- models -----------------------------------------------------------------------------
class Metrics(BaseModel):
    """Serializable view of a RunResult (never `table` nor `raw_profile`)."""

    ok: bool
    error: str | None = None
    timed_out: bool = False
    wall_time_s: float | None = None
    wall_times_s: list[float] = Field(default_factory=list)
    row_count: int | None = None
    result_hash: str | None = None
    files_scanned: int | None = None
    files_total: int | None = None
    bytes_estimated: int | None = None
    bytes_read: int | None = None
    rows_scanned: int | None = None
    peak_memory_mb: float | None = None

    @classmethod
    def from_run(cls, r: RunResult) -> Metrics:
        p = r.plan
        return cls(
            ok=r.ok,
            error=r.error,
            timed_out=r.timed_out,
            wall_time_s=r.wall_time_s,
            wall_times_s=list(r.wall_times_s),
            row_count=r.row_count,
            result_hash=r.result_hash,
            files_scanned=p.files_scanned if p else None,
            files_total=p.files_total if p else None,
            bytes_estimated=p.bytes_estimated if p else None,
            bytes_read=p.bytes_read if p else None,
            rows_scanned=p.rows_scanned if p else None,
            peak_memory_mb=p.peak_memory_mb if p else None,
        )


class CandidateResult(BaseModel):
    strategy: str
    source: str
    rationale: str
    sql: str
    equivalence_kind: str
    equivalence_reason: str | None = None
    metrics: Metrics | None = None
    improvement: Improvement | None = None
    valid: bool  # equivalent to the original
    improved: bool  # valid and classify_improvement(...).improved
    uses_compacted: bool = False  # reads a compacted_variant table of the schema


class QueryResult(BaseModel):
    id: str
    category: str | None = None
    expected_gain: bool | None = None
    approximate: bool = False
    tolerance: float | None = None
    ordered: bool = False
    sql: str
    original: Metrics
    candidates: list[CandidateResult] = Field(default_factory=list)
    best_index: int | None = None
    best_strategy: str | None = None
    improved: bool = False
    io_improved: bool = False
    time_improved: bool = False
    bytes_reduction_pct: float | None = None
    time_reduction_pct: float | None = None
    uses_compacted: bool = False
    provider_error: str | None = None


class BenchmarkMeta(BaseModel):
    sqlprove_version: str
    duckdb_version: str
    backend_params: dict[str, Any]
    scale: float | None = None
    seed: int | None = None
    data_meta: dict[str, Any] | None = None
    provider: str | None = None
    started_at: str
    finished_at: str
    python_version: str
    platform: str
    queries_dir: str
    data_dir: str


class BenchmarkSummary(BaseModel):
    total: int
    improved: int
    io_improved: int
    time_improved: int
    improved_without_compacted: int
    no_valid_candidate: int
    discarded: dict[str, int] = Field(default_factory=dict)  # by equivalence_kind


class BenchmarkResult(BaseModel):
    meta: BenchmarkMeta
    summary: BenchmarkSummary
    queries: list[QueryResult]


# ---- selection --------------------------------------------------------------------------
def select_best(original: RunResult, candidates: list[CandidateResult]) -> int | None:
    """Index of the recommended candidate, or None ("nenhuma"). Pure function.

    Only valid (equivalent) candidates with `improved` and bytes_estimated <= the original's
    compete; a missing bytes_estimated (either side) excludes the candidate. Order: io_improved
    first, then smaller bytes_estimated, then smaller wall_time_s, then list order.
    """
    return _pick(original.plan.bytes_estimated if original.plan else None, candidates)


def _pick(ob: int | None, candidates: list[CandidateResult]) -> int | None:
    if ob is None:
        return None
    ranked: list[tuple[bool, int, float, int]] = []
    for i, c in enumerate(candidates):
        m = c.metrics
        if not (c.valid and c.improved and m and c.improvement):
            continue
        if m.bytes_estimated is None or m.bytes_estimated > ob:
            continue
        t = m.wall_time_s if m.wall_time_s is not None else float("inf")
        ranked.append((not c.improvement.io_improved, m.bytes_estimated, t, i))
    return min(ranked)[3] if ranked else None


# ---- evaluation -------------------------------------------------------------------------
def _reads_compacted(sql: str, compacted: set[str]) -> bool:
    if not compacted:
        return False
    try:
        tree = sqlglot.parse_one(sql, read="duckdb")
    except sqlglot.errors.SqlglotError:
        return False
    return any(t.name in compacted for t in tree.find_all(exp.Table))


def _compacted_names(schema: dict[str, TableSchema] | None) -> set[str]:
    return {s.compacted_variant for s in (schema or {}).values() if s.compacted_variant}


def _generate(
    sql: str,
    schema: dict[str, TableSchema] | None,
    approximate: bool,
    plan: Any,
    provider: CandidateProvider | None,
    n_llm: int,
) -> tuple[list[Candidate], str | None]:
    cands = list(generate_candidates(sql, schema, allow_approximate=approximate))
    err: str | None = None
    if provider is not None:
        try:
            cands += provider.generate(sql, schema or {}, plan, n_llm)
        except CandidateProviderError as e:
            err = str(e) or type(e).__name__
    return cands, err


def _evaluate(
    backend: DuckDBBackend,
    sql: str,
    original: RunResult,
    cands: list[Candidate],
    provider_error: str | None,
    *,
    query_id: str,
    category: str | None,
    expected_gain: bool | None,
    approximate: bool,
    tolerance: float | None,
    timeout_s: int,
    schema: dict[str, TableSchema] | None,
) -> QueryResult:
    ordered = has_deterministic_order(sql)
    out = QueryResult(
        id=query_id,
        category=category,
        expected_gain=expected_gain,
        approximate=approximate,
        tolerance=tolerance,
        ordered=ordered,
        sql=sql,
        original=Metrics.from_run(original),
        provider_error=provider_error,
    )
    if not original.ok:
        return out
    compacted = _compacted_names(schema)
    seen = {sql.strip()}
    for c in cands:
        if c.sql.strip() in seen:  # same text as the original or an earlier candidate
            continue
        seen.add(c.sql.strip())
        run = backend.run(c.sql, timeout_s=timeout_s)
        eq = compare(original, run, ordered=ordered, approximate=approximate, tolerance=tolerance)
        imp = classify_improvement(original, run) if eq.equivalent else None
        out.candidates.append(
            CandidateResult(
                strategy=c.strategy,
                source=c.source,
                rationale=c.rationale,
                sql=c.sql,
                equivalence_kind=eq.kind,
                equivalence_reason=eq.reason,
                metrics=Metrics.from_run(run),
                improvement=imp,
                valid=eq.equivalent,
                improved=bool(imp and imp.improved),
                uses_compacted=_reads_compacted(c.sql, compacted),
            )
        )
    best = select_best(original, out.candidates)
    if best is not None:
        b = out.candidates[best]
        assert b.improvement is not None
        out.best_index = best
        out.best_strategy = b.strategy
        out.improved = True
        out.io_improved = b.improvement.io_improved
        out.time_improved = b.improvement.time_improved
        out.bytes_reduction_pct = b.improvement.bytes_reduction_pct
        out.time_reduction_pct = b.improvement.time_reduction_pct
        out.uses_compacted = b.uses_compacted
    return out


def evaluate_sql(
    backend: DuckDBBackend,
    sql: str,
    *,
    query_id: str,
    category: str | None = None,
    expected_gain: bool | None = None,
    approximate: bool = False,
    tolerance: float | None = None,
    timeout_s: int = 60,
    provider: CandidateProvider | None = None,
    n_llm: int = 3,
    schema: dict[str, TableSchema] | None = None,
    candidates: list[Candidate] | None = None,
) -> QueryResult:
    """Run the original, generate (unless `candidates` is given), run and rank candidates.

    A failed or timed-out original returns a QueryResult without candidates and with the
    error in `original`. A provider error is kept in `provider_error`; rules still run.
    """
    if schema is None:
        schema = backend.schema()
    original = backend.run(sql, timeout_s=timeout_s)
    cands: list[Candidate] = []
    err: str | None = None
    if original.ok:
        if candidates is not None:
            cands = list(candidates)
        else:
            cands, err = _generate(sql, schema, approximate, original.plan, provider, n_llm)
    return _evaluate(
        backend,
        sql,
        original,
        cands,
        err,
        query_id=query_id,
        category=category,
        expected_gain=expected_gain,
        approximate=approximate,
        tolerance=tolerance,
        timeout_s=timeout_s,
        schema=schema,
    )


# ---- benchmark --------------------------------------------------------------------------
def _summarize(queries: list[QueryResult]) -> BenchmarkSummary:
    discarded: Counter[str] = Counter()
    without = 0
    for q in queries:
        for c in q.candidates:
            if not c.valid:
                discarded[c.equivalence_kind] += 1
        # selection again without the compacted-table candidates, from the stored metrics
        keep = [c for c in q.candidates if not c.uses_compacted]
        if _pick(q.original.bytes_estimated, keep) is not None:
            without += 1
    return BenchmarkSummary(
        total=len(queries),
        improved=sum(q.improved for q in queries),
        io_improved=sum(q.io_improved for q in queries),
        time_improved=sum(q.time_improved for q in queries),
        improved_without_compacted=without,
        no_valid_candidate=sum(not any(c.valid for c in q.candidates) for q in queries),
        discarded=dict(discarded),
    )


def run_benchmark(
    queries: Path,
    data: Path,
    *,
    jobs: int = 2,
    timeout_s: int = 60,
    memory_limit: str = "2GB",
    repeat: int = 3,
    warmup: int = 1,
    threads: int | None = None,
    provider: str | CandidateProvider | None = "env",
    n_llm: int = 3,
    backend: Backend | None = None,
) -> BenchmarkResult:
    """Run the whole catalog in `queries` over the dataset in `data`.

    `backend` is an already open Backend (for example Athena or Trino); without it a
    DuckDBBackend is opened from memory_limit/threads/repeat/warmup. An injected backend is
    not closed here.

    provider="env" uses get_provider() (env SQLPROVE_LLM_PROVIDER); a configuration error is
    recorded as provider_error in every query and the run continues with rules only.
    """
    data = Path(data)
    if not data.is_dir():
        raise FileNotFoundError(f"pasta de dados nao encontrada: {data}; rode sqlprove datagen")
    specs = load_catalog(Path(queries))
    started = datetime.now(UTC)
    meta_file = data / "_meta.json"
    data_meta = json.loads(meta_file.read_text(encoding="utf-8")) if meta_file.is_file() else None

    prov: CandidateProvider | None
    prov_error: str | None = None
    if provider == "env":
        try:
            prov = get_provider()
        except ValueError as e:
            prov, prov_error = None, str(e)
    elif isinstance(provider, str):
        try:
            prov = get_provider(provider)
        except ValueError as e:
            prov, prov_error = None, str(e)
    else:
        prov = provider

    # an injected backend stays open: its owner closes it
    ctx = (
        nullcontext(backend)
        if backend is not None
        else DuckDBBackend(
            data, memory_limit=memory_limit, threads=threads, repeat=repeat, warmup=warmup,
            timeout_s=timeout_s,
        )
    )  # fmt: skip
    with ctx as backend:
        schema = backend.schema()
        # 1) originals, sequential and alone (no generation thread competes with the timing)
        originals = [backend.run(s.sql, timeout_s=timeout_s) for s in specs]
        # 2) generation: the only parallel step (CPU rules and provider network calls)
        todo = [(s, o) for s, o in zip(specs, originals, strict=True) if o.ok]
        with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
            futs = {
                s.id: pool.submit(_generate, s.sql, schema, s.approximate, o.plan, prov, n_llm)
                for s, o in todo
            }
            generated = {k: f.result() for k, f in futs.items()}
        # 3) candidates, sequential
        results: list[QueryResult] = []
        for s, o in zip(specs, originals, strict=True):
            cands, err = generated.get(s.id, ([], None))
            results.append(
                _evaluate(
                    backend,
                    s.sql,
                    o,
                    cands,
                    err or prov_error,
                    query_id=s.id,
                    category=s.category,
                    expected_gain=s.expected_gain,
                    approximate=s.approximate,
                    tolerance=s.tolerance,
                    timeout_s=timeout_s,
                    schema=schema,
                )
            )
        params = dict(getattr(backend, "params", dict)())
        if "threads" in params and params["threads"] is None:
            params["threads"] = _effective_threads(backend)
        duck = getattr(backend, "version", "desconhecida")
    meta = BenchmarkMeta(
        sqlprove_version=__version__,
        duckdb_version=duck,
        backend_params=params,
        scale=data_meta.get("scale") if data_meta else None,
        seed=data_meta.get("seed") if data_meta else None,
        data_meta=data_meta,
        provider=type(prov).__name__ if prov is not None else None,
        started_at=started.isoformat(),
        finished_at=datetime.now(UTC).isoformat(),
        python_version=sys.version.split()[0],
        platform=platform.platform(),
        queries_dir=str(queries),
        data_dir=str(data),
    )
    return BenchmarkResult(meta=meta, summary=_summarize(results), queries=results)


def write_results_json(result: BenchmarkResult, out: Path) -> Path:
    """Write out/results.json (creates the folder) and return its path."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    path = out / "results.json"
    path.write_text(result.model_dump_json(indent=2), encoding="utf-8")
    return path


def _effective_threads(backend: Any) -> int | str:
    """Threads DuckDB is really using when none was requested, else 'padrão do DuckDB'."""
    try:
        return int(backend.con.execute("SELECT current_setting('threads')").fetchone()[0])
    except Exception:
        return "padrão do DuckDB"


def analyze(
    path: Path,
    data: Path,
    fmt: str = "markdown",
    *,
    memory_limit: str = "2GB",
    threads: int | None = None,
) -> str:
    """Evaluate the SQL in `path` over `data` (rules only, exact comparison) and format it."""
    from sqlprove.report import format_query_result

    path, data = Path(path), Path(data)
    if not data.is_dir():
        raise FileNotFoundError(f"pasta de dados nao encontrada: {data}; rode sqlprove datagen")
    if not path.is_file():
        raise FileNotFoundError(f"arquivo SQL nao encontrado: {path}")
    sql = path.read_text(encoding="utf-8")
    with DuckDBBackend(data, memory_limit=memory_limit, threads=threads) as backend:
        qr = evaluate_sql(backend, sql, query_id=path.stem)
    return format_query_result(qr, fmt)
