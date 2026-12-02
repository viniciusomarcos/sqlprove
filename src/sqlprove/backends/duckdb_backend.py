"""DuckDB backend over Parquet files."""

from __future__ import annotations

import json
import shutil
import statistics
import tempfile
import threading
import time
import warnings
from pathlib import Path

import duckdb
import pyarrow as pa

from sqlprove import metrics
from sqlprove.backends.plan import Layout, build_plan_stats, parse_log
from sqlprove.backends.results import result_hash
from sqlprove.backends.safety import check_select_only
from sqlprove.datasets import TABLES, TableSchema, create_views, describe_schema
from sqlprove.metrics import PlanStats, RunResult


class _Timeout(Exception):
    pass


def _q(path: Path | str) -> str:
    return "'" + str(path).replace("'", "''") + "'"


class DuckDBBackend:
    """Runs SELECT statements over the Parquet dataset and measures them.

    One DuckDB connection per instance, created in the constructor. The instance is NOT
    thread-safe and must not be shared between threads (one backend per worker). Use it as a
    context manager or call `close()`.

    Access control (after the views exist): only the data folder and a private temp folder
    are in `allowed_directories`, `enable_external_access=false`, extension autoinstall and
    autoload are off and `lock_configuration=true`. Together with the SELECT-only check
    (sqlglot, see safety.py) a query cannot read other files, write, attach, install or change
    settings. The FileSystem log is enabled before the lock (it cannot be toggled after), so it
    stays on during timed runs; it is truncated before each execution.
    """

    def __init__(
        self,
        data_dir: Path,
        *,
        memory_limit: str = "2GB",
        threads: int | None = None,
        repeat: int = 3,
        warmup: int = 1,
        timeout_s: int = 60,
    ) -> None:
        if repeat < 1 or warmup < 0:
            raise ValueError("repeat deve ser >= 1 e warmup >= 0")
        self.data_dir = Path(data_dir)
        self.memory_limit = memory_limit
        self.threads = threads
        self.repeat = repeat
        self.warmup = warmup
        self.timeout_s = timeout_s
        self._lock = threading.Lock()
        self._active: object | None = None
        self._fired = False
        self._tmp = Path(tempfile.mkdtemp(prefix="sqlprove_"))
        self._layout = Layout(self.data_dir, list(TABLES))
        self.con = duckdb.connect()
        try:
            self.con.execute(f"SET memory_limit={_q(memory_limit)}")
            if threads is not None:
                self.con.execute(f"SET threads={int(threads)}")
            self.con.execute(f"SET temp_directory={_q(self._tmp.as_posix())}")
            create_views(self.con, self.data_dir)
            self.con.execute("SET enable_external_file_cache=false")  # every read reaches the log
            self.con.execute("CALL enable_logging('FileSystem')")
            base = self.data_dir.resolve().as_posix()
            self.con.execute(f"SET allowed_directories=[{_q(base)}, {_q(self._tmp.as_posix())}]")
            self.con.execute("SET enable_external_access=false")
            self.con.execute("SET autoinstall_known_extensions=false")
            self.con.execute("SET autoload_known_extensions=false")
            self.con.execute("SET lock_configuration=true")
        except Exception:
            self.close()
            raise

    # ---- metadata -------------------------------------------------------------------
    @property
    def version(self) -> str:
        return duckdb.__version__

    def params(self) -> dict[str, object]:
        return {
            "memory_limit": self.memory_limit,
            "threads": self.threads,
            "repeat": self.repeat,
            "warmup": self.warmup,
            "timeout": self.timeout_s,
        }

    def close(self) -> None:
        con = getattr(self, "con", None)
        if con is not None:
            try:
                con.close()
            except Exception:
                pass
            self.con = None
        shutil.rmtree(self._tmp, ignore_errors=True)

    def __enter__(self) -> DuckDBBackend:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def schema(self) -> dict[str, TableSchema]:
        """Schemas of the views over the data folder (see sqlprove.datasets.describe_schema)."""
        return describe_schema(self.con)

    # ---- execution ------------------------------------------------------------------
    def _execute(self, sql: str, timeout_s: float) -> tuple[pa.Table, float]:
        """One execution with its own timeout. Returns (result, seconds). Raises _Timeout."""
        token = object()
        self._fired = False

        def fire() -> None:
            with self._lock:
                if self._active is token:
                    self._fired = True
                    self.con.interrupt()

        timer = threading.Timer(timeout_s, fire)
        with self._lock:
            self._active = token
        timer.start()
        t0 = time.perf_counter()
        try:
            with warnings.catch_warnings():  # "extra copy" advice does not apply to EXPLAIN
                warnings.simplefilter("ignore", UserWarning)
                table = self.con.execute(sql).to_arrow_table()
            elapsed = time.perf_counter() - t0
            err: Exception | None = None
        except Exception as e:  # noqa: BLE001
            table, elapsed, err = None, 0.0, e
        finally:
            timer.cancel()
            with self._lock:
                self._active = None
        if err is not None:
            if self._fired:
                raise _Timeout from err
            raise err
        if self._fired:  # interrupt landed after the query finished: clear a pending flag
            try:
                self.con.execute("SELECT 1").fetchall()
            except Exception:  # noqa: BLE001
                pass
            raise _Timeout
        return table, elapsed

    def run(self, sql: str, *, timeout_s: int) -> RunResult:
        """Run `sql` (one SELECT only). `timeout_s` applies to each execution.

        `warmup` untimed runs, then `repeat` timed ones; wall_time_s is their median. The
        plan comes from a separate explain_analyze execution (same timeout), so measuring
        bytes never inflates the timings. Never raises: errors come back as ok=False.
        """
        rejected = check_select_only(sql)
        if rejected:
            return RunResult(sql=sql, ok=False, error=rejected)
        times: list[float] = []
        first: pa.Table | None = None
        try:
            for _ in range(self.warmup):
                self._clear_log()
                self._execute(sql, timeout_s)
            for i in range(self.repeat):
                self._clear_log()
                table, elapsed = self._execute(sql, timeout_s)
                times.append(elapsed)
                if i == 0:
                    first = table
        except _Timeout:
            return RunResult(
                sql=sql,
                ok=False,
                timed_out=True,
                error=f"timeout: execução passou de {timeout_s}s",
                wall_times_s=times,
            )
        except Exception as e:  # noqa: BLE001
            err = f"{type(e).__name__}: {e}"
            return RunResult(sql=sql, ok=False, error=err, wall_times_s=times)
        assert first is not None
        res = RunResult(
            sql=sql,
            ok=True,
            wall_times_s=times,
            wall_time_s=statistics.median(times),
            row_count=first.num_rows,
            columns=list(first.schema.names),
            dtypes=[str(t) for t in first.schema.types],
            result_hash=result_hash(first),
        )
        if first.num_rows <= metrics.MAX_COMPARE_ROWS:
            res.table = first
        del first
        try:
            res.plan = self._explain(sql, timeout_s)
        except Exception:  # noqa: BLE001  (plan is best effort; timings and hash stand)
            res.plan = None
        return res

    # ---- plan -----------------------------------------------------------------------
    def _clear_log(self) -> None:
        self.con.execute("CALL truncate_duckdb_logs()")

    def _log_messages(self) -> list[str]:
        rows = self.con.execute("SELECT message FROM duckdb_logs WHERE type='FileSystem'")
        return [r[0] for r in rows.fetchall()]

    def explain_analyze(self, sql: str) -> PlanStats:
        """Scan statistics of `sql`, measured with EXPLAIN (ANALYZE, FORMAT JSON).

        Meaning of the fields: see PlanStats. How bytes_estimated is attributed to scan
        operators and its limits: see sqlprove.backends.plan. Uses the constructor timeout_s.
        Raises ValueError("rejeitado: ...") for non-SELECT SQL, TimeoutError on timeout.
        """
        rejected = check_select_only(sql)
        if rejected:
            raise ValueError(rejected)
        try:
            return self._explain(sql, self.timeout_s)
        except _Timeout as e:
            raise TimeoutError(f"explain_analyze passou de {self.timeout_s}s") from e

    def _explain(self, sql: str, timeout_s: float) -> PlanStats:
        body = sql.strip().rstrip(";")
        # 1) plan only: which files are opened just to bind the views (schema inference)
        self._clear_log()
        self.con.execute(f"EXPLAIN {body}\n").fetchall()
        bind_paths, _ = parse_log(self._log_messages())
        # 2) real execution with profiling
        self._clear_log()
        table, _ = self._execute(f"EXPLAIN (ANALYZE, FORMAT JSON) {body}\n", timeout_s)
        profile = json.loads(table.column(1)[0].as_py())
        read_paths, bytes_read = parse_log(self._log_messages())
        return build_plan_stats(profile, self._layout, read_paths, bytes_read, bind_paths)
