# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Jeffery Orazulike

from __future__ import annotations

import json
import time
from typing import Any, get_args

import pytest
from bankstract import (
    EmptyStatementError,
    EncryptedSourceError,
    LayoutDriftError,
    OutputFormat,
)
from fastapi import HTTPException

from bankstract_cloud.jobs import JobStore
from tests.conftest import Harness, auth_header, fake_parse, pdf_upload


def _data_events(text: str) -> list[dict[str, Any]]:
    return [
        json.loads(line[len("data: ") :]) for line in text.splitlines() if line.startswith("data: ")
    ]


def _result_event(text: str) -> dict[str, Any]:
    # The final SSE frame: `event: result\ndata: {...}`.
    block = text.split("event: result", 1)[1]
    payload = block.split("data: ", 1)[1].strip()
    return json.loads(payload.splitlines()[0])


# ---- JobStore unit (deterministic, no event loop) ----


def test_jobstore_capability_and_owner_guard() -> None:
    store = JobStore(max_concurrent=2, ttl_seconds=300)
    job = store.create(owner_key="A", filename="f.pdf", byte_count=10)

    assert store.get_or_404(job.id, owner_key=None) is job  # job_id alone is the capability
    assert store.get_or_404(job.id, owner_key="A") is job  # matching owner also passes

    with pytest.raises(HTTPException) as wrong_owner:
        store.get_or_404(job.id, owner_key="B")
    assert wrong_owner.value.status_code == 404  # 404 not 403: never confirm existence

    with pytest.raises(HTTPException) as missing:
        store.get_or_404("nope", owner_key=None)
    assert missing.value.status_code == 404


def test_jobstore_sweep_evicts_and_clears_result() -> None:
    store = JobStore(max_concurrent=2, ttl_seconds=0)
    job = store.create(owner_key="A", filename=None, byte_count=0)
    job.result = "parsed-transactions"
    job.terminal_at = time.monotonic() - 1

    assert store.sweep() == 1
    assert job.result is None  # parsed payload dropped from RAM
    with pytest.raises(HTTPException):
        store.get_or_404(job.id, owner_key=None)


# ---- HTTP ----


