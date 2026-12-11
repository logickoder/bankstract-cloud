# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Jeffery Orazulike

from __future__ import annotations

import os
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest
from click.testing import CliRunner
from scripts.copy_sqlite_to_postgres import main

from tests.conftest import Harness

_EMPTY_TABLES = (
    "audit_log",
    "rate_limit",
    "subscriptions",
    "webhook_events",
    "cycle_tiers",
    "overage_invoices",
    "pending_activations",
)


def _worker_sqlite(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE api_keys (id TEXT, name TEXT, lookup_prefix TEXT, key_hash TEXT, "
        "tier TEXT, owner TEXT, created_at TEXT, revoked_at TEXT)"
    )
    conn.execute(
        "INSERT INTO api_keys VALUES ('k1', 'ACME', '1111', 'h', 'live', 'FOO', "
        "'2026-01-01T00:00:00+00:00', NULL)"
    )
    for table in _EMPTY_TABLES:
        conn.execute(f"CREATE TABLE {table} (x TEXT)")
    conn.commit()
    conn.close()


def test_worker_copy_lands_rows_then_refuses_a_rerun(harness: Harness, tmp_path: Path) -> None:
    # The harness booted the worker, so Alembic built the target schema (the cutover order).
    state = harness.client.app.state.app_state
    state.conn.execute("DELETE FROM api_keys")  # the harness issued a test key
    source = tmp_path / "audit.sqlite"
    _worker_sqlite(source)
    url = os.environ["TEST_DATABASE_URL"]

    first = CliRunner().invoke(main, ["worker", str(source), url])

    assert first.exit_code == 0, first.output
    assert "api_keys: 1 rows" in first.output
    row = state.conn.execute("SELECT owner, tier FROM api_keys WHERE id = 'k1'").fetchone()
    assert row is not None
    assert (row["owner"], row["tier"]) == ("FOO", "live")

    rerun = CliRunner().invoke(main, ["worker", str(source), url])

    assert rerun.exit_code != 0
    assert "already has rows" in rerun.output
    n = state.conn.execute("SELECT COUNT(*) AS n FROM api_keys").fetchone()
    assert n is not None
    assert n["n"] == 1


@pytest.mark.parametrize(
    ("column", "raw", "expected"),
    [
        ("created_at", 1_767_225_600_000, datetime(2026, 1, 1, tzinfo=UTC)),
        ("expires_at", None, None),
        ("email_verified", 1, True),
        ("email_verified", 0, False),
    ],
)
def test_auth_converter_maps_sqlite_encodings(column: str, raw: object, expected: object) -> None:
    from scripts.copy_sqlite_to_postgres import _auth_converter  # pyright: ignore[reportPrivateUsage]

    convert = _auth_converter(column)
    assert convert is not None
    assert convert(raw) == expected


def test_auth_converter_passes_plain_columns_through() -> None:
    from scripts.copy_sqlite_to_postgres import _auth_converter  # pyright: ignore[reportPrivateUsage]

    assert _auth_converter("email") is None
