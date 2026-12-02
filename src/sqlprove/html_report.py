"""report.html: one self-contained page (inline CSS and SVG, no script, no external resource).

Every number comes from the functions report.md uses (recommended, format_fraction, goal_met,
_savings, _category_medians, _stats...). Every text that comes from SQL, a reason, an id or an
error goes through html.escape.
"""

from __future__ import annotations

from html import escape
from pathlib import Path

from sqlprove.benchmark import BenchmarkResult, Metrics, QueryResult
from sqlprove.report import (
    _MAX_REASON,
    _NOISE_S,
    GOAL_PCT,
    _bytes,
    _category_medians,
    _cell,
    _comma,
    _gain,
    _pct,
    _pretty,
    _savings,
    _secs,
    _short_error,
    _stats,
    format_fraction,
    goal_met,
    recommended,
    trunc1,
)

_CSS = """
:root{--fg:#1b1f24;--bg:#fff;--muted:#4b5563;--line:#d0d7de;--card:#f3f6fa;
--blue:#1f5fbf;--orange:#b45309;--ok:#116329;--bad:#b42318}
*{box-sizing:border-box}
body{margin:0 auto;padding:1rem;max-width:72rem;background:var(--bg);color:var(--fg);
font:16px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,Arial,sans-serif}
h1{font-size:1.5rem;margin:.5rem 0 1rem}h2{font-size:1.2rem;margin:2rem 0 .5rem;
border-bottom:1px solid var(--line);padding-bottom:.25rem}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(15rem,1fr));gap:.75rem}
.card{background:var(--card);border:1px solid var(--line);border-radius:.5rem;padding:.75rem}
.card .n{font-size:1.5rem;font-weight:700;overflow-wrap:anywhere}
.card p{margin:.25rem 0 0;color:var(--muted);font-size:.9rem}
.ok{color:var(--ok)}.bad{color:var(--bad)}
.chart{width:100%;height:auto;display:block}
.chart text{font:12px system-ui,Arial,sans-serif;fill:var(--fg)}
.scroll{overflow-x:auto}
table{border-collapse:collapse;width:100%;font-size:.9rem}
th,td{border:1px solid var(--line);padding:.3rem .5rem;text-align:left;vertical-align:top}
th{background:var(--card)}td.r{text-align:right;white-space:nowrap}
pre{background:var(--card);border:1px solid var(--line);padding:.5rem;overflow-x:auto;
white-space:pre-wrap;overflow-wrap:anywhere}
summary{cursor:pointer;color:var(--blue)}
.note{color:var(--muted)}
"""

_BLUE, _ORANGE, _RED, _GRID = "#1f5fbf", "#b45309", "#b42318", "#8c959f"


def _e(x: object) -> str:
    return escape(str(x), quote=True)


def _page(title: str, body: str) -> str:
    return (
        '<!DOCTYPE html>\n<html lang="pt-BR">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; '
        "style-src 'unsafe-inline'; img-src data:\">\n"
        f"<title>{_e(title)}</title>\n<style>{_CSS}</style>\n</head>\n<body>\n{body}\n</body>\n"
        "</html>\n"
    )


def _card(number: str, text: str, cls: str = "") -> str:
    return f'<div class="card"><div class="n {cls}">{_e(number)}</div><p>{_e(text)}</p></div>'


# ---- SVG charts -----------------------------------------------------------------------------
def _svg(w: int, h: int, label: str, inner: str) -> str:
    return (
        f'<svg class="chart" viewBox="0 0 {w} {h}" role="img" aria-label="{_e(label)}"'
        f"><title>{_e(label)}</title>{inner}</svg>"
    )


def _t(x: float, y: float, s: str, anchor: str = "start", extra: str = "") -> str:
    return f'<text x="{x:.1f}" y="{y:.1f}" text-anchor="{anchor}" {extra}>{_e(s)}</text>'


