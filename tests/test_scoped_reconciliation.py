"""Scoped reconciliation regressions: crossing outcomes and SQLite variable limits."""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Sequence
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from payment_reconciliation.cli import app as cli_app
from payment_reconciliation.domain import (
    FinancialTransaction,
    Money,
    NotificationObservation,
    ObservationId,
    Provider,
    TransactionId,
    derive_delivery_id,
    derive_observation_id,
    derive_transaction_id,
    hash_reference,
    new_source_event_id,
)
from payment_reconciliation.reconciliation import OutcomeClass, reconcile_database
from payment_reconciliation.storage import (
    Database,
    DeliveryAttempt,
    IngestionCode,
    IngestionException,
    StatementImport,
    StoredOutcome,
    read_outcomes,
    record_delivery,
    record_statement,
    replace_reconciliation_outcomes_in_connection,
)

TRANSPORT_SCOPE = "android-message487/0000000000000001"
MAY_1, MAY_2 = date(2026, 5, 1), date(2026, 5, 2)
NOON = datetime(2026, 5, 1, 12, 0, 0, tzinfo=UTC)
INITIAL = datetime(2026, 6, 1, 0, 0, 0, tzinfo=UTC)
SCOPED = datetime(2026, 6, 2, 0, 0, 0, tzinfo=UTC)
FULL = datetime(2026, 6, 3, 0, 0, 0, tzinfo=UTC)
Row = tuple[date, int, str | None, datetime | None]


class _LimitedDatabase(Database):
    """Database whose connections use a real lowered SQLite variable limit."""

    def __init__(self, path: Path, variable_limit: int) -> None:
        super().__init__(path)
        self._variable_limit = variable_limit

    def connect(self) -> sqlite3.Connection:
        connection = super().connect()
        connection.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, self._variable_limit)
        return connection


def _record_observation(
    db: Database,
    key: str,
    amount_minor: int,
    *,
    observed_on: date,
    observed_at: datetime,
    reference: str,
) -> ObservationId:
    delivery_id = derive_delivery_id("device-scope", new_source_event_id(f"scope-{key}"))
    observation_id = derive_observation_id(delivery_id)
    record_delivery(
        db,
        attempt=DeliveryAttempt(
            delivery_id=delivery_id,
            transport_scope=TRANSPORT_SCOPE,
            source_event_id=new_source_event_id(f"scope-{key}"),
            payload_sha256=hashlib.sha256(key.encode()).hexdigest(),
            received_at=observed_at,
        ),
        effect=NotificationObservation(
            observation_id=observation_id,
            delivery_id=delivery_id,
            provider=Provider.YAPE,
            parser_version="yape/v1",
            money=Money(amount_minor, "PEN"),
            reference_sha256=hash_reference(reference),
            source_timestamp=None,
            observed_on=observed_on,
            observed_at=observed_at,
            received_at=observed_at,
        ),
    )
    return observation_id


def _record_statement(
    db: Database, key: str, rows: Sequence[Row], *, provider: Provider | None
) -> tuple[TransactionId, ...]:
    statement_id = "stmt_" + hashlib.sha256(key.encode()).hexdigest()[:32]
    transactions = tuple(
        FinancialTransaction(
            transaction_id=derive_transaction_id(statement_id, index),
            statement_id=statement_id,
            row_number=index,
            money=Money(amount_minor, "PEN"),
            booked_on=booked_on,
            reference_sha256=None if reference is None else hash_reference(reference),
            source_timestamp=source_timestamp,
        )
        for index, (booked_on, amount_minor, reference, source_timestamp) in enumerate(
            rows, start=1
        )
    )
    record_statement(
        db,
        StatementImport(
            statement_id=statement_id,
            content_sha256=hashlib.sha256(f"content-{key}".encode()).hexdigest(),
            filename=f"{key}.csv",
            provider=provider,
            transactions=transactions,
            imported_at=NOON,
        ),
    )
    return tuple(transaction.transaction_id for transaction in transactions)


def _pair(
    db: Database,
    key: str,
    amount_minor: int,
    *,
    txn_provider: Provider | None = Provider.YAPE,
    txn_day: date = MAY_1,
    obs_day: date = MAY_1,
    obs_at: datetime = NOON,
    txn_at: datetime | None = None,
) -> tuple[ObservationId, TransactionId]:
    reference = f"OP-{key}"
    observation_id = _record_observation(
        db, key, amount_minor, observed_on=obs_day, observed_at=obs_at, reference=reference
    )
    (transaction_id,) = _record_statement(
        db, key, [(txn_day, amount_minor, reference, txn_at)], provider=txn_provider
    )
    return observation_id, transaction_id


