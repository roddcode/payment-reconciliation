"""Snapshot-coherence and event-loop offload tests for the dashboard reads."""

from __future__ import annotations

import asyncio
import hashlib
import sqlite3
import threading
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from payment_reconciliation.api import WEBHOOK_TOKEN_ENV, create_app, build_dashboard_snapshot
from payment_reconciliation.domain import (
    FinancialTransaction,
    Money,
    NotificationObservation,
    Provider,
    derive_delivery_id,
    derive_observation_id,
    derive_transaction_id,
    hash_reference,
    new_source_event_id,
)
from payment_reconciliation.storage import (
    Database,
    DeliveryAttempt,
    StatementImport,
    record_delivery,
    record_statement,
)

_TIMESTAMP = datetime(2026, 5, 1, 12, 0, 0, tzinfo=UTC)
_DEVICE = "device-snapshot"
_SCOPE = "android-message487/0000000000000001"
_RELEASE_TIMEOUT = 2.0
_TASK_TIMEOUT = 10.0


def _delivery(sequence: str) -> tuple[DeliveryAttempt, NotificationObservation]:
    event = new_source_event_id(f"evt-{sequence}")
    delivery_id = derive_delivery_id(_DEVICE, event)
    observation = NotificationObservation(
        observation_id=derive_observation_id(delivery_id),
        delivery_id=delivery_id,
        provider=Provider.YAPE,
        parser_version="yape/v1",
        money=Money(1500, "PEN"),
        reference_sha256=hash_reference(f"OP-{sequence}"),
        source_timestamp=None,
        observed_on=_TIMESTAMP.date(),
        observed_at=_TIMESTAMP,
        received_at=_TIMESTAMP,
    )
    attempt = DeliveryAttempt(
        delivery_id=delivery_id,
        transport_scope=_SCOPE,
        source_event_id=event,
        payload_sha256=hashlib.sha256(sequence.encode("utf-8")).hexdigest(),
        received_at=_TIMESTAMP,
    )
    return attempt, observation


def _record_statement(database: Database, sequence: str) -> None:
    statement_id = "stmt_" + hashlib.sha256(f"stmt-{sequence}".encode()).hexdigest()[:32]
    record_statement(
        database,
        StatementImport(
            statement_id=statement_id,
            content_sha256=hashlib.sha256(f"content-{sequence}".encode()).hexdigest(),
            filename=f"{sequence}.csv",
            provider=Provider.YAPE,
            transactions=(
                FinancialTransaction(
                    transaction_id=derive_transaction_id(statement_id, 1),
                    statement_id=statement_id,
                    row_number=1,
                    money=Money(1500, "PEN"),
                    booked_on=_TIMESTAMP.date(),
                    reference_sha256=hash_reference(f"OP-{sequence}"),
                    source_timestamp=None,
                ),
            ),
            imported_at=_TIMESTAMP,
        ),
    )


def test_dashboard_snapshot_stays_coherent_across_interleaved_wal_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A writer that commits after the first read must not mix two snapshots."""
    database = Database(tmp_path / "snapshot.sqlite3")
    database.initialize()

    base_attempt, base_observation = _delivery("base")
    record_delivery(database, attempt=base_attempt, effect=base_observation)
    record_delivery(
        database,
        attempt=replace(
            base_attempt,
            payload_sha256=hashlib.sha256(b"base-conflict").hexdigest(),
        ),
        effect=base_observation,
    )
    _record_statement(database, "base")

    def run_writer() -> None:
        writer_attempt, writer_observation = _delivery("writer")
        record_delivery(database, attempt=writer_attempt, effect=writer_observation)
        _record_statement(database, "writer")
        record_delivery(
            database,
            attempt=replace(
                base_attempt,
                payload_sha256=hashlib.sha256(b"writer-conflict").hexdigest(),
            ),
            effect=base_observation,
        )

    original_connect = Database.connect
    active = False
    selects_seen = 0
    writer_called = False
    writer_errors: list[BaseException] = []

    def trace(statement: str) -> None:
        nonlocal active, selects_seen, writer_called
        if not active or not statement.lstrip().upper().startswith("SELECT"):
            return
        selects_seen += 1
        if selects_seen != 2:
            return
        active = False
        writer_called = True
        try:
            run_writer()
        except BaseException as error:
            writer_errors.append(error)

    def patched_connect(self: Database) -> sqlite3.Connection:
        connection = original_connect(self)
        if active:
            connection.set_trace_callback(trace)
        return connection

    monkeypatch.setattr(Database, "connect", patched_connect)
    active = True
    try:
        first = build_dashboard_snapshot(database)
    finally:
        active = False

    assert writer_called is True
    assert writer_errors == []
    assert selects_seen >= 2
    assert first["webhook_stats"]["accepted_count"] == 1
    assert first["webhook_stats"]["conflict_count"] == 1
    assert first["evidence_counts"] == {"observations": 1, "transactions": 1}
    assert len(first["ingestion_exceptions"]) == 1
    assert first["reconciliation_outcomes"] == []

    fresh = build_dashboard_snapshot(database)
    assert fresh["webhook_stats"]["accepted_count"] == 2
    assert fresh["webhook_stats"]["conflict_count"] == 2
    assert fresh["evidence_counts"] == {"observations": 2, "transactions": 2}
    assert len(fresh["ingestion_exceptions"]) == 2


@pytest.mark.parametrize("route", ["/api/summary", "/api/outcomes", "/"])
def test_dashboard_routes_offload_snapshot_without_blocking_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    """A slow snapshot runs off the loop, so another async endpoint completes first."""
    database = Database(tmp_path / "dashboard.sqlite3")
    monkeypatch.setenv(WEBHOOK_TOKEN_ENV, "synthetic-test-token-not-a-real-key")
    app = create_app(database, require_dashboard_auth=False)
    original_connect = Database.connect

    async def scenario() -> None:
        release = threading.Event()
        entered = asyncio.Event()
        loop = asyncio.get_running_loop()
        first = True
        timed_out = False

        def slow_connect(self: Database) -> sqlite3.Connection:
            nonlocal first, timed_out
            if first:
                first = False
                loop.call_soon_threadsafe(entered.set)
                if not release.wait(timeout=_RELEASE_TIMEOUT):
                    timed_out = True
            return original_connect(self)

        monkeypatch.setattr(Database, "connect", slow_connect)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://payrecon.test"
        ) as client:
            async with asyncio.TaskGroup() as group:
                dashboard = group.create_task(client.get(route))
                try:
                    await asyncio.wait_for(entered.wait(), timeout=_TASK_TIMEOUT)
                    health = await client.get("/health")
                    assert health.status_code == 200
                    assert not dashboard.done()
                finally:
                    release.set()
            assert not timed_out
            assert dashboard.result().status_code == 200

    asyncio.run(asyncio.wait_for(scenario(), timeout=_TASK_TIMEOUT))
