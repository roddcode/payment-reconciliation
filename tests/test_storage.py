"""SQLite storage tests: the locked schema, one transaction per write, counters.

The schema is shipped as package source rather than read from repository docs at
runtime, so these tests prove parity with the single normative DDL block in
``docs/SPEC.md`` section 7 and then exercise the storage contract with that
shipped constant: WAL and the foreign-key/busy-timeout/synchronous pragmas on
every connection, one ``BEGIN IMMEDIATE`` per accepted, replayed, or conflicting
delivery (and per statement import), counters that move with the row that
justifies them, and rollback of evidence and telemetry together.
"""

from __future__ import annotations

import re
import sqlite3
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Final, cast

import pytest

from payment_reconciliation.domain import (
    FinancialTransaction,
    Money,
    NotificationObservation,
    Provider,
    derive_delivery_id,
    derive_observation_id,
    derive_transaction_id,
    derive_transport_scope,
    format_utc,
    hash_reference,
    new_source_event_id,
    parse_money,
)
from payment_reconciliation.storage import (
    SCHEMA_SQL,
    Database,
    DeliveryAttempt,
    DeliveryDisposition,
    IngestionCode,
    IngestionException,
    StatementImport,
    StorageError,
    read_observations,
    read_statements,
    read_transactions,
    read_webhook_stats,
    record_delivery,
    record_statement,
)

REPO_ROOT: Final = Path(__file__).resolve().parent.parent
SPEC_PATH: Final = REPO_ROOT / "docs" / "SPEC.md"
_FENCE: Final = re.compile(r"^```(?P<lang>[a-z]*)\n(?P<body>.*?)\n```$", re.DOTALL | re.MULTILINE)

DEVICE: Final = "device-synthetic-1"
EVENT: Final = "evt-synthetic-0001"
EVENT_ID: Final = new_source_event_id(EVENT)
DELIVERY_ID: Final = derive_delivery_id(DEVICE, EVENT_ID)
OBSERVATION_ID: Final = derive_observation_id(DELIVERY_ID)
TRANSPORT_SCOPE: Final = derive_transport_scope(DEVICE)
OBSERVED_AT: Final = datetime(2026, 1, 15, 14, 32, 7, tzinfo=UTC)
RECEIVED_AT: Final = datetime(2026, 1, 15, 14, 32, 9, tzinfo=UTC)
OBSERVED_ON: Final = date(2026, 1, 15)
PAYLOAD_HASH: Final = "a" * 64
OTHER_PAYLOAD_HASH: Final = "b" * 64
STATEMENT_ID: Final = "stmt_" + "1" * 32
CONTENT_SHA256: Final = "c" * 64


def _statements() -> tuple[str, ...]:
    """Split a DDL script on its statement terminators for the schema checks."""
    statements: list[str] = []
    current: list[str] = []
    for line in _published_ddl().splitlines():
        current.append(line)
        if line.rstrip().endswith(";"):
            statements.append("\n".join(current).strip())
            current = []
    assert not [line for line in current if line.strip()], "unterminated DDL statement"
    return tuple(statements)


def _published_ddl() -> str:
    text = SPEC_PATH.read_text(encoding="utf-8")
    blocks = [
        match.group("body")
        for match in _FENCE.finditer(text)
        if match.group("lang") == "sql" and "CREATE TABLE" in match.group("body")
    ]
    assert len(blocks) == 1, "SPEC must contain exactly one SQL DDL block"
    return blocks[0]


def _observation(
    *,
    amount: str = "25.00",
    reference: str | None = "OP-SYNTH-0001",
    delivery_id: str = DELIVERY_ID,
) -> NotificationObservation:
    return NotificationObservation(
        observation_id=derive_observation_id(delivery_id),  # type: ignore[arg-type]
        delivery_id=delivery_id,  # type: ignore[arg-type]
        provider=Provider.YAPE,
        parser_version="yape/v1",
        money=parse_money(amount),
        observed_on=OBSERVED_ON,
        observed_at=OBSERVED_AT,
        received_at=RECEIVED_AT,
        reference_sha256=hash_reference(reference),
        source_timestamp=None,
    )