def test_submit_returns_202_with_urls(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("bankstract.parse", fake_parse(("open", 0, 1)))
    resp = harness.client.post(
        "/v1/parse/jobs", files=pdf_upload(), headers=auth_header(harness.test_key)
    )
    assert resp.status_code == 202
    body = resp.json()
    assert body["job_id"]
    assert body["stream_url"] == f"/v1/parse/jobs/{body['job_id']}/stream"
    assert body["poll_url"] == f"/v1/parse/jobs/{body['job_id']}"


def test_stream_emits_progress_then_result(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("bankstract.parse", fake_parse(("open", 0, 1), ("walk_page", 1, 1)))
    sub = harness.client.post(
        "/v1/parse/jobs", files=pdf_upload(), headers=auth_header(harness.test_key)
    )
    with harness.client.stream("GET", sub.json()["stream_url"]) as resp:
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/event-stream")
        text = "".join(resp.iter_text())

    assert any("stage" in event for event in _data_events(text))
    result = _result_event(text)
    assert result["state"] == "done"
    assert result["result"]["transactions"] == []


def test_poll_snapshot_reaches_done(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("bankstract.parse", fake_parse(("walk_page", 1, 1)))
    sub = harness.client.post(
        "/v1/parse/jobs", files=pdf_upload(), headers=auth_header(harness.test_key)
    )
    # Drain the stream so the job runs to completion deterministically before polling.
    with harness.client.stream("GET", sub.json()["stream_url"]) as resp:
        "".join(resp.iter_text())

    snap = harness.client.get(sub.json()["poll_url"], headers=auth_header(harness.test_key))
    assert snap.status_code == 200
    body = snap.json()
    assert body["state"] == "done"
    assert body["result"]["transactions"] == []


def test_an_audit_write_failure_does_not_fail_a_finished_job(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The parse succeeded and the result is stored. A broken audit write (DB unreachable,
    # pool exhausted) must not tell the caller their statement failed.
    monkeypatch.setattr("bankstract.parse", fake_parse(("walk_page", 1, 1)))

    def broken_audit(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("database is locked")

    monkeypatch.setattr("bankstract_cloud.routes.parse._record_success", broken_audit)
    sub = harness.client.post(
        "/v1/parse/jobs", files=pdf_upload(), headers=auth_header(harness.test_key)
    )
    with harness.client.stream("GET", sub.json()["stream_url"]) as resp:
        text = "".join(resp.iter_text())

    result = _result_event(text)
    assert result["state"] == "done"
    assert result.get("error_class") is None


def test_failed_job_surfaces_error(harness: Harness) -> None:
    # Real engine on the minimal stub finds no parser -> failed job + error envelope (no mock).
    sub = harness.client.post(
        "/v1/parse/jobs", files=pdf_upload(), headers=auth_header(harness.test_key)
    )
    with harness.client.stream("GET", sub.json()["stream_url"]) as resp:
        text = "".join(resp.iter_text())

    result = _result_event(text)
    assert result["state"] == "failed"
    assert result["error_class"]


@pytest.mark.parametrize(
    ("exc", "format_version", "marker_coverage"),
    [
        (
            EmptyStatementError("no rows", format_version="fbn-2026-01", marker_coverage=0.97),
            "fbn-2026-01",
            0.97,
        ),
        (LayoutDriftError("layout broke", format_version="zenith-2025-11"), "zenith-2025-11", None),
        (EncryptedSourceError("password protected"), None, None),
    ],
    ids=["empty", "drift", "encrypted"],
)
def test_a_failed_job_carries_the_same_detail_as_the_sync_envelope(
    harness: Harness,
    monkeypatch: pytest.MonkeyPatch,
    exc: Exception,
    format_version: str | None,
    marker_coverage: float | None,
) -> None:
    # marker_coverage is how a client tells a legitimately empty statement from silent layout drift,
    # and format_version is what goes in a drift report. The async path used to drop both.
    def _raise(source: object, **_: object) -> object:
        raise exc

    monkeypatch.setattr("bankstract.parse", _raise)
    key = auth_header(harness.test_key)

    sync = harness.client.post("/v1/parse", files=pdf_upload(), headers=key).json()
    sub = harness.client.post("/v1/parse/jobs", files=pdf_upload(), headers=key)
    with harness.client.stream("GET", sub.json()["stream_url"]) as resp:
        event = _result_event("".join(resp.iter_text()))
    snap = harness.client.get(sub.json()["poll_url"], headers=key).json()

    assert (sync["format_version"], sync["marker_coverage"]) == (format_version, marker_coverage)
    for surface in (event, snap):
        assert surface["state"] == "failed"
        assert surface["error_class"] == sync["error_class"]
        assert (surface["format_version"], surface["marker_coverage"]) == (
            format_version,
            marker_coverage,
        )


def test_the_wire_formats_stay_a_subset_of_the_engines() -> None:
    from bankstract_cloud.models import ResultFormat

    assert set(get_args(ResultFormat)) <= set(get_args(OutputFormat))


def test_a_done_job_carries_no_failure_detail(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("bankstract.parse", fake_parse(("walk_page", 1, 1)))
    key = auth_header(harness.test_key)
    sub = harness.client.post("/v1/parse/jobs", files=pdf_upload(), headers=key)
    with harness.client.stream("GET", sub.json()["stream_url"]) as resp:
        "".join(resp.iter_text())

    snap = harness.client.get(sub.json()["poll_url"], headers=key).json()
    assert snap["state"] == "done"
    assert (snap["format_version"], snap["marker_coverage"]) == (None, None)


def test_poll_requires_auth(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("bankstract.parse", fake_parse(("walk_page", 1, 1)))
    sub = harness.client.post(
        "/v1/parse/jobs", files=pdf_upload(), headers=auth_header(harness.test_key)
    )
    # The poll endpoint carries auth (fetch can send headers); the stream does not.
    assert harness.client.get(sub.json()["poll_url"]).status_code == 401


def test_demo_jobs_over_cap_serves_sample(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    # DEMO_RATE_LIMIT_MAX=5; submit is the metered point. Over cap the demo async path must still
    # return 202 (its UI expects a job), with the streamed result being the canned sample.
    monkeypatch.setattr("bankstract.parse", fake_parse(("walk_page", 1, 1)))
    for _ in range(5):  # spend the per-IP budget on real jobs
        assert (
            harness.client.post(
                "/v1/parse/jobs", files=pdf_upload(), headers=auth_header(harness.demo_key)
            ).status_code
            == 202
        )
    over = harness.client.post(
        "/v1/parse/jobs", files=pdf_upload(), headers=auth_header(harness.demo_key)
    )
    assert over.status_code == 202  # not 429: over-cap still yields a job
    with harness.client.stream("GET", over.json()["stream_url"]) as resp:
        text = "".join(resp.iter_text())
    result = _result_event(text)
    assert result["state"] == "done"
    assert result["result"]["_sample"]["reason"]  # the canned sample, no engine ran
    # The machine-readable sample markers must exist on every async channel, matching the sync
    # path's X-Bankstract-Sample contract: the SSE event, the poll snapshot, and the result
    # download header. A proxy gating on them must never render synthetic rows as real data.
    assert result["sample"] is True
    demo = auth_header(harness.demo_key)
    snap = harness.client.get(over.json()["poll_url"], headers=demo).json()
    assert snap["sample"] is True
    res = harness.client.get(snap["result_url"], headers=demo)
    assert res.status_code == 200
    assert res.headers["X-Bankstract-Sample"] == "true"


def test_csv_job_serves_csv_bytes(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("bankstract.parse", fake_parse(("walk_page", 1, 1)))
    sub = harness.client.post(
        "/v1/parse/jobs?format=csv", files=pdf_upload(), headers=auth_header(harness.test_key)
    )
    with harness.client.stream("GET", sub.json()["stream_url"]) as resp:
        text = "".join(resp.iter_text())
    result = _result_event(text)
    assert result["kind"] == "csv"
    assert "result" not in result

    got = harness.client.get(result["result_url"], headers=auth_header(harness.test_key))
    assert got.status_code == 200
    assert got.headers["content-type"].startswith("text/csv")
    assert got.content.startswith(
        b"date,narration,debit,credit,balance,reference,currency,has_time"
    )


def test_json_job_result_endpoint_returns_parse_response(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("bankstract.parse", fake_parse(("walk_page", 1, 1)))
    sub = harness.client.post(
        "/v1/parse/jobs", files=pdf_upload(), headers=auth_header(harness.test_key)
    )
    with harness.client.stream("GET", sub.json()["stream_url"]) as resp:
        "".join(resp.iter_text())

    snap = harness.client.get(sub.json()["poll_url"], headers=auth_header(harness.test_key)).json()
    assert snap["result_kind"] == "json"
    got = harness.client.get(snap["result_url"], headers=auth_header(harness.test_key))
    assert got.status_code == 200
    assert got.json()["transactions"] == []


def test_result_endpoint_404_unknown_and_401_without_auth(harness: Harness) -> None:
    assert (
        harness.client.get(
            "/v1/parse/jobs/nope/result", headers=auth_header(harness.test_key)
        ).status_code
        == 404
    )
    assert harness.client.get("/v1/parse/jobs/nope/result").status_code == 401


def test_anonymous_json_job_result_is_watermarked(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The demo drives async jobs anonymously; its json output must carry the free-demo envelope,
    # same as the sync path. Served via result_url (the byte channel), never inlined in the poll
    # snapshot (which would leak clean output).
    monkeypatch.setattr("bankstract.parse", fake_parse(("walk_page", 1, 1)))
    sub = harness.client.post(
        "/v1/parse/jobs", files=pdf_upload(), headers=auth_header(harness.demo_key)
    )
    with harness.client.stream("GET", sub.json()["stream_url"]) as resp:
        "".join(resp.iter_text())

    snap = harness.client.get(sub.json()["poll_url"], headers=auth_header(harness.demo_key)).json()
    assert snap["result"] is None  # not inlined clean for anonymous
    got = harness.client.get(snap["result_url"], headers=auth_header(harness.demo_key))
    assert got.json()["_demo"]["tier"] == "free_demo"


def test_authenticated_json_job_result_is_clean(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("bankstract.parse", fake_parse(("walk_page", 1, 1)))
    sub = harness.client.post(
        "/v1/parse/jobs", files=pdf_upload(), headers=auth_header(harness.test_key)
    )
    with harness.client.stream("GET", sub.json()["stream_url"]) as resp:
        "".join(resp.iter_text())
    got = harness.client.get(
        f"{sub.json()['poll_url']}/result", headers=auth_header(harness.test_key)
    )
    assert "_demo" not in got.json()  # paid/test tiers pass through clean


def test_anonymous_csv_job_result_is_watermarked(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("bankstract.parse", fake_parse(("walk_page", 1, 1)))
    sub = harness.client.post(
        "/v1/parse/jobs?format=csv", files=pdf_upload(), headers=auth_header(harness.demo_key)
    )
    with harness.client.stream("GET", sub.json()["stream_url"]) as resp:
        text = "".join(resp.iter_text())
    url = _result_event(text)["result_url"]
    got = harness.client.get(url, headers=auth_header(harness.demo_key))
    assert got.content.startswith(b"# bankstract free demo")


def test_failed_job_result_is_404(harness: Harness) -> None:
    # Real engine on the minimal stub fails -> job failed -> no downloadable result.
    sub = harness.client.post(
        "/v1/parse/jobs", files=pdf_upload(), headers=auth_header(harness.test_key)
    )
    with harness.client.stream("GET", sub.json()["stream_url"]) as resp:
        "".join(resp.iter_text())
    got = harness.client.get(
        f"{sub.json()['poll_url']}/result", headers=auth_header(harness.test_key)
    )
    assert got.status_code == 404
