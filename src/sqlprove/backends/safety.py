"""SELECT-only validation of the SQL a backend is willing to run (first security layer).

The second layer is the connection itself (no external access, locked configuration), see
DuckDBBackend. This check exists so that a rejected statement is never sent to DuckDB.
"""

from __future__ import annotations

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

_FORBIDDEN_NAMES = (
    "Insert", "Update", "Delete", "Merge", "Create", "Drop", "Alter", "AlterTable", "Copy",
    "Command", "Set", "SetItem", "Pragma", "Attach", "Detach", "Use", "Transaction", "Commit",
    "Rollback", "TruncateTable", "Analyze", "Into", "LoadData", "Export", "Install", "Describe",
    "Show", "Cache", "Uncache", "Comment", "Grant", "Refresh", "Kill",
)  # fmt: skip
_FORBIDDEN = tuple(getattr(exp, n) for n in _FORBIDDEN_NAMES if hasattr(exp, n))
# Log and configuration functions/views: a query could clear the FileSystem log the backend
# uses to measure bytes, or read local settings.
_FORBIDDEN_FUNCS = frozenset(
    {"duckdb_logs", "truncate_duckdb_logs", "enable_logging", "disable_logging", "duckdb_settings"}
)
_ALLOWED_TOP = (exp.Select, exp.SetOperation)


def check_select_only(sql: str) -> str | None:
    """None when `sql` is exactly one SELECT (WITH, UNION/INTERSECT/EXCEPT included).

    Otherwise a message starting with "rejeitado:".
    """
    try:
        stmts = [s for s in sqlglot.parse(sql, read="duckdb") if s is not None]
    except SqlglotError as e:
        return f"rejeitado: SQL não pôde ser analisado ({str(e).splitlines()[0][:200]})"
    if not stmts:
        return "rejeitado: SQL vazio"
    if len(stmts) > 1:
        return f"rejeitado: {len(stmts)} statements; só um SELECT é permitido"
    stmt = stmts[0]
    while isinstance(stmt, exp.Subquery):  # parenthesized query
        stmt = stmt.this
    if not isinstance(stmt, _ALLOWED_TOP):
        return f"rejeitado: só SELECT é permitido (recebido {type(stmt).__name__})"
    for node in stmt.walk():
        if isinstance(node, (exp.Anonymous, exp.Table)) and node.name.lower() in _FORBIDDEN_FUNCS:
            return f"rejeitado: funcao de log ou configuracao nao permitida ({node.name})"
        if isinstance(node, _FORBIDDEN):
            return f"rejeitado: construção não permitida dentro do SELECT ({type(node).__name__})"
    return None
