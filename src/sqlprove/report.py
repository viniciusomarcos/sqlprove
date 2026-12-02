"""Reports: report.md, savings.png and the one-query formatter used by analyze and PR comments.

Rules that keep the numbers honest:
- counts are derived from the per-query results, and a query counts as improved only when its
  recommended candidate is valid (equivalent) and improved;
- percentages are truncated, never rounded up; the 70% goal is decided with integers;
- a missing saving counts as 0 (it never inflates a median or a mean).
"""

from __future__ import annotations

import math
import statistics
from collections import defaultdict
from pathlib import Path

import sqlglot

from sqlprove.benchmark import BenchmarkResult, CandidateResult, Metrics, QueryResult

GOAL_PCT = 70
NO_CATEGORY = "(sem categoria)"
_MAX_REASON = 300
_NOISE_S = 0.05  # an original faster than this makes the time gain noise


# ---- number formatting --------------------------------------------------------------------
def _comma(s: str) -> str:
    return s.replace(".", ",")


def trunc1(x: float) -> str:
    """Truncate to 1 decimal toward minus infinity (never shows more than the real value)."""
    return _comma(f"{math.floor(x * 10) / 10:.1f}")


def format_fraction(improved: int, total: int) -> str:
    """'37/59 (62,7%)' with the percentage truncated to 1 decimal in integer arithmetic."""
    if total <= 0:
        return f"{improved}/{total} (n/d)"
    p10 = improved * 1000 // total
    return f"{improved}/{total} ({p10 // 10},{p10 % 10}%)"


def goal_met(improved: int, total: int) -> bool:
    return total > 0 and improved * 100 >= GOAL_PCT * total


def _bytes(n: int | None) -> str:
    return "-" if n is None else f"{n:,}".replace(",", ".")


def _secs(t: float | None) -> str:
    return "-" if t is None else _comma(f"{t:.3f}") + " s"


def _pct(p: float | None) -> str:
    return "-" if p is None else trunc1(p) + "%"


def _cell(text: object, limit: int = _MAX_REASON) -> str:
    s = " ".join(str(text).split()).replace("|", "\\|")
    return s if len(s) <= limit else s[: limit - 3] + "..."


def _pretty(sql: str) -> str:
    """Multi-line SQL for display only; the original text if sqlglot cannot format it."""
    try:
        return sqlglot.transpile(sql, read="duckdb", write="duckdb", pretty=True)[0].strip()
    except Exception:
        return sql.strip()


def _short_error(err: str | None) -> str:
    """The DuckDB error up to (not including) the 'LINE 1' context."""
    text = (err or "sem detalhe").split("LINE 1")[0].strip()
    return text or "sem detalhe"


def _fence(sql: str) -> str:
    n = 3
    while "`" * n in sql:
        n += 1
    return "`" * n


# ---- derived data ---------------------------------------------------------------------------
def recommended(qr: QueryResult) -> CandidateResult | None:
    """The recommended candidate, only if it is valid, improved and best_index is in range."""
    i = qr.best_index
    if i is None or not 0 <= i < len(qr.candidates):
        return None
    c = qr.candidates[i]
    return c if c.valid and c.improved else None


def _savings(qr: QueryResult) -> tuple[float, float]:
    """(bytes saving %, time saving %) of the query; 0 without recommendation or value."""
    if recommended(qr) is None:
        return 0.0, 0.0
    return qr.bytes_reduction_pct or 0.0, qr.time_reduction_pct or 0.0


def _stats(values: list[float]) -> tuple[str, str]:
    if not values:
        return "-", "-"
    return trunc1(statistics.median(values)) + "%", trunc1(statistics.fmean(values)) + "%"


def _group(queries: list[QueryResult]) -> dict[str, list[QueryResult]]:
    groups: dict[str, list[QueryResult]] = defaultdict(list)
    for q in queries:
        groups[q.category or NO_CATEGORY].append(q)
    return dict(sorted(groups.items()))


def _category_medians(queries: list[QueryResult]) -> dict[str, tuple[float, float]]:
    out = {}
    for cat, qs in _group(queries).items():
        sv = [_savings(q) for q in qs]
        out[cat] = (
            statistics.median(b for b, _ in sv),
            statistics.median(t for _, t in sv),
        )
    return out