def _outcome_containing(
    outcomes: Sequence[StoredOutcome], observation_id: ObservationId
) -> StoredOutcome:
    matches = [outcome for outcome in outcomes if observation_id in outcome.observation_ids]
    assert len(matches) == 1
    return matches[0]


def test_scoped_run_preserves_crossing_outcomes_and_recomputes_unrelated_members(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "crossing.sqlite3")
    db.initialize()
    late = datetime(2026, 5, 1, 23, 55, tzinfo=UTC)
    early = datetime(2026, 5, 2, 0, 5, tzinfo=UTC)
    cross_obs, cross_txn = _pair(
        db, "cross-date", 2500, txn_day=MAY_2, obs_at=late, txn_at=early
    )
    scope_obs, scope_txn = _pair(db, "cross-scope", 3100, txn_provider=None)
    hom_obs, hom_txn = _pair(db, "homogeneous", 4200)
    ingestion_delivery = derive_delivery_id("device-scope", new_source_event_id("scope-ingest"))
    record_delivery(
        db,
        attempt=DeliveryAttempt(
            delivery_id=ingestion_delivery,
            transport_scope=TRANSPORT_SCOPE,
            source_event_id=new_source_event_id("scope-ingest"),
            payload_sha256="f" * 64,
            received_at=NOON,
        ),
        effect=IngestionException(code=IngestionCode.MALFORMED_PAYLOAD),
    )

    reconcile_database(db, executed_at=INITIAL)
    before = read_outcomes(db, origin="reconciliation")
    ingestion_before = read_outcomes(db, origin="ingestion")
    assert len(before) == 3
    cross_outcome = _outcome_containing(before, cross_obs)
    scope_outcome = _outcome_containing(before, scope_obs)
    hom_outcome = _outcome_containing(before, hom_obs)
    assert cross_outcome.transaction_ids == (cross_txn,)
    assert scope_outcome.transaction_ids == (scope_txn,)

    scoped = reconcile_database(
        db, provider=Provider.YAPE, date_from=MAY_1, date_to=MAY_1, executed_at=SCOPED
    )
    assert scoped.counts_by_class()[OutcomeClass.UNAMBIGUOUS_MATCH] == 1
    assert scoped.examined_observations == 1
    assert scoped.examined_transactions == 1
    after = read_outcomes(db, origin="reconciliation")
    by_id = {outcome.outcome_id: outcome for outcome in after}
    assert len(after) == 3
    assert by_id[cross_outcome.outcome_id] == cross_outcome
    assert by_id[scope_outcome.outcome_id] == scope_outcome
    assert by_id[hom_outcome.outcome_id].created_at == SCOPED
    assert by_id[hom_outcome.outcome_id].observation_ids == (hom_obs,)
    assert by_id[hom_outcome.outcome_id].transaction_ids == (hom_txn,)
    assert read_outcomes(db, origin="ingestion") == ingestion_before
    assert sorted(oid for item in after for oid in item.observation_ids) == sorted(
        [cross_obs, scope_obs, hom_obs]
    )
    assert sorted(tid for item in after for tid in item.transaction_ids) == sorted(
        [cross_txn, scope_txn, hom_txn]
    )

    full = reconcile_database(db, executed_at=FULL)
    full_outcomes = read_outcomes(db, origin="reconciliation")
    assert full.counts_by_class()[OutcomeClass.UNAMBIGUOUS_MATCH] == 2
    assert {item.outcome_id for item in full_outcomes} == {
        item.outcome_id for item in before
    }
    assert all(item.created_at == FULL for item in full_outcomes)
    assert read_outcomes(db, origin="ingestion") == ingestion_before


