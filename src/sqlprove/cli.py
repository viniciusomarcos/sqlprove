"""Command line interface."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, NoReturn

import typer

app = typer.Typer(help="sqlprove: SQL optimizer with measured proof of gain.", no_args_is_help=True)


def _fail(msg: str) -> NoReturn:
    typer.echo(f"erro: {msg}", err=True)
    raise typer.Exit(2)


def _need_dir(data: Path) -> None:
    if not Path(data).is_dir():
        _fail(f"pasta de dados nao encontrada: {data}; rode sqlprove datagen")


@app.command()
def datagen(
    scale: Annotated[float, typer.Option(help="TPC-H-like scale factor.")] = 0.1,
    out: Annotated[Path, typer.Option(help="Output folder.")] = Path("data"),
    seed: Annotated[int, typer.Option(help="Random seed.")] = 42,
) -> None:
    """Generate the partitioned Parquet dataset."""
    from sqlprove import datagen as dg

    dg.generate(scale, out, seed)


@app.command()
def bench(
    queries: Annotated[Path, typer.Option()] = Path("queries"),
    data: Annotated[Path, typer.Option()] = Path("data"),
    out: Annotated[Path, typer.Option()] = Path("reports"),
    jobs: Annotated[int, typer.Option()] = 2,
    timeout: Annotated[int, typer.Option(help="Per-query timeout in seconds.")] = 60,
    memory_limit: Annotated[str, typer.Option()] = "2GB",
    repeat: Annotated[int, typer.Option()] = 3,
    threads: Annotated[int | None, typer.Option(help="DuckDB threads (default: DuckDB's).")] = None,
    warmup: Annotated[int, typer.Option(help="Warm-up runs before the timed ones.")] = 1,
) -> None:
    """Run the whole catalog and write results.json, report.md, report.html and savings.png."""
    from sqlprove import benchmark, html_report, report
    from sqlprove.catalog import CatalogError

    _need_dir(data)
    try:
        result = benchmark.run_benchmark(
            queries,
            data,
            jobs=jobs,
            timeout_s=timeout,
            memory_limit=memory_limit,
            repeat=repeat,
            warmup=warmup,
            threads=threads,
        )
    except (FileNotFoundError, CatalogError) as e:
        _fail(str(e))
    benchmark.write_results_json(result, out)
    report.write_reports(result, out)
    html_report.write_html_report(result, out)
    improved = sum(1 for q in result.queries if report.recommended(q) is not None)
    typer.echo(f"Melhoradas: {report.format_fraction(improved, len(result.queries))}. Saida: {out}")


@app.command()
def analyze(
    path: Annotated[Path, typer.Argument(help="A .sql file.")],
    data: Annotated[Path, typer.Option()] = Path("data"),
    format: Annotated[str, typer.Option(help="markdown, json or html.")] = "markdown",
    memory_limit: Annotated[str, typer.Option()] = "2GB",
    threads: Annotated[int | None, typer.Option(help="DuckDB threads (default: DuckDB's).")] = None,
) -> None:
    """Analyze one .sql file and print the result."""
    from sqlprove import benchmark

    if format not in ("markdown", "json", "html"):
        _fail(f"formato invalido: {format!r} (use markdown, json ou html)")
    _need_dir(data)
    if not path.is_file():
        _fail(f"arquivo SQL nao encontrado: {path}")
    typer.echo(benchmark.analyze(path, data, format, memory_limit=memory_limit, threads=threads))


@app.command()
def report(
    results: Annotated[Path, typer.Option(help="A results.json saved by bench.")],
    out: Annotated[Path, typer.Option(help="Folder for report.html.")] = Path("reports"),
) -> None:
    """Write report.html from a saved results.json (runs nothing)."""
    from pydantic import ValidationError

    from sqlprove import html_report
    from sqlprove.benchmark import BenchmarkResult

    if not Path(results).is_file():
        _fail(f"results.json nao encontrado: {results}; rode sqlprove bench")
    try:
        result = BenchmarkResult.model_validate_json(Path(results).read_text(encoding="utf-8"))
    except (ValidationError, ValueError, OSError) as e:
        _fail(f"results.json invalido: {results} ({type(e).__name__}); rode sqlprove bench")
    path = html_report.write_html_report(result, out)
    typer.echo(f"Relatorio: {path}")


@app.command("pr-comment")
def pr_comment(
    base: Annotated[str, typer.Option(help="Base commit.")],
    head: Annotated[str, typer.Option(help="Head commit.")],
    data: Annotated[Path, typer.Option()] = Path("data"),
    memory_limit: Annotated[str, typer.Option()] = "2GB",
    threads: Annotated[int | None, typer.Option(help="DuckDB threads (default: DuckDB's).")] = None,
) -> None:
    """Print the PR comment body for the .sql files changed between base and head."""
    from sqlprove import github

    try:
        body = github.pr_comment(base, head, data, memory_limit=memory_limit, threads=threads)
    except github.PrCommentError as e:
        _fail(str(e))
    typer.echo(body)
