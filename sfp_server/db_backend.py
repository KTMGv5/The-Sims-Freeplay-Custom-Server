"""Dual-backend database abstraction for SFP Private Server (PostgreSQL 16 & SQLite 3).

Uses PostgreSQL via `psycopg` (`dict_row`) when `database_url` starts with
``postgresql://`` or ``postgres://``, and falls back cleanly to SQLite 3 WAL
(`sqlite3.Row`) for lightweight/hermetic unit tests when `database_url` is empty.
"""

from __future__ import annotations

import logging
import re
import sqlite3
import subprocess
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

logger = logging.getLogger("sfp.db")

try:
    import psycopg
    from psycopg.rows import dict_row as _pg_dict_row
except ImportError:  # pragma: no cover - optional in pure-sqlite test envs
    psycopg = None  # type: ignore[assignment]
    _pg_dict_row = None  # type: ignore[assignment]


_AUTOINC_RE = re.compile(r"\bINTEGER\s+PRIMARY\s+KEY\s+AUTOINCREMENT\b", re.IGNORECASE)
_REAL_RE = re.compile(r"\bREAL\b", re.IGNORECASE)
_BLOB_RE = re.compile(r"\bBLOB\b", re.IGNORECASE)


def is_postgres_url(database_url: str) -> bool:
    u = (database_url or "").strip().lower()
    return u.startswith("postgresql://") or u.startswith("postgres://")


def translate_qmark_sql(sql: str) -> str:
    """Translate SQLite ``?`` placeholders outside `'...'` literals to psycopg ``%s`` (and escape ``%``)."""
    out: list[str] = []
    in_sq = False
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        if ch == "'":
            out.append(ch)
            if in_sq and i + 1 < n and sql[i + 1] == "'":
                out.append("'")
                i += 2
                continue
            in_sq = not in_sq
            i += 1
            continue
        if not in_sq and ch == "?":
            out.append("%s")
            i += 1
            continue
        if ch == "%":
            out.append("%%")
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def translate_ddl_for_postgres(ddl_script: str) -> list[str]:
    """Convert SQLite DDL script into individual PostgreSQL statements."""
    s = _AUTOINC_RE.sub("BIGSERIAL PRIMARY KEY", ddl_script)
    s = _REAL_RE.sub("DOUBLE PRECISION", s)
    s = _BLOB_RE.sub("BYTEA", s)
    stmts: list[str] = []
    cur: list[str] = []
    in_sq = False
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if ch == "'":
            cur.append(ch)
            if in_sq and i + 1 < n and s[i + 1] == "'":
                cur.append("'")
                i += 2
                continue
            in_sq = not in_sq
        elif not in_sq and ch == ";":
            stmt = "".join(cur).strip()
            if stmt:
                stmts.append(stmt)
            cur = []
        else:
            cur.append(ch)
        i += 1
    tail = "".join(cur).strip()
    if tail:
        stmts.append(tail)
    return stmts


