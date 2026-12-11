# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Jeffery Orazulike

from __future__ import annotations

from typing import Any

import pytest

from bankstract_cloud.state import AppState
from tests.conftest import Harness


def _state(harness: Harness) -> AppState:
    return harness.client.app.state.app_state


def test_nested_transaction_is_rejected_and_outer_still_works(harness: Harness) -> None:
    conn = _state(harness).conn
    with conn:
        with pytest.raises(RuntimeError, match="Nested"), conn:
            pass
        assert conn.execute("SELECT 1 AS n").fetchone() == {"n": 1}
    assert conn.execute("SELECT 1 AS n").fetchone() == {"n": 1}


def test_failed_begin_returns_connection_to_pool(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn: Any = _state(harness).conn
    pool = conn._pool
    before = pool.get_stats().get("pool_available", 0)

    class _Boom:
        def __enter__(self) -> None:
            raise OSError("BEGIN failed")

        def __exit__(self, *_: object) -> None: ...

    import psycopg

    monkeypatch.setattr(psycopg.Connection, "transaction", lambda _self: _Boom())  # pyright: ignore[reportUnknownLambdaType]
    for _ in range(pool.max_size + 1):
        with pytest.raises(OSError), conn:
            pass
    monkeypatch.undo()
    assert pool.get_stats().get("pool_available", 0) >= before
    assert conn.execute("SELECT 1 AS n").fetchone() == {"n": 1}