def _attempt(payload_sha256: str = PAYLOAD_HASH) -> DeliveryAttempt:
    return DeliveryAttempt(
        delivery_id=DELIVERY_ID,
        transport_scope=TRANSPORT_SCOPE,
        source_event_id=EVENT_ID,
        payload_sha256=payload_sha256,
        received_at=RECEIVED_AT,
    )


def _transaction(
    row_number: int,
    *,
    amount: str = "25.00",
    reference: str | None = "OP-SYNTH-0001",
) -> FinancialTransaction:
    return FinancialTransaction(
        transaction_id=derive_transaction_id(STATEMENT_ID, row_number),
        statement_id=STATEMENT_ID,
        row_number=row_number,
        money=parse_money(amount),
        booked_on=OBSERVED_ON,
        reference_sha256=hash_reference(reference),
        source_timestamp=None,
    )


def _statement_import(*transactions: FinancialTransaction) -> StatementImport:
    return StatementImport(
        statement_id=STATEMENT_ID,
        content_sha256=CONTENT_SHA256,
        filename="synthetic-may.csv",
        provider=Provider.YAPE,
        transactions=tuple(transactions) or (_transaction(1),),
        imported_at=RECEIVED_AT,
    )


@pytest.fixture()
def database(tmp_path: Path) -> Database:
    instance = Database(tmp_path / "payrecon.sqlite3")
    instance.initialize()
    return instance


def _count(database: Database, table: str) -> int:
    with database.connection() as connection:
        row = connection.execute(f"SELECT count(*) FROM {table}").fetchone()
    assert row is not None
    return cast("int", row[0])


def _stats(database: Database) -> tuple[int, int, int]:
    stats = read_webhook_stats(database)
    return (stats.accepted_count, stats.replay_count, stats.conflict_count)


def _outcomes(database: Database) -> list[tuple[str, str, str]]:
    with database.connection() as connection:
        rows = connection.execute(
            "SELECT reason_code, origin, outcome_class FROM outcomes ORDER BY outcome_id"
        ).fetchall()
    return [(cast("str", row[0]), cast("str", row[1]), cast("str", row[2])) for row in rows]


# --- locked schema -----------------------------------------------------------


def test_schema_constant_matches_the_published_ddl() -> None:
    assert SCHEMA_SQL.strip() == _published_ddl().strip(), (
        "the shipped schema must stay byte-identical to docs/SPEC.md section 7"
    )
    assert "IF NOT EXISTS" not in SCHEMA_SQL, "the locked DDL is applied exactly once"


def test_initialize_applies_the_published_structure(
    tmp_path: Path, database: Database
) -> None:
    published = tmp_path / "published.sqlite3"
    statement_connection = sqlite3.connect(published)
    try:
        statement_connection.execute("PRAGMA foreign_keys = ON")
        for statement in _statements():
            statement_connection.execute(statement)
    finally:
        statement_connection.close()

    with database.connection() as connection:
        shipped_names = _schema_names(connection)
    with sqlite3.connect(published) as connection:
        published_names = _schema_names(connection)
    assert shipped_names == published_names

    for name in ("observations", "transactions", "outcomes"):
        with database.connection() as connection:
            shipped_columns = _columns(connection, name)
        with sqlite3.connect(published) as connection:
            published_columns = _columns(connection, name)
        assert shipped_columns == published_columns, f"{name} columns must match the SPEC"


def _schema_names(connection: sqlite3.Connection) -> list[tuple[str, str, str]]:
    rows = connection.execute(
        "SELECT type, name, tbl_name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
        " ORDER BY type, name"
    ).fetchall()
    return [(cast("str", row[0]), cast("str", row[1]), cast("str", row[2])) for row in rows]