def _goal_chart(improved: int, total: int) -> str:
    """Improved share against the 70% line. Bar width is only drawing; the label is exact."""
    w, left, right = 640, 20, 20
    span = w - left - right
    share = 0.0 if total <= 0 else min(100.0, improved * 100 / total)
    parts = [
        f'<rect x="{left}" y="40" width="{span}" height="28" fill="#e5e9ee"/>',
        f'<rect x="{left}" y="40" width="{span * share / 100:.1f}" height="28" fill="{_BLUE}"/>',
    ]
    gx = left + span * GOAL_PCT / 100
    parts.append(
        f'<line x1="{gx:.1f}" x2="{gx:.1f}" y1="30" y2="78" stroke="{_RED}" stroke-width="3"/>'
    )
    parts.append(_t(gx, 22, f"meta {GOAL_PCT}%", "middle", f'fill="{_RED}"'))
    parts.append(_t(left, 100, "0%"))
    parts.append(_t(w - right, 100, "100%", "end"))
    parts.append(_t(left, 122, f"Melhoradas: {format_fraction(improved, total)}"))
    return _svg(w, 130, f"Melhoradas {format_fraction(improved, total)}, meta {GOAL_PCT}%",
                "".join(parts))  # fmt: skip


def _category_chart(result: BenchmarkResult) -> str:
    meds = _category_medians(result.queries)
    if not meds:
        return '<p class="note">Sem queries.</p>'
    row_h, left, w = 18, 190, 640
    plot = w - left - 70
    top = 28
    h = top + len(meds) * (2 * row_h + 10) + 10
    parts = [
        f'<rect x="{left}" y="6" width="12" height="12" fill="{_BLUE}"/>',
        _t(left + 16, 17, "bytes"),
        f'<rect x="{left + 80}" y="6" width="12" height="12" fill="{_ORANGE}"/>',
        _t(left + 96, 17, "tempo"),
    ]
    y = top
    for cat, (b, t) in meds.items():
        parts.append(_t(left - 6, y + row_h, cat, "end"))
        for i, (v, color) in enumerate(((b, _BLUE), (t, _ORANGE))):
            width = max(0.0, min(100.0, v)) * plot / 100
            yy = y + i * row_h
            parts.append(
                f'<rect x="{left}" y="{yy + 1}" width="{width:.1f}" height="{row_h - 3}" '
                f'fill="{color}"/>'
            )
            parts.append(_t(left + width + 4, yy + row_h - 5, trunc1(v) + "%"))
        y += 2 * row_h + 10
    parts.append(f'<line x1="{left}" x2="{left}" y1="{top}" y2="{h - 6}" stroke="{_GRID}"/>')
    return _svg(w, h, "Economia mediana de bytes e de tempo por categoria", "".join(parts))


def _bytes_chart(queries: list[QueryResult]) -> str:
    if not queries:
        return '<p class="note">Sem queries.</p>'
    rows = sorted(((_savings(q)[0], q.id) for q in queries), key=lambda r: (-r[0], r[1]))
    row_h, w = 20, 640
    left = min(300, 20 + 7 * max(len(i) for _, i in rows))
    plot = w - left - 70
    h = len(rows) * row_h + 10
    parts = []
    for n, (v, qid) in enumerate(rows):
        y = 5 + n * row_h
        width = max(0.0, min(100.0, v)) * plot / 100
        parts.append(_t(left - 6, y + 14, qid, "end"))
        parts.append(f'<rect x="{left}" y="{y + 2}" width="{width:.1f}" height="{row_h - 5}" '
                     f'fill="{_BLUE}"/>')  # fmt: skip
        parts.append(_t(left + width + 4, y + 14, trunc1(v) + "%"))
    return _svg(w, h, "Ganho de bytes de cada query", "".join(parts))


# ---- sections -------------------------------------------------------------------------------
def _per_query_table(queries: list[QueryResult]) -> str:
    head = (
        "<tr><th>Query</th><th>Categoria</th><th>Estratégia</th><th>Bytes original</th>"
        "<th>Bytes recomendada</th><th>% bytes</th><th>Tempo original</th>"
        "<th>Tempo recomendada</th><th>% tempo</th><th>Compactada</th><th>SQL sugerido</th></tr>"
    )
    rows = []
    for q in queries:
        c = recommended(q)
        o = q.original
        if c is None:
            rows.append(
                f"<tr><td>{_e(q.id)}</td><td>{_e(q.category or '-')}</td><td>nenhuma</td>"
                f'<td class="r">{_bytes(o.bytes_estimated)}</td><td class="r">-</td>'
                f'<td class="r">-</td><td class="r">{_secs(o.wall_time_s)}</td>'
                '<td class="r">-</td><td class="r">-</td><td></td><td></td></tr>'
            )
            continue
        cm = c.metrics or Metrics(ok=False)
        rows.append(
            f"<tr><td>{_e(q.id)}</td><td>{_e(q.category or '-')}</td>"
            f"<td>{_e(_cell(c.strategy))}</td>"
            f'<td class="r">{_bytes(o.bytes_estimated)}</td>'
            f'<td class="r">{_bytes(cm.bytes_estimated)}</td>'
            f'<td class="r">{_pct(q.bytes_reduction_pct)}</td>'
            f'<td class="r">{_secs(o.wall_time_s)}</td><td class="r">{_secs(cm.wall_time_s)}</td>'
            f'<td class="r">{_pct(q.time_reduction_pct)}</td>'
            f"<td>{'sim' if c.uses_compacted else ''}</td>"
            f"<td><details><summary>ver SQL</summary><pre>{_e(_pretty(c.sql))}</pre>"
            f"</details></td></tr>"
        )
    return f'<div class="scroll"><table>{head}{"".join(rows)}</table></div>'


