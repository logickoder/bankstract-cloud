# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Jeffery Orazulike

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

import httpx
import psycopg
import pytest
from bankstract import ParseResult, ProgressCallback, ProgressEvent, Transaction
from fastapi.testclient import TestClient

from bankstract_cloud.engine import IsolationLimits
from tests.fixtures import MINIMAL_PDF

# The engine's own committed encrypted fixture, fetched at test time (never vendored,
# no bank PDFs in this repo). Mirrors how the demo consumes engine sample fixtures.
_ENCRYPTED_PDF_URL = "https://raw.githubusercontent.com/logickoder/bankstract/main/tests/fixtures/encrypted_sample.pdf"


@pytest.fixture(scope="session")
def encrypted_pdf(request: pytest.FixtureRequest) -> bytes:
    # Cache to the gitignored .pytest_cache dir: download once, reuse across runs.
    cache_path = request.config.cache.mkdir("bankstract_fixtures") / "encrypted_sample.pdf"
    if cache_path.exists():
        return cache_path.read_bytes()
    try:
        resp = httpx.get(_ENCRYPTED_PDF_URL, timeout=15.0, follow_redirects=True)
        resp.raise_for_status()
    except Exception as exc:  # network-gated integration fixture
        pytest.skip(f"encrypted fixture unavailable (offline?): {exc}")
    cache_path.write_bytes(resp.content)
    return resp.content


DEMO_KEY = "bsk_test_demo_anonymous_key"
ADMIN_TOKEN = "admin-secret-token"
PAYSTACK_SECRET = "sk_test_paystack_dummy"  # signs webhook fixtures; never a real key
PAYSTACK_PLAN_STARTER = "PLN_starter_test"
PAYSTACK_PLAN_STARTER_ANNUAL = "PLN_starter_annual_test"
MAX_BYTES = 2000
# What the routes pass the engine from Settings. Direct engine.* calls in tests take it explicitly.
LIMITS = IsolationLimits(timeout_seconds=60.0, memory_mb=1024)


def empty_parse_result() -> ParseResult:
    """Zero-row ParseResult for fakes of bankstract.parse. Zero header totals give the real
    reconcile_result() evidence to pass (totals passed, row_wise not_available); with no
    totals it would raise the no-evidence ReconciliationError."""
    return ParseResult(total_credit=Decimal("0"), total_debit=Decimal("0"))


def txn(
    balance: str | None = "600.00",
    *,
    credit: str = "0",
    debit: str = "0",
    has_time: bool = True,
    date: datetime = datetime(2026, 1, 5, 9, 30),
    narration: str = "FOO TRANSFER",
) -> Transaction:
    """Synthetic engine Transaction (fixture rule: FOO / ACME, round amounts)."""
    return Transaction(
        date=date,
        narration=narration,
        credit=Decimal(credit),
        debit=Decimal(debit),
        balance=None if balance is None else Decimal(balance),
        reference="REF1",
        has_time=has_time,
    )


def fake_parse(
    *events: tuple[str, int, int], result: ParseResult | None = None
) -> Callable[..., ParseResult]:
    """Stand-in for bankstract.parse: fires `events` on the callback, then returns `result`
    (default empty_parse_result()). The real reconcile_result still runs on what it returns."""

    def _impl(
        source: object,
        *,
        bank: str | None = None,
        progress_callback: ProgressCallback | None = None,
        **_isolation: object,
    ) -> ParseResult:
        if progress_callback is not None:
            for stage, current, total in events:
                progress_callback(ProgressEvent(stage=stage, current=current, total=total))
        return result if result is not None else empty_parse_result()

    return _impl


def owner_test_key(harness: Harness, owner: str = "t") -> str:
    """Mint a fresh test-tier key for `owner` (free-cap counts are per owner)."""
    return harness.client.app.state.app_state.keystore.issue("t", "test", owner=owner).raw_key  # pyright: ignore[reportUnknownMemberType]