def _columns(connection: sqlite3.Connection, table: str) -> list[tuple[str, str, int, str]]:
    rows = connection.execute(f"PRAGMA table_info({table})").fetchall()
    return [
        (cast("str", row[1]), cast("str", row[2]), cast("int", row[3]), cast("str", row[4]))
        for row in rows
    ]


def test_initialize_is_idempotent_and_seeds_one_counter_row(database: Database) -> None:
    database.initialize()
    with database.connection() as connection:
        names = {row[1] for row in _schema_names(connection)}
    assert {
        "deliveries",
        "observations",
        "statements",
        "transactions",
        "obligations",
        "outcomes",
        "outcome_observations",
        "outcome_transactions",
        "webhook_stats",
    } <= names
    assert _stats(database) == (0, 0, 0)


def test_every_connection_applies_the_locked_pragmas(database: Database) -> None:
    for _ in range(2):
        with database.connection() as connection:
            assert str(_pragma(connection, "journal_mode")).lower() == "wal"
            assert _pragma(connection, "foreign_keys") == 1
            assert _pragma(connection, "busy_timeout") == 5000
            assert _pragma(connection, "synchronous") == 1  # NORMAL


def _pragma(connection: sqlite3.Connection, name: str) -> str | int:
    row = connection.execute(f"PRAGMA {name}").fetchone()
    assert row is not None
    return cast("str | int", row[0])


def test_a_failed_transaction_rolls_back_every_row(database: Database) -> None:
    with pytest.raises(RuntimeError, match="forced"):
        with database.transaction() as connection:
            connection.execute(
                "INSERT INTO statements (statement_id, content_sha256, filename, provider,"
                " row_count, imported_at) VALUES (?, ?, ?, ?, ?, ?)",
                (STATEMENT_ID, CONTENT_SHA256, "synthetic.csv", None, 0, format_utc(RECEIVED_AT)),
            )
            raise RuntimeError("forced")
    assert _count(database, "statements") == 0


# --- delivery writes ---------------------------------------------------------


def test_accepted_delivery_persists_one_observation_and_one_count(database: Database) -> None:
    result = record_delivery(database, attempt=_attempt(), effect=_observation())

    assert result.disposition is DeliveryDisposition.ACCEPTED
    assert result.delivery_id == DELIVERY_ID
    assert _stats(database) == (1, 0, 0)
    assert _count(database, "deliveries") == 1
    assert _count(database, "observations") == 1
    assert _count(database, "outcomes") == 0

    with database.connection() as connection:
        delivery = connection.execute(
            "SELECT transport_scope, source_event_id, payload_sha256, received_at"
            " FROM deliveries"
        ).fetchone()
        observation = connection.execute(
            "SELECT provider, parser_version, amount_minor, typeof(amount_minor), currency,"
            " reference_sha256, source_timestamp, observed_on, observed_at, received_at"
            " FROM observations"
        ).fetchone()
    assert delivery == (
        TRANSPORT_SCOPE,
        EVENT,
        PAYLOAD_HASH,
        format_utc(RECEIVED_AT),
    )
    assert observation is not None
    assert observation[0:5] == ("yape", "yape/v1", 2500, "integer", "PEN")
    assert observation[5] == hash_reference("OP-SYNTH-0001")
    assert observation[6] is None, "no provider timestamp may be invented"
    assert observation[7:10] == (
        "2026-01-15",
        format_utc(OBSERVED_AT),
        format_utc(RECEIVED_AT),
    )


