# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Jeffery Orazulike

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from tests.conftest import Harness, auth_header

_CRON_PATHS = ["/v1/admin/cron/overage-billing", "/v1/admin/cron/audit-retention"]


@pytest.mark.parametrize("path", _CRON_PATHS)
def test_cron_requires_admin_token(harness: Harness, path: str) -> None:
    assert harness.client.post(path).status_code == 401
    assert harness.client.post(path, headers=auth_header(harness.test_key)).status_code == 401


def test_audit_retention_purges_old_rows(harness: Harness) -> None:
    state = harness.client.app.state.app_state
    old_ts = datetime.now(UTC) - timedelta(days=state.settings.audit_retention_days + 1)
    state.conn.execute(
        "INSERT INTO audit_log (id, timestamp, api_key_id, filename, byte_count, "
        "parser_detected, success, error_class) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        ("old-row", old_ts.isoformat(), "k", None, 1, None, 1, None),
    )

    res = harness.client.post(
        "/v1/admin/cron/audit-retention", headers=auth_header(harness.admin_token)
    )

    assert res.status_code == 200
    assert res.json() == {"removed": 1}


def test_overage_billing_runs_and_is_idempotent(harness: Harness) -> None:
    # No billable owners in a fresh DB: the run succeeds, invoices nothing, and a retry is safe.
    for _ in range(2):
        res = harness.client.post(
            "/v1/admin/cron/overage-billing", headers=auth_header(harness.admin_token)
        )
        assert res.status_code == 200
        assert res.json() == {"invoiced": 0}
