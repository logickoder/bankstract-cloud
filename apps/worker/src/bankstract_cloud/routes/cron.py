# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Jeffery Orazulike

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime

from fastapi import APIRouter, Depends

from ..billing_cron import run_overage_billing
from ..state import AppState, get_state, require_admin

# Scale-to-zero hosts (Cloud Run) have no process alive to run the daily in-process loops, so
# an external scheduler calls these instead (IN_PROCESS_SCHEDULERS=false). Both jobs are
# idempotent: a retried or doubled call settles nothing twice. Ops-only, kept out of the docs.
logger = logging.getLogger(__name__)

router = APIRouter(include_in_schema=False)


async def run_audit_retention(state: AppState) -> int:
    """Purge audit metadata past the retention window (NDPR storage limitation). Shared by the
    in-process sweeper and the cron route so both hosting modes purge the same way."""
    removed = await asyncio.to_thread(
        state.audit.purge_older_than, state.settings.audit_retention_days
    )
    if removed:
        logger.info("retention: purged %d audit rows", removed)
    return removed


@router.post("/v1/admin/cron/overage-billing")
async def cron_overage_billing(
    _: None = Depends(require_admin),
    state: AppState = Depends(get_state),
) -> dict[str, int]:
    results = await run_overage_billing(state, asof=datetime.now(UTC))
    return {"invoiced": len(results)}


@router.post("/v1/admin/cron/audit-retention")
async def cron_audit_retention(
    _: None = Depends(require_admin),
    state: AppState = Depends(get_state),
) -> dict[str, int]:
    return {"removed": await run_audit_retention(state)}
