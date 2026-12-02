"""Build the PR comment body. Needs the `git` executable and a repository with both commits."""

from __future__ import annotations

import subprocess
from pathlib import Path

from sqlprove.backends.duckdb_backend import DuckDBBackend
from sqlprove.backends.safety import check_select_only
from sqlprove.benchmark import evaluate_sql
from sqlprove.datasets import TABLES
from sqlprove.report import format_query_result

# Hidden first line of the comment. The action searches existing comments for this exact
# text: found -> update that comment, not found -> create one. Used by action.yml too.
MARKER = "<!-- sqlprove-pr-comment -->"
MAX_COMMENT_CHARS = 65_536  # GitHub's limit for a comment body


class PrCommentError(Exception):
    """Bad input (not a repository, unknown commit, missing data folder)."""


def _git(repo: Path, *args: str) -> bytes:
    try:
        p = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=False)
    except FileNotFoundError as e:
        raise PrCommentError("o executavel git nao foi encontrado") from e
    if p.returncode != 0:
        err = p.stderr.decode("utf-8", "replace").strip().splitlines()
        raise PrCommentError(f"git {args[0]} falhou: {err[-1] if err else p.returncode}")
    return p.stdout


def changed_sql_files(base: str, head: str, repo: Path = Path()) -> list[str]:
    """Paths of .sql files added, modified or renamed (new name) from `base` to `head`.

    Three-dot diff (merge-base to head), the same set the pull request page shows. `-z`
    keeps names with spaces or accents intact. Deleted files are left out.
    """
    repo = Path(repo)
    if not repo.is_dir():
        raise PrCommentError(f"repositorio nao encontrado: {repo}")
    for ref, label in ((base, "--base"), (head, "--head")):
        if ref.startswith("-"):
            raise PrCommentError(f"{label} invalido: {ref!r}")
        try:
            _git(repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
        except PrCommentError as e:
            raise PrCommentError(f"{label} nao e um commit deste repositorio: {ref}") from e
    out = _git(
        repo, "diff", "--name-only", "-z", "-M", "--diff-filter=AMR", f"{base}...{head}", "--"
    )
    names = [n.decode("utf-8", "replace") for n in out.split(b"\0") if n]
    return sorted(n for n in names if n.lower().endswith(".sql"))


def _truncate_notice(skipped: int) -> str:
    return (
        f"> **Aviso:** o comentario chegou ao limite de tamanho; {skipped} arquivo(s) "
        "ficaram de fora. Rode `sqlprove analyze <arquivo> --data data` para ver cada um."
    )


def pr_comment(
    base: str,
    head: str,
    data: Path,
    *,
    repo: Path = Path(),
    memory_limit: str = "2GB",
    threads: int | None = None,
    max_chars: int = MAX_COMMENT_CHARS,
) -> str:
    """Comment body for the .sql files changed between `base` and `head`.

    Files are read from the `head` commit, not from disk, and identified by their path.
    A .sql that is not a single SELECT is skipped with a one-line note.
    """
    data = Path(data)
    if not data.is_dir():
        raise PrCommentError(f"pasta de dados nao encontrada: {data}; rode sqlprove datagen")
    files = changed_sql_files(base, head, repo)

    tables = ", ".join(sorted(TABLES))
    footer = (
        "---\n_A medicao usa o dataset sintetico local do sqlprove (nao os seus dados "
        f"reais). Tabelas: {tables}._"
    )
    title = f"{MARKER}\n## sqlprove: analise das queries alteradas\n"
    if not files:
        return (
            f"{title}\nNenhum arquivo `.sql` foi adicionado, alterado ou renomeado.\n\n{footer}\n"
        )

    sections: list[str] = []
    backend: DuckDBBackend | None = None
    try:
        for path in files:
            sql = _git(Path(repo), "show", f"{head}:{path}").decode("utf-8", "replace")
            rejected = check_select_only(sql)
            if rejected is not None:
                sections.append(f"### {path}\n\nPulado: {rejected}\n")
                continue
            if backend is None:
                backend = DuckDBBackend(data, memory_limit=memory_limit, threads=threads)
            qr = evaluate_sql(backend, sql, query_id=path)
            sections.append(format_query_result(qr))
    finally:
        if backend is not None:
            backend.close()

    reserve = len(footer) + len(_truncate_notice(len(sections))) + 16
    body = title
    used = 0
    for s in sections:
        if len(body) + len(s) + 1 + reserve > max_chars:
            break
        body += "\n" + s
        used += 1
    if used < len(sections):
        body += "\n" + _truncate_notice(len(sections) - used) + "\n"
    return f"{body}\n{footer}\n"