# ---- report.md ------------------------------------------------------------------------------
def _stats_table(
    title: str, groups: dict[str, list[QueryResult]], only_improved: bool
) -> list[str]:
    lines = [
        f"### {title}",
        "",
        "| Categoria | Queries | Bytes: mediana | Bytes: média | Tempo: mediana | Tempo: média |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    allq = [q for qs in groups.values() for q in qs]
    rows = [("Geral", allq)] + list(groups.items())
    for name, qs in rows:
        if only_improved:
            qs = [q for q in qs if recommended(q) is not None]
        sv = [_savings(q) for q in qs]
        bm, ba = _stats([b for b, _ in sv])
        tm, ta = _stats([t for _, t in sv])
        lines.append(f"| {name} | {len(qs)} | {bm} | {ba} | {tm} | {ta} |")
    return lines + [""]


def render_report(result: BenchmarkResult) -> str:
    m, s, queries = result.meta, result.summary, result.queries
    total = len(queries)
    best = {q.id: recommended(q) for q in queries}
    improved = sum(1 for q in queries if best[q.id] is not None)
    io = sum(1 for q in queries if best[q.id] is not None and q.io_improved)
    tm = sum(1 for q in queries if best[q.id] is not None and q.time_improved)
    without = min(s.improved_without_compacted, improved)
    scale = "desconhecida" if m.scale is None else _comma(f"{m.scale:g}")
    date = m.started_at[:10]

    L: list[str] = [f"# sqlprove: escala do dataset {scale}, rodada de {date}", ""]
    L += ["## Resultado", ""]
    L.append(f"- Queries melhoradas: **{format_fraction(improved, total)}**")
    ok = goal_met(improved, total)
    L.append(f"- meta de {GOAL_PCT}%: {'atingida' if ok else 'não atingida'}")
    L.append("")
    L += ["## Melhoradas por critério", ""]
    L.append(f"- Por I/O (bytes estimados): {format_fraction(io, total)}")
    L.append(f"- Por tempo: {format_fraction(tm, total)}")
    L.append(
        "- Total sem a tabela compactada (recomendada ou não, alguma candidata que não lê a "
        f"tabela compactada vence): {format_fraction(without, total)}"
    )
    L.append(
        "- O critério de tempo oscila entre rodadas; a contagem por I/O é a parte estável. "
        "Uma query pode contar nos dois critérios."
    )
    L.append("")

    no_gain = [q.id for q in queries if best[q.id] is None]
    no_valid = [q.id for q in queries if not any(c.valid for c in q.candidates)]
    L += ["## Sem melhoria", ""]
    L.append(f"- Sem melhoria: {len(no_gain)}" + (f" ({', '.join(no_gain)})" if no_gain else ""))
    L.append(
        f"- Sem candidata válida: {len(no_valid)}"
        + (f" ({', '.join(no_valid)})" if no_valid else "")
    )
    L.append("")

    groups = _group(queries)
    L += ["## Economia", ""]
    L.append(
        "Economia em % sobre a original, truncada em 1 casa. Valor ausente conta 0. "
        "Na visão geral, queries sem melhoria contam 0."
    )
    L.append("")
    L += _stats_table("Sobre todas as queries", groups, only_improved=False)
    L += _stats_table("Só sobre as melhoradas", groups, only_improved=True)

    L += ["## Por query", ""]
    L += [
        "| Query | Categoria | Estratégia | Bytes original | Bytes recomendada | % bytes "
        "| Tempo original | Tempo recomendada | % tempo | Compactada |",
        "|---|---|---|---:|---:|---:|---:|---:|---:|---|",
    ]
    for q in queries:
        c = best[q.id]
        if c is None:
            L.append(
                f"| {q.id} | {q.category or '-'} | nenhuma | {_bytes(q.original.bytes_estimated)} "
                f"| - | - | {_secs(q.original.wall_time_s)} | - | - | |"
            )
            continue
        cm = c.metrics or Metrics(ok=False)
        L.append(
            f"| {q.id} | {q.category or '-'} | {_cell(c.strategy)} "
            f"| {_bytes(q.original.bytes_estimated)} | {_bytes(cm.bytes_estimated)} "
            f"| {_pct(q.bytes_reduction_pct)} | {_secs(q.original.wall_time_s)} "
            f"| {_secs(cm.wall_time_s)} | {_pct(q.time_reduction_pct)} "
            f"| {'sim' if c.uses_compacted else ''} |"
        )
    L.append("")

    L += ["## Candidatas descartadas", ""]
    rows = [(q.id, i, c) for q in queries for i, c in enumerate(q.candidates) if not c.valid]
    if rows:
        L += ["| Query | Candidata | Tipo | Motivo |", "|---|---|---|---|"]
        for qid, i, c in rows:
            L.append(
                f"| {qid} | {_cell(c.strategy)} (#{i}, {_cell(c.source)}) "
                f"| {_cell(c.equivalence_kind)} | {_cell(c.equivalence_reason or '-')} |"
            )
    else:
        L.append("Nenhuma candidata descartada.")
    L.append("")

    L += ["## Ambiente e parâmetros", ""]
    L.append(f"- DuckDB: {m.duckdb_version}")
    L.append(f"- sqlprove: {m.sqlprove_version}")
    L.append(f"- Python: {m.python_version}")
    L.append(f"- Parâmetros do backend: {m.backend_params}")
    threads = m.backend_params.get("threads")
    L.append(f"- threads: {'padrão do DuckDB' if threads is None else threads}")
    L.append(
        f"- repeat: {m.backend_params.get('repeat')}, warmup: {m.backend_params.get('warmup')}"
    )
    L.append(f"- seed: {m.seed}")
    L.append(f"- provider: {m.provider or 'nenhum (só regras)'}")
    L.append("")
    return "\n".join(L)


def _write_chart(result: BenchmarkResult, path: Path) -> None:
    from matplotlib.figure import Figure  # Agg canvas, no pyplot and no window

    meds = _category_medians(result.queries)
    cats = list(meds)
    fig = Figure(figsize=(max(7.0, 1.1 * len(cats) + 3), 6.0), layout="constrained")
    axes = fig.subplots(2, 1, sharex=True)
    for ax, idx, title in ((axes[0], 0, "bytes estimados"), (axes[1], 1, "tempo")):
        ax.bar(range(len(cats)), [meds[c][idx] for c in cats], color="#3b7dd8")
        ax.set_ylabel("economia mediana (%)")
        ax.set_title(f"Economia mediana de {title} por categoria (sem melhoria conta 0)")
        ax.axhline(0, color="black", linewidth=0.6)
    axes[1].set_xticks(range(len(cats)), cats, rotation=40, ha="right")
    fig.savefig(path, dpi=110, format="png")


def write_reports(result: BenchmarkResult, out: Path) -> None:
    """Write out/report.md and out/savings.png (creates the folder)."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "report.md").write_text(render_report(result), encoding="utf-8")
    _write_chart(result, out / "savings.png")


# ---- one query ------------------------------------------------------------------------------
def _gain(orig: float | int | None, new: float | int | None) -> str:
    if orig is None or new is None or orig <= 0:
        return "-"
    return _pct((1.0 - new / orig) * 100.0)


def format_query_result(qr: QueryResult, fmt: str = "markdown") -> str:
    """Render one QueryResult as markdown (default) or JSON.

    Only a valid and improved candidate is shown as the suggestion.
    """
    best = recommended(qr)
    if fmt == "json":
        safe = qr if best is not None or qr.best_index is None else qr.model_copy(
            update={"best_index": None, "best_strategy": None, "improved": False}
        )  # fmt: skip
        return safe.model_dump_json(indent=2)
    if fmt == "html":
        from sqlprove.html_report import format_query_html

        return format_query_html(qr)
    if fmt != "markdown":
        raise ValueError(f"formato invalido: {fmt!r} (use markdown, json ou html)")

    o = qr.original
    L: list[str] = [f"### {qr.id}", ""]
    if not o.ok:
        why = "estourou o timeout" if o.timed_out else "falhou"
        L.append(
            f"**Aviso:** a query original {why}: {_cell(_short_error(o.error))}. "
            "Nenhuma candidata foi avaliada. Confira se as tabelas existem no schema."
        )
        return "\n".join(L) + "\n"
    if qr.provider_error:
        L += [f"**Aviso:** o provider de candidatas falhou: {_cell(qr.provider_error)}", ""]

    if best is None:
        if not any(c.valid for c in qr.candidates):
            L.append("**Aviso:** nenhuma candidata válida (equivalente à original) foi encontrada.")
        else:
            L.append(
                "**Aviso:** nenhuma candidata equivalente trouxe melhoria medida. "
                "Mantenha a query original."
            )
        L += ["", "| Métrica | Original |", "|---|---:|"]
        L += _rows(o, None)
        return "\n".join(L) + "\n"

    r = best.metrics or Metrics(ok=False)
    L += ["| Métrica | Original | Recomendada | Ganho |", "|---|---:|---:|---:|"]
    L += _rows(o, r)
    L += ["", f"Estratégia: `{best.strategy}`", "", f"Justificativa: {best.rationale}", ""]
    shown = _pretty(best.sql)
    f = _fence(shown)
    L += ["SQL sugerido:", "", f"{f}sql", shown, f, ""]
    if o.wall_time_s is not None and o.wall_time_s < _NOISE_S:
        L += [
            "**Nota:** a original levou menos de 50 ms; o ganho de tempo nesse caso é ruído. "
            "Use o ganho de bytes.",
            "",
        ]
    if best.uses_compacted:
        L.append(
            "**Aviso:** a SQL sugerida lê a tabela compactada; o ganho só existe se essa tabela "
            "existir no seu ambiente."
        )
    return "\n".join(L).rstrip() + "\n"


def _rows(o: Metrics, r: Metrics | None) -> list[str]:
    def row(name: str, a: object, b: object | None, gain: str) -> str:
        if r is None:
            return f"| {name} | {a} |"
        return f"| {name} | {a} | {b} | {gain} |"

    def n(v: int | None) -> str:
        return _bytes(v)

    return [
        row("bytes_estimated", n(o.bytes_estimated), n(r.bytes_estimated if r else None),
            _gain(o.bytes_estimated, r.bytes_estimated if r else None)),
        row("linhas lidas depois do filtro empurrado (rows_scanned)", n(o.rows_scanned),
            n(r.rows_scanned if r else None),
            _gain(o.rows_scanned, r.rows_scanned if r else None)),
        row("linhas do resultado", n(o.row_count), n(r.row_count if r else None), "-"),
        row("tempo", _secs(o.wall_time_s), _secs(r.wall_time_s if r else None),
            _gain(o.wall_time_s, r.wall_time_s if r else None)),
    ]  # fmt: skip