def _discarded(queries: list[QueryResult]) -> str:
    rows = [(q.id, i, c) for q in queries for i, c in enumerate(q.candidates) if not c.valid]
    if not rows:
        return "<p>Nenhuma candidata descartada.</p>"
    body = "".join(
        f"<tr><td>{_e(qid)}</td><td>{_e(_cell(c.strategy))} (#{i}, {_e(_cell(c.source))})</td>"
        f"<td>{_e(_cell(c.equivalence_kind))}</td>"
        f"<td>{_e(_cell(c.equivalence_reason or '-', _MAX_REASON))}</td></tr>"
        for qid, i, c in rows
    )
    return (
        '<div class="scroll"><table><tr><th>Query</th><th>Candidata</th><th>Tipo</th>'
        f"<th>Motivo</th></tr>{body}</table></div>"
    )


def _environment(result: BenchmarkResult) -> str:
    m = result.meta
    threads = m.backend_params.get("threads")
    items = [
        f"DuckDB: {m.duckdb_version}",
        f"sqlprove: {m.sqlprove_version}",
        f"Python: {m.python_version}",
        f"Parâmetros do backend: {m.backend_params}",
        f"threads: {'padrão do DuckDB' if threads is None else threads}",
        f"repeat: {m.backend_params.get('repeat')}, warmup: {m.backend_params.get('warmup')}",
        f"seed: {m.seed}",
        f"provider: {m.provider or 'nenhum (só regras)'}",
    ]
    return "<ul>" + "".join(f"<li>{_e(i)}</li>" for i in items) + "</ul>"


def render_html(result: BenchmarkResult) -> str:
    m, s, queries = result.meta, result.summary, result.queries
    total = len(queries)
    best = {q.id: recommended(q) for q in queries}
    improved = sum(1 for q in queries if best[q.id] is not None)
    io = sum(1 for q in queries if best[q.id] is not None and q.io_improved)
    tm = sum(1 for q in queries if best[q.id] is not None and q.time_improved)
    without = min(s.improved_without_compacted, improved)
    scale = "desconhecida" if m.scale is None else _comma(f"{m.scale:g}")
    title = f"sqlprove: escala do dataset {scale}, rodada de {m.started_at[:10]}"
    ok = goal_met(improved, total)
    sv = [_savings(q) for q in queries]
    med_b, _ = _stats([b for b, _ in sv])
    med_t, _ = _stats([t for _, t in sv])

    cards = [
        _card(format_fraction(improved, total), "Queries com uma candidata equivalente e melhor."),
        _card(
            "atingida" if ok else "não atingida",
            f"Meta de {GOAL_PCT}% das queries melhoradas.",
            "ok" if ok else "bad",
        ),
        _card(
            format_fraction(io, total), "Melhoradas por bytes estimados lidos (critério estável)."
        ),
        _card(format_fraction(tm, total), "Melhoradas por tempo (oscila entre rodadas)."),
        _card(
            format_fraction(without, total),
            "Melhoradas sem usar a tabela compactada.",
        ),
        _card(med_b, "Mediana geral da economia de bytes (sem melhoria conta 0)."),
        _card(med_t, "Mediana geral da economia de tempo (sem melhoria conta 0)."),
    ]
    body = [
        f"<h1>{_e(title)}</h1>",
        '<div class="cards">' + "".join(cards) + "</div>",
        "<h2>Melhoradas e a meta</h2>",
        _goal_chart(improved, total),
        "<h2>Economia mediana por categoria</h2>",
        '<p class="note">Percentual sobre a original, truncado em 1 casa. '
        "Query sem melhoria conta 0.</p>",
        _category_chart(result),
        "<h2>Ganho de bytes por query</h2>",
        _bytes_chart(queries),
        "<h2>Por query</h2>",
        _per_query_table(queries),
        "<h2>Candidatas descartadas</h2>",
        _discarded(queries),
        "<h2>Ambiente e parâmetros</h2>",
        _environment(result),
    ]
    return _page(title, "\n".join(body))