def test_scope_event_conflict_uses_the_stored_delivery_identity(database: Database) -> None:
    # The unique (transport_scope, source_event_id) pair is the authority even if
    # a stored row carries a different delivery identity (a digest-prefix
    # collision); the existing row is never modified or duplicated.
    stored_delivery_id = "dlv_" + "f" * 32
    with database.connection() as connection:
        connection.execute(
            "INSERT INTO deliveries (delivery_id, transport_scope, source_event_id,"
            " payload_sha256, received_at) VALUES (?, ?, ?, ?, ?)",
            (stored_delivery_id, TRANSPORT_SCOPE, EVENT, PAYLOAD_HASH, format_utc(RECEIVED_AT)),
        )

    result = record_delivery(
        database, attempt=_attempt(OTHER_PAYLOAD_HASH), effect=_observation(amount="30.00")
    )

    assert result.disposition is DeliveryDisposition.CONFLICT
    assert result.delivery_id == stored_delivery_id
    assert _stats(database) == (0, 0, 1)
    assert _count(database, "deliveries") == 1
    assert _count(database, "observations") == 0


def test_missing_reference_is_stored_as_null(database: Database) -> None:
    record_delivery(database, attempt=_attempt(), effect=_observation(reference=None))
    with database.connection() as connection:
        value = connection.execute("SELECT reference_sha256 FROM observations").fetchone()
    assert value == (None,), "a blank reference is never the hash of an empty string"


def test_replay_of_an_identical_payload_writes_no_second_effect(database: Database) -> None:
    record_delivery(database, attempt=_attempt(), effect=_observation())
    replay = record_delivery(database, attempt=_attempt(), effect=_observation())

    assert replay.disposition is DeliveryDisposition.REPLAY
    assert replay.delivery_id == DELIVERY_ID
    assert _stats(database) == (1, 1, 0)
    stats = read_webhook_stats(database)
    assert stats.admitted_count == 2
    assert stats.retry_count == 1
    assert _count(database, "deliveries") == 1
    assert _count(database, "observations") == 1
    assert _count(database, "outcomes") == 0
    with database.connection() as connection:
        received = connection.execute("SELECT received_at FROM observations").fetchone()
    assert received == (format_utc(RECEIVED_AT),), "a replay changes no evidence"


def test_conflict_is_recorded_once_per_distinct_payload(database: Database) -> None:
    record_delivery(database, attempt=_attempt(), effect=_observation())

    first = record_delivery(
        database,
        attempt=_attempt(OTHER_PAYLOAD_HASH),
        effect=_observation(amount="30.00"),
    )
    assert first.disposition is DeliveryDisposition.CONFLICT
    assert first.delivery_id == DELIVERY_ID
    assert _stats(database) == (1, 0, 1)
    assert _outcomes(database) == [("EVENT_ID_CONFLICT", "ingestion", "CONTRADICTORY")]

    repeat = record_delivery(
        database,
        attempt=_attempt(OTHER_PAYLOAD_HASH),
        effect=_observation(amount="30.00"),
    )
    assert repeat.disposition is DeliveryDisposition.CONFLICT
    assert _stats(database) == (1, 0, 2)
    assert _outcomes(database) == [("EVENT_ID_CONFLICT", "ingestion", "CONTRADICTORY")]

    third = record_delivery(
        database,
        attempt=_attempt("d" * 64),
        effect=_observation(amount="40.00"),
    )
    assert third.disposition is DeliveryDisposition.CONFLICT
    assert _stats(database) == (1, 0, 3)
    assert _outcomes(database) == [("EVENT_ID_CONFLICT", "ingestion", "CONTRADICTORY")] * 2

    with database.connection() as connection:
        delivery = connection.execute(
            "SELECT payload_sha256 FROM deliveries WHERE delivery_id = ?", (DELIVERY_ID,)
        ).fetchone()
        observation = connection.execute("SELECT amount_minor FROM observations").fetchone()
        outcome = connection.execute(
            "SELECT outcome_id, explanation, created_at FROM outcomes ORDER BY outcome_id"
        ).fetchall()
    assert delivery == (PAYLOAD_HASH,), "a conflict never rewrites the existing delivery"
    assert observation == (2500,), "a conflict never rewrites the existing observation"
    assert outcome
    for outcome_id, explanation, created_at in outcome:
        assert outcome_id.startswith("exc_")
        assert explanation == (
            "the same source event identity was re-delivered with a different canonical payload"
        )
        assert "30.00" not in explanation and "40.00" not in explanation
        assert datetime.fromisoformat(cast("str", created_at).replace("Z", "+00:00")).tzinfo