@pytest.mark.parametrize("member_count", [5, 6])
def test_scoped_run_respects_lowered_sqlite_variable_limit(
    tmp_path: Path, member_count: int
) -> None:
    path = tmp_path / f"limit-{member_count}.sqlite3"
    db = Database(path)
    db.initialize()
    for index in range(member_count):
        _pair(db, f"limit-{index}", 1000 + index)

    reconcile_database(db, executed_at=INITIAL)
    before = read_outcomes(db, origin="reconciliation")
    before_ids = {item.outcome_id for item in before}
    assert len(before) == member_count
    limited = _LimitedDatabase(path, variable_limit=5)
    scoped = reconcile_database(
        limited, provider=Provider.YAPE, date_from=MAY_1, date_to=MAY_1, executed_at=SCOPED
    )
    assert scoped.examined_observations == member_count
    assert scoped.examined_transactions == member_count
    assert len(scoped.outcomes) == member_count

    after = read_outcomes(db, origin="reconciliation")
    assert len(after) == member_count
    assert {item.outcome_id for item in after} == before_ids
    assert all(item.created_at == SCOPED for item in after)
    assert all(
        item.reason_code == "MATCHED_REFERENCE"
        and item.role == "MATCHED"
        and len(item.observation_ids) == 1
        and len(item.transaction_ids) == 1
        for item in after
    )
    obs_ids = [oid for item in after for oid in item.observation_ids]
    txn_ids = [tid for item in after for tid in item.transaction_ids]
    assert len(obs_ids) == len(set(obs_ids)) == member_count
    assert len(txn_ids) == len(set(txn_ids)) == member_count

    full = reconcile_database(limited, executed_at=FULL)
    full_outcomes = read_outcomes(db, origin="reconciliation")
    assert len(full.outcomes) == member_count
    assert {item.outcome_id for item in full_outcomes} == before_ids
    assert all(item.created_at == FULL for item in full_outcomes)


def test_scoped_replacement_deletes_both_member_types_with_chunked_ids(
    tmp_path: Path,
) -> None:
    path = tmp_path / "replacement-limit.sqlite3"
    db = Database(path)
    db.initialize()
    pairs = [_pair(db, f"repl-{index}", 1500 + index) for index in range(4)]
    observation_ids = [pair[0] for pair in pairs]
    transaction_ids = [pair[1] for pair in pairs]
    reconcile_database(db, executed_at=INITIAL)
    before = read_outcomes(db, origin="reconciliation")
    assert len(before) == 4

    limited = _LimitedDatabase(path, variable_limit=3)
    with limited.transaction() as connection:
        replace_reconciliation_outcomes_in_connection(
            connection,
            (),
            examined_observation_ids=[observation_ids[index] for index in (0, 0, 1, 1)],
            examined_transaction_ids=[transaction_ids[index] for index in (2, 2, 3, 3)],
        )
    assert read_outcomes(db, origin="reconciliation") == before
    with limited.transaction() as connection:
        replace_reconciliation_outcomes_in_connection(
            connection, (), examined_observation_ids=observation_ids * 2,
            examined_transaction_ids=transaction_ids * 2,
        )
    assert read_outcomes(db, origin="reconciliation") == ()


def test_scoped_run_reports_crossing_outcomes_it_did_not_recheck(tmp_path: Path) -> None:
    """New evidence contradicts a kept match: the scoped run must say it did not look."""
    path = tmp_path / "stale.sqlite3"
    db = Database(path)
    db.initialize()
    late = datetime(2026, 5, 1, 23, 55, tzinfo=UTC)
    early = datetime(2026, 5, 2, 0, 5, tzinfo=UTC)
    _pair(db, "stale", 1000, txn_day=MAY_2, obs_at=late, txn_at=early)
    assert reconcile_database(db, executed_at=INITIAL).unchecked_crossing_outcomes == 0
    _record_observation(
        db, "stale-new", 2000, observed_on=MAY_1, observed_at=late, reference="OP-stale"
    )

    args = ["reconcile", "--db", str(path)]
    day = ["--date-from", "2026-05-01", "--date-to", "2026-05-01"]
    scoped = CliRunner().invoke(cli_app, [*args, *day])
    assert scoped.exit_code == 0, scoped.output
    warning = (
        "Not re-checked: 1 earlier result(s) cross this filter and were kept as they were."
        " Run reconcile without filters to include new evidence.\n"
    )
    assert scoped.stdout.endswith(warning)

    full = CliRunner().invoke(cli_app, args)
    assert full.exit_code == 0, full.output
    assert "Not re-checked" not in full.stdout
    reasons = [outcome.reason_code for outcome in read_outcomes(db, origin="reconciliation")]
    assert reasons == ["CONFLICTING_REFERENCE"]
