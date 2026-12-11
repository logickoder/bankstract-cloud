# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Jeffery Orazulike

from __future__ import annotations

from typing import TYPE_CHECKING, cast

import pytest
import sentry_sdk

from bankstract_cloud.config import Settings
from bankstract_cloud.observability import init_sentry, scrub_event

if TYPE_CHECKING:
    from sentry_sdk.types import Event, Hint


def test_init_sentry_noop_without_dsn(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, object]] = []

    def fake_init(**kwargs: object) -> None:
        calls.append(kwargs)

    monkeypatch.setattr(sentry_sdk, "init", fake_init)
    init_sentry(Settings(sentry_dsn=""))
    # No DSN => no network, no reports (Directive 6: no-op when unconfigured).
    assert calls == []


def test_init_sentry_locks_privacy_settings() -> None:
    # The REAL sentry_sdk.init, not a fake: a major bump renamed the privacy options and a mocked
    # init kept passing while the real one raised at boot. init opens no connection; nothing sends.
    init_sentry(Settings(sentry_dsn="https://k@o0.ingest.sentry.io/1", env="production"))
    try:
        options = sentry_sdk.get_client().options
        collection = options["data_collection"]
        # Directive 1: the privacy invariant. If any flips, PDF bytes (frame locals, the upload
        # body), the API key (headers) or user data can reach Sentry.
        assert collection["stack_frame_variables"] is False
        assert collection["user_info"] is False
        assert collection["http_bodies"] == []
        assert collection["http_headers"]["request"]["mode"] == "off"
        assert collection["cookies"]["mode"] == "off"
        assert collection["url_query_params"]["mode"] == "off"
        assert collection["database_query_data"] is False
        assert options["max_request_body_size"] == "never"
        assert options["traces_sample_rate"] == 0.0
    finally:
        sentry_sdk.init(dsn=None)


def test_scrub_event_strips_body_and_secrets() -> None:
    event = {
        "request": {
            "data": b"%PDF-1.4 secret bytes",
            "headers": {"Authorization": "Bearer token"},
            "cookies": {"s": "1"},
            "query_string": "redact=true",
        }
    }
    out = scrub_event(cast("Event", event), cast("Hint", {}))
    assert out is not None
    request = out.get("request")
    assert isinstance(request, dict)
    for leaked in ("data", "headers", "cookies", "query_string"):
        assert leaked not in request