class DBConnection:
    """Unified synchronous DB connection wrapper (`sqlite3` or `psycopg`)."""

    def __init__(self, db_path: Path, database_url: str = "") -> None:
        self.db_path = db_path
        self.database_url = (database_url or "").strip()
        self.backend: str = "postgresql" if is_postgres_url(self.database_url) else "sqlite"
        self._tx_depth = 0
        self._tx_used = False  # a statement has run in the current transaction

        if self.backend == "postgresql":
            if psycopg is None:
                raise RuntimeError("psycopg is required when SFP_DATABASE_URL is set")
            self._conn = self._connect_pg()
        else:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
            self._conn.row_factory = sqlite3.Row
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute("PRAGMA busy_timeout=5000")
            self._conn.execute("PRAGMA cache_size=-32000")
            self._conn.execute("PRAGMA temp_store=MEMORY")
            self._conn.execute("PRAGMA mmap_size=67108864")

    def _connect_pg(self) -> Any:
        return psycopg.connect(
            self.database_url,
            row_factory=_pg_dict_row,
            autocommit=False,
        )

    def _ensure_pg(self) -> None:
        """Reconnect if the PostgreSQL connection is closed (psycopg also reports a broken one as closed)."""
        if self.backend == "postgresql" and self._conn.closed:
            self._conn = self._connect_pg()

    def __enter__(self) -> "DBConnection":
        self._ensure_pg()
        if self._tx_depth == 0:
            self._tx_used = False
        self._tx_depth += 1
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        # Not psycopg's own `with conn:`, which also closes the connection after every transaction.
        # As with sqlite3, an inner block commits (or rolls back) everything done so far.
        self._tx_depth -= 1
        self._tx_used = False
        if self.backend == "postgresql" and self._conn.closed:
            if exc_type is None:
                raise psycopg.OperationalError("PostgreSQL connection lost before commit")
            return
        if exc_type is None:
            self._conn.commit()
            return
        try:
            self._conn.rollback()
        except Exception as exc:
            logger.warning("Rollback failed: %s", exc)

    def _run_pg(self, run: Callable[[Any], Any]) -> Any:
        """Run `run(connection)`, reconnecting once if the connection dropped and no work would be lost."""
        self._ensure_pg()
        try:
            res = run(self._conn)
        except (psycopg.OperationalError, psycopg.InterfaceError):
            if self._tx_depth and self._tx_used:
                raise
            logger.warning("PostgreSQL connection dropped; reconnecting once")
            try:
                self._conn.close()
            except Exception:
                pass
            self._conn = self._connect_pg()
            res = run(self._conn)
        self._tx_used = True
        return res

    def execute(self, sql: str, params: Sequence[Any] | tuple[Any, ...] = ()) -> Any:
        if self.backend == "sqlite":
            return self._conn.execute(sql, tuple(params))
        pg_sql = translate_qmark_sql(sql)
        return self._run_pg(lambda conn: conn.execute(pg_sql, tuple(params)))

    def executemany(self, sql: str, seq_of_params: Iterable[Sequence[Any]]) -> Any:
        items = [tuple(p) for p in seq_of_params]
        if self.backend == "sqlite":
            return self._conn.executemany(sql, items)
        pg_sql = translate_qmark_sql(sql)

        def run(conn: Any) -> Any:
            cur = conn.cursor()
            cur.executemany(pg_sql, items)
            return cur

        return self._run_pg(run)

    def execute_ddl(self, ddl_script: str) -> None:
        self._ensure_pg()
        if self.backend == "sqlite":
            self._conn.executescript(ddl_script)
            return
        for stmt in translate_ddl_for_postgres(ddl_script):
            self._conn.execute(stmt)

    def close(self) -> None:
        self._conn.close()

    def table_columns(self, table_name: str) -> set[str]:
        clean = re.sub(r"[^a-zA-Z0-9_]", "", table_name)
        if self.backend == "sqlite":
            rows = self.execute(f"PRAGMA table_info({clean})").fetchall()
            return {str(r["name"]) for r in rows}
        rows = self.execute(
            "SELECT column_name AS name FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND table_name = ?",
            (clean,),
        ).fetchall()
        return {str(r["name"]) for r in rows}

    def add_column_if_missing(self, table: str, col: str, col_def: str) -> None:
        clean_tbl = re.sub(r"[^a-zA-Z0-9_]", "", table)
        clean_col = re.sub(r"[^a-zA-Z0-9_]", "", col)
        if clean_col in self.table_columns(clean_tbl):
            return
        ddl_def = col_def
        if self.backend == "postgresql":
            ddl_def = _REAL_RE.sub("DOUBLE PRECISION", _BLOB_RE.sub("BYTEA", ddl_def))
        self.execute(f"ALTER TABLE {clean_tbl} ADD COLUMN {clean_col} {ddl_def}")

    def sync_sequences(self, serial_tables: Sequence[tuple[str, str]]) -> None:
        """Align PostgreSQL BIGSERIAL sequences with MAX(pk) after explicit IDs or migration."""
        if self.backend != "postgresql":
            return
        with self:
            for tbl, col in serial_tables:
                row = self.execute(f"SELECT COALESCE(MAX({col}), 0) AS mx FROM {tbl}").fetchone()
                mx = int(row["mx"]) if row else 0
                if mx > 0:
                    self.execute(
                        "SELECT setval(pg_get_serial_sequence(?, ?), ?, true)",
                        (tbl, col, mx),
                    )
                else:
                    self.execute(
                        "SELECT setval(pg_get_serial_sequence(?, ?), 1, false)",
                        (tbl, col),
                    )

    def db_size_bytes(self) -> int:
        if self.backend == "sqlite":
            total = 0
            for suffix in ("", "-wal", "-shm"):
                p = Path(str(self.db_path) + suffix)
                if p.is_file():
                    try:
                        total += p.stat().st_size
                    except OSError:
                        pass
            return total
        row = self.execute("SELECT pg_database_size(current_database()) AS sz").fetchone()
        return int(row["sz"]) if row else 0

    def vacuum(self) -> None:
        if self.backend == "sqlite":
            self._conn.execute("VACUUM")
            self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            return
        self._ensure_pg()
        prev_ac = bool(getattr(self._conn, "autocommit", False))
        try:
            self._conn.rollback()
        except Exception:
            pass
        try:
            self._conn.autocommit = True
            self._conn.execute("VACUUM ANALYZE")
        finally:
            self._conn.autocommit = prev_ac

    def export_backup(self, dest_path: Path) -> str:
        """Write a consistent database backup (`sfp_server.db` or `sfp_private.sql`) and return filename."""
        if self.backend == "sqlite":
            out = dest_path / "sfp_server.db"
            src_conn = sqlite3.connect(str(self.db_path), timeout=30.0)
            dst_conn = sqlite3.connect(str(out))
            try:
                src_conn.backup(dst_conn)
            finally:
                dst_conn.close()
                src_conn.close()
            return "sfp_server.db"

        out = dest_path / "sfp_private.sql"
        proc = subprocess.run(
            [
                "pg_dump",
                "--no-owner",
                "--no-privileges",
                "--format=plain",
                f"--file={out}",
                self.database_url,
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0 or not out.is_file():
            raise RuntimeError(f"pg_dump failed: {proc.stderr.strip()}")
        return "sfp_private.sql"