@pytest.mark.parametrize(
    "code",
    [IngestionCode.UNKNOWN_PROVIDER_FORMAT, IngestionCode.MALFORMED_PAYLOAD],
)
def test_semantic_rejection_is_persisted_without_an_observation(
    database: Database, code: IngestionCode
) -> None:
    result = record_delivery(
        database, attempt=_attempt(), effect=IngestionException(code=code)
    )

    assert result.disposition is DeliveryDisposition.ACCEPTED
    assert _stats(database) == (1, 0, 0)
    assert _count(database, "deliveries") == 1
    assert _count(database, "observations") == 0
    assert _outcomes(database) == [(code.value, "ingestion", "CONTRADICTORY")]

    replay = record_delivery(
        database, attempt=_attempt(), effect=IngestionException(code=code)
    )
    assert replay.disposition is DeliveryDisposition.REPLAY
    assert _stats(database) == (1, 1, 0)
    assert _count(database, "outcomes") == 1


def test_an_exception_effect_may_not_claim_a_conflict() -> None:
    with pytest.raises(StorageError, match="ingestion_code_invalid"):
        IngestionException(code=IngestionCode.EVENT_ID_CONFLICT)


def test_accepted_write_rolls_back_evidence_and_counter_together(database: Database) -> None:
    _fail_on(database, "observations")
    with pytest.raises(sqlite3.IntegrityError):
        record_delivery(database, attempt=_attempt(), effect=_observation())

    assert _stats(database) == (0, 0, 0)
    assert _count(database, "deliveries") == 0
    assert _count(database, "observations") == 0


def test_replay_write_rolls_back_the_counter_on_failure(database: Database) -> None:
    record_delivery(database, attempt=_attempt(), effect=_observation())
    _fail_on_update(database, "webhook_stats")
    with pytest.raises(sqlite3.IntegrityError):
        record_delivery(database, attempt=_attempt(), effect=_observation())
    assert _stats(database) == (1, 0, 0)


def test_conflict_write_rolls_back_its_exception_and_counter(database: Database) -> None:
    record_delivery(database, attempt=_attempt(), effect=_observation())
    _fail_on_update(database, "webhook_stats")
    with pytest.raises(sqlite3.IntegrityError):
        record_delivery(
            database, attempt=_attempt(OTHER_PAYLOAD_HASH), effect=_observation(amount="30.00")
        )
    assert _stats(database) == (1, 0, 0)
    assert _count(database, "outcomes") == 0


def _fail_on(database: Database, table: str) -> None:
    with database.connection() as connection:
        connection.execute(
            f"CREATE TRIGGER fail_insert BEFORE INSERT ON {table}"
            " BEGIN SELECT RAISE(ABORT, 'forced'); END"
        )


def _fail_on_update(database: Database, table: str) -> None:
    with database.connection() as connection:
        connection.execute(
            f"CREATE TRIGGER fail_update BEFORE UPDATE ON {table}"
            " BEGIN SELECT RAISE(ABORT, 'forced'); END"
        )


# --- input invariants --------------------------------------------------------


def test_delivery_attempt_rejects_an_unbounded_digest(database: Database) -> None:
    with pytest.raises(StorageError, match="payload_sha256_invalid"):
        record_delivery(
            database, attempt=_attempt("A" * 64), effect=_observation()
        )


def test_observation_must_match_its_delivery_attempt(database: Database) -> None:
    other_delivery = derive_delivery_id(DEVICE, new_source_event_id("evt-synthetic-0002"))
    with pytest.raises(StorageError, match="effect_delivery_mismatch"):
        record_delivery(
            database,
            attempt=_attempt(),
            effect=_observation(delivery_id=cast("str", other_delivery)),
        )
    assert _stats(database) == (0, 0, 0)