def audit_rows(harness: Harness) -> list[Any]:
    """Every audit_log row, oldest first."""
    state = harness.client.app.state.app_state  # pyright: ignore[reportUnknownMemberType]
    return list(state.conn.execute("SELECT * FROM audit_log ORDER BY timestamp").fetchall())


def auth_header(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


def pdf_upload(data: bytes = MINIMAL_PDF) -> dict[str, tuple[str, bytes, str]]:
    return {"pdf": ("statement.pdf", data, "application/pdf")}


@dataclass
class Harness:
    client: TestClient
    test_key: str  # tier="test", not billable
    demo_key: str  # tier="anonymous"
    admin_token: str  # gates /v1/keys
    paystack_secret: str  # signs webhook fixtures (HMAC-SHA512)


def _make_harness(monkeypatch: pytest.MonkeyPatch, *, admin_token: str) -> Iterator[Harness]:
    monkeypatch.setenv("DEMO_API_KEY", DEMO_KEY)
    monkeypatch.setenv("ADMIN_API_TOKEN", admin_token)
    monkeypatch.setenv("MAX_UPLOAD_BYTES", str(MAX_BYTES))
    monkeypatch.setenv("TURNSTILE_SECRET_KEY", "")  # disabled in tests
    monkeypatch.setenv("PAYSTACK_SECRET_KEY", PAYSTACK_SECRET)
    # Only starter plans are configured in the test harness. Explicitly blank the rest so
    # the .env file (which may have real plan codes) cannot leak into tests that assert
    # on unconfigured-tier 503 behaviour.
    monkeypatch.setenv("PAYSTACK_PLAN_STARTER", PAYSTACK_PLAN_STARTER)
    monkeypatch.setenv("PAYSTACK_PLAN_STARTER_ANNUAL", PAYSTACK_PLAN_STARTER_ANNUAL)
    monkeypatch.setenv("PAYSTACK_PLAN_GROWTH", "")
    monkeypatch.setenv("PAYSTACK_PLAN_GROWTH_ANNUAL", "")
    monkeypatch.setenv("PAYSTACK_PLAN_SCALE", "")
    monkeypatch.setenv("PAYSTACK_PLAN_SCALE_ANNUAL", "")
    monkeypatch.setenv("DEMO_RATE_LIMIT_MAX", "5")
    monkeypatch.setenv("TEST_TIER_MONTHLY_CAP", "3")
    # Each test gets a fresh schema so migrations run from zero. The DB is a throwaway: the
    # suite drops everything in it.
    pg_url = os.environ.get("TEST_DATABASE_URL", "")
    if not pg_url:
        pytest.fail(
            "TEST_DATABASE_URL is not set. The worker suite runs against a throwaway Postgres. "
            "Run: docker compose -f infra/docker-compose.yml up -d db, then set "
            "TEST_DATABASE_URL=postgresql://bankstract:bankstract@localhost:5432/bankstract_test"
        )
    monkeypatch.setenv("DATABASE_URL", pg_url)
    with psycopg.connect(pg_url, autocommit=True) as pg:
        pg.execute("DROP SCHEMA public CASCADE")
        pg.execute("CREATE SCHEMA public")

    from bankstract_cloud.config import get_settings
    from bankstract_cloud.main import app

    get_settings.cache_clear()

    with TestClient(app) as client:
        issued = app.state.app_state.keystore.issue("test-suite", "test")
        yield Harness(
            client=client,
            test_key=issued.raw_key,
            demo_key=DEMO_KEY,
            admin_token=admin_token,
            paystack_secret=PAYSTACK_SECRET,
        )

    get_settings.cache_clear()


@pytest.fixture
def harness(monkeypatch: pytest.MonkeyPatch) -> Iterator[Harness]:
    yield from _make_harness(monkeypatch, admin_token=ADMIN_TOKEN)


@pytest.fixture
def harness_no_admin(monkeypatch: pytest.MonkeyPatch) -> Iterator[Harness]:
    # Admin token unset → key management is disabled (the empty-token footgun guard).
    yield from _make_harness(monkeypatch, admin_token="")