def write_html_report(result: BenchmarkResult, out: Path) -> Path:
    """Write out/report.html (creates the folder) and return its path."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    path = out / "report.html"
    path.write_text(render_html(result), encoding="utf-8")
    return path


# ---- one query ------------------------------------------------------------------------------
def format_query_html(qr: QueryResult) -> str:
    """One QueryResult as a small HTML page; same decisions as format_query_result."""
    best = recommended(qr)
    o = qr.original
    parts = [f"<h1>{_e(qr.id)}</h1>"]
    if not o.ok:
        why = "estourou o timeout" if o.timed_out else "falhou"
        parts.append(
            f"<p><strong>Aviso:</strong> a query original {why}: "
            f"{_e(_cell(_short_error(o.error)))}. Nenhuma candidata foi avaliada. "
            "Confira se as tabelas existem no schema.</p>"
        )
        return _page(qr.id, "\n".join(parts))
    if qr.provider_error:
        parts.append(
            f"<p><strong>Aviso:</strong> o provider de candidatas falhou: "
            f"{_e(_cell(qr.provider_error))}</p>"
        )
    r = (best.metrics or Metrics(ok=False)) if best else None

    def row(name: str, a: str, b: str, g: str) -> str:
        if r is None:
            return f"<tr><td>{_e(name)}</td><td class='r'>{a}</td></tr>"
        return f"<tr><td>{_e(name)}</td><td class='r'>{a}</td><td class='r'>{b}</td><td class='r'>{g}</td></tr>"  # noqa: E501

    rb = r.bytes_estimated if r else None
    rs = r.rows_scanned if r else None
    rc = r.row_count if r else None
    rt = r.wall_time_s if r else None
    rows = [
        row("bytes_estimated", _bytes(o.bytes_estimated), _bytes(rb),
            _gain(o.bytes_estimated, rb)),
        row("linhas lidas depois do filtro empurrado (rows_scanned)", _bytes(o.rows_scanned),
            _bytes(rs), _gain(o.rows_scanned, rs)),
        row("linhas do resultado", _bytes(o.row_count), _bytes(rc), "-"),
        row("tempo", _secs(o.wall_time_s), _secs(rt), _gain(o.wall_time_s, rt)),
    ]  # fmt: skip
    head = (
        "<tr><th>Métrica</th><th>Original</th></tr>"
        if r is None
        else "<tr><th>Métrica</th><th>Original</th><th>Recomendada</th><th>Ganho</th></tr>"
    )
    if best is None:
        if not any(c.valid for c in qr.candidates):
            msg = "nenhuma candidata válida (equivalente à original) foi encontrada."
        else:
            msg = "nenhuma candidata equivalente trouxe melhoria medida. Mantenha a query original."
        parts.append(f"<p><strong>Aviso:</strong> {_e(msg)}</p>")
    parts.append(f'<div class="scroll"><table>{head}{"".join(rows)}</table></div>')
    if best is not None:
        parts.append(f"<p>Estratégia: <code>{_e(best.strategy)}</code></p>")
        parts.append(f"<p>Justificativa: {_e(best.rationale)}</p>")
        parts.append(f"<p>SQL sugerido:</p><pre>{_e(_pretty(best.sql))}</pre>")
        if o.wall_time_s is not None and o.wall_time_s < _NOISE_S:
            parts.append(
                "<p><strong>Nota:</strong> a original levou menos de 50 ms; o ganho de tempo "
                "nesse caso é ruído. Use o ganho de bytes.</p>"
            )
        if best.uses_compacted:
            parts.append(
                "<p><strong>Aviso:</strong> a SQL sugerida lê a tabela compactada; o ganho só "
                "existe se essa tabela existir no seu ambiente.</p>"
            )
    return _page(qr.id, "\n".join(parts))