def test_observation_and_attempt_share_one_received_instant(database: Database) -> None:
    later = NotificationObservation(
        observation_id=OBSERVATION_ID,
        delivery_id=DELIVERY_ID,
        provider=Provider.YAPE,
        parser_version="yape/v1",
        money=Money(2500, "PEN"),
        observed_on=OBSERVED_ON,
        observed_at=OBSERVED_AT,
        received_at=datetime(2026, 1, 15, 14, 32, 10, tzinfo=UTC),
    )
    with pytest.raises(StorageError, match="effect_received_at_mismatch"):
        record_delivery(database, attempt=_attempt(), effect=later)


# --- statement reads and writes ---------------------------------------------


def test_statement_import_persists_rows_with_derived_identities(database: Database) -> None:
    write = record_statement(
        database,
        _statement_import(_transaction(1), _transaction(2, amount="10.00")),
    )

    assert write.replayed is False
    assert write.statement_id == STATEMENT_ID
    assert write.row_count == 2
    assert _count(database, "statements") == 1
    assert _count(database, "transactions") == 2

    statements = read_statements(database)
    assert len(statements) == 1
    assert statements[0].statement_id == STATEMENT_ID
    assert statements[0].provider is Provider.YAPE
    assert statements[0].row_count == 2

    transactions = read_transactions(database)
    assert [transaction.row_number for transaction in transactions] == [1, 2]
    assert [transaction.money.amount_minor for transaction in transactions] == [2500, 1000]
    assert transactions[0].booked_on == OBSERVED_ON
    assert transactions[0].reference_sha256 == hash_reference("OP-SYNTH-0001")


def test_statement_replay_inserts_no_rows_and_keeps_the_stored_statement(
    database: Database,
) -> None:
    record_statement(database, _statement_import(_transaction(1)))
    replay = record_statement(database, _statement_import(_transaction(1), _transaction(2)))

    assert replay.replayed is True
    assert replay.statement_id == STATEMENT_ID
    assert replay.row_count == 1
    assert _count(database, "statements") == 1
    assert _count(database, "transactions") == 1


def test_identical_statement_rows_are_two_transactions(database: Database) -> None:
    write = record_statement(
        database,
        _statement_import(_transaction(1), _transaction(2)),
    )
    assert write.row_count == 2
    transactions = read_transactions(database)
    assert len(transactions) == 2
    assert len({transaction.transaction_id for transaction in transactions}) == 2
    assert transactions[0].money == transactions[1].money


def test_statement_write_rolls_back_statement_and_rows_together(database: Database) -> None:
    _fail_on(database, "transactions")
    with pytest.raises(sqlite3.IntegrityError):
        record_statement(database, _statement_import(_transaction(1)))
    assert _count(database, "statements") == 0
    assert _count(database, "transactions") == 0


def test_statement_import_rejects_rows_from_another_statement() -> None:
    foreign = FinancialTransaction(
        transaction_id=derive_transaction_id("stmt_" + "2" * 32, 1),
        statement_id="stmt_" + "2" * 32,
        row_number=1,
        money=Money(2500, "PEN"),
        booked_on=OBSERVED_ON,
    )
    with pytest.raises(StorageError, match="statement_row_mismatch"):
        _statement_import(foreign)


def test_read_observations_round_trips_domain_values(database: Database) -> None:
    record_delivery(database, attempt=_attempt(), effect=_observation())
    observations = read_observations(database)

    assert len(observations) == 1
    observation = observations[0]
    assert observation.observation_id == OBSERVATION_ID
    assert observation.delivery_id == DELIVERY_ID
    assert observation.provider is Provider.YAPE
    assert observation.parser_version == "yape/v1"
    assert observation.money == parse_money("25.00")
    assert observation.observed_on == OBSERVED_ON
    assert observation.observed_at == OBSERVED_AT
    assert observation.received_at == RECEIVED_AT
    assert observation.reference_sha256 == hash_reference("OP-SYNTH-0001")
    assert observation.source_timestamp is None
