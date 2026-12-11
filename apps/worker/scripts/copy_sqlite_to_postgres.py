# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Jeffery Orazulike
"""One-off cutover copy: Hetzner SQLite files into Postgres (Neon).

    uv run python scripts/copy_sqlite_to_postgres.py worker audit.sqlite "$DATABASE_URL"
    uv run python scripts/copy_sqlite_to_postgres.py auth auth.db "$AUTH_DATABASE_URL"

The target schema must already exist: boot the worker once against DATABASE_URL (Alembic runs
at boot), and run `drizzle-kit push` against AUTH_DATABASE_URL. Each DB is copied in ONE
transaction and refused if any target table already holds rows, so a rerun can never duplicate
or half-apply. Metadata and auth rows only: these files never held PDF bytes (privacy rule).
Prints row counts, never row contents.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import click
import psycopg
from psycopg import sql

# Copy order respects foreign keys (auth: session/account reference user).
_WORKER_TABLES = (
    "api_keys",
    "audit_log",
    "rate_limit",
    "subscriptions",
    "webhook_events",
    "cycle_tiers",
    "overage_invoices",
    "pending_activations",
)
_AUTH_TABLES = ("user", "session", "account", "verification")

# The old SQLite auth schema stored drizzle `timestamp_ms` integers and `boolean` 0/1.
_AUTH_TIMESTAMPS = frozenset(
    {
        "created_at",
        "updated_at",
        "expires_at",
        "access_token_expires_at",
        "refresh_token_expires_at",
    }
)


def _ms_to_datetime(value: Any) -> Any:
    return None if value is None else datetime.fromtimestamp(int(value) / 1000, UTC)


def _no_conversion(_column: str) -> Callable[[Any], Any] | None:
    return None


def _auth_converter(column: str) -> Callable[[Any], Any] | None:
    if column in _AUTH_TIMESTAMPS:
        return _ms_to_datetime
    if column == "email_verified":
        return lambda v: None if v is None else bool(v)
    return None


def _copy(
    source: sqlite3.Connection,
    target: psycopg.Connection[Any],
    tables: tuple[str, ...],
    converter: Callable[[str], Callable[[Any], Any] | None],
) -> dict[str, int]:
    for table in tables:
        query = sql.SQL("SELECT 1 FROM {} LIMIT 1").format(sql.Identifier(table))
        if target.execute(query).fetchone() is not None:
            raise click.ClickException(
                f'Target table "{table}" already has rows. A copy must land on an empty schema. '
                "Point at a fresh database, or truncate it yourself if you mean to redo the copy."
            )
    counts: dict[str, int] = {}
    with target.transaction():
        for table in tables:
            rows = source.execute(f'SELECT * FROM "{table}"').fetchall()
            counts[table] = len(rows)
            if not rows:
                continue
            columns = list(rows[0].keys())
            convert = [converter(c) for c in columns]
            insert = sql.SQL("INSERT INTO {} ({}) VALUES ({})").format(
                sql.Identifier(table),
                sql.SQL(", ").join(sql.Identifier(c) for c in columns),
                sql.SQL(", ").join(sql.Placeholder() * len(columns)),
            )
            with target.cursor() as tcur:
                tcur.executemany(
                    insert,
                    [
                        tuple(f(v) if f else v for f, v in zip(convert, row, strict=True))
                        for row in rows
                    ],
                )
    return counts


@click.command()
@click.argument("kind", type=click.Choice(["worker", "auth"]))
@click.argument("sqlite_path", type=click.Path(exists=True, dir_okay=False))
@click.argument("postgres_url")
def main(kind: str, sqlite_path: str, postgres_url: str) -> None:
    """Copy every row of a worker or auth SQLite file into an empty Postgres schema."""
    source = sqlite3.connect(f"file:{sqlite_path}?mode=ro", uri=True)
    source.row_factory = sqlite3.Row
    if kind == "worker":
        tables, converter = _WORKER_TABLES, _no_conversion
    else:
        tables, converter = _AUTH_TABLES, _auth_converter
    try:
        with psycopg.connect(postgres_url) as target:
            counts = _copy(source, target, tables, converter)
    finally:
        source.close()
    for table, n in counts.items():
        click.echo(f"{table}: {n} rows")


if __name__ == "__main__":
    main()
