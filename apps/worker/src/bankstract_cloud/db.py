# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Jeffery Orazulike

from __future__ import annotations

import functools
import sys
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import Any, Protocol

import psycopg
from alembic import command
from alembic.config import Config
from psycopg.rows import DictRow, dict_row
from psycopg_pool import ConnectionPool

# Audit, API keys, rate-limit counters, and subscription state share one Postgres DB
# (DATABASE_URL). NONE of these tables hold PDF payload data (Directive 1): metadata and auth
# material only. Schema is owned by Alembic (no ORM).

_MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"

Row = Mapping[str, Any]
IntegrityError = psycopg.IntegrityError


class DBCursor(Protocol):
    @property
    def rowcount(self) -> int: ...
    def fetchone(self) -> Any: ...
    def fetchall(self) -> list[Any]: ...


class DBConnection(Protocol):
    """What repositories use. `with conn:` is one atomic transaction; a bare execute commits on
    its own. Safe to call from any thread."""

    def execute(self, sql: str, parameters: Sequence[Any] = (), /) -> DBCursor: ...
    def close(self) -> None: ...
    def __enter__(self) -> Any: ...
    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
        /,
    ) -> Any: ...


@dataclass(frozen=True)
class _BufferedCursor:
    rowcount: int
    rows: list[DictRow]

    def fetchone(self) -> DictRow | None:
        return self.rows[0] if self.rows else None

    def fetchall(self) -> list[DictRow]:
        return self.rows


class _PgConnection:
    # Pooled and autocommit: a bare execute borrows a connection for one statement, so reads
    # never sit idle-in-transaction (which pins snapshots and keeps serverless Postgres awake).
    # `with conn:` pins one pooled connection to this thread for a real transaction.

    def __init__(self, pool: ConnectionPool[psycopg.Connection[DictRow]]) -> None:
        self._pool = pool
        self._local = threading.local()

    def execute(self, sql: str, parameters: Sequence[Any] = (), /) -> _BufferedCursor:
        pinned: psycopg.Connection[DictRow] | None = getattr(self._local, "conn", None)
        if pinned is not None:
            return self._run(pinned, sql, parameters)
        with self._pool.connection() as conn:
            return self._run(conn, sql, parameters)

    @staticmethod
    def _run(
        conn: psycopg.Connection[DictRow], sql: str, parameters: Sequence[Any]
    ) -> _BufferedCursor:
        cur = conn.execute(_pg_sql(sql), parameters)
        rows = cur.fetchall() if cur.description is not None else []
        return _BufferedCursor(rowcount=cur.rowcount, rows=rows)

    def close(self) -> None:
        self._pool.close()

    def __enter__(self) -> _PgConnection:
        if getattr(self._local, "conn", None) is not None:
            raise RuntimeError("Nested `with conn:` on one thread. Transactions do not nest here.")
        cm = self._pool.connection()
        conn = cm.__enter__()
        tx = conn.transaction()
        try:
            tx.__enter__()
        except BaseException:
            cm.__exit__(*sys.exc_info())  # return the connection to the pool
            raise
        self._local.conn, self._local.cm, self._local.tx = conn, cm, tx
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
        /,
    ) -> None:
        cm, tx = self._local.cm, self._local.tx
        del self._local.conn, self._local.cm, self._local.tx
        try:
            tx.__exit__(exc_type, exc_val, exc_tb)
        finally:
            cm.__exit__(exc_type, exc_val, exc_tb)


@functools.lru_cache(maxsize=256)
def _pg_sql(sql: str) -> bytes:
    # Repositories write qmark SQL; psycopg takes %s. Statements are fixed strings, so cache.
    return sql.replace("?", "%s").encode()


def sqlalchemy_url(database_url: str) -> str:
    for prefix in ("postgres://", "postgresql://"):
        if database_url.startswith(prefix):
            return "postgresql+psycopg://" + database_url[len(prefix) :]
    return database_url


def _require(database_url: str) -> str:
    if not database_url:
        raise RuntimeError(
            "DATABASE_URL is not set. The worker stores keys, audit and billing state in "
            "Postgres. Set DATABASE_URL (local: docker compose -f infra/docker-compose.yml up db)."
        )
    return database_url


def _check_connection(conn: psycopg.Connection[DictRow]) -> None:
    # ConnectionPool.check_connection is typed for TupleRow pools; this is the same probe.
    conn.execute("SELECT 1")


def connect(database_url: str, *, pool_size: int = 4) -> DBConnection:
    pool = ConnectionPool(
        _require(database_url),
        connection_class=psycopg.Connection[DictRow],
        kwargs={"row_factory": dict_row, "autocommit": True},
        min_size=1,
        max_size=pool_size,
        # Serverless Postgres (Neon) suspends idle compute and drops pooled SSL connections.
        # Check each connection on checkout (one round trip) and retire idle ones before Neon's
        # 5-minute suspend, so a request never inherits a dead socket.
        check=_check_connection,
        max_idle=240,
        open=True,
    )
    return _PgConnection(pool)


def run_migrations(database_url: str) -> None:
    # `upgrade head` is idempotent: it builds a fresh DB from the baseline and applies only
    # new revisions on an existing one. Runs at worker boot before the app opens its handle.
    cfg = Config()
    cfg.set_main_option("script_location", str(_MIGRATIONS_DIR))
    cfg.set_main_option("sqlalchemy.url", sqlalchemy_url(_require(database_url)))
    command.upgrade(cfg, "head")
