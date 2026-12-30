"""SQLite storage: one database file, WAL, and one explicit transaction per write.

Every connection applies the locked pragmas (``journal_mode=WAL``,
``foreign_keys=ON``, ``busy_timeout``, ``synchronous=NORMAL``) before it is
returned, and every write path opens its own connection and takes the write lock
up front with ``BEGIN IMMEDIATE``. That is what makes two concurrent deliveries
of the same identity serialize on the database lock instead of racing between a
read check and an insert: exactly one inserts, and the other becomes a replay or
a conflict.

Counters move inside the same transaction as the row that justifies them, so
telemetry can never drift from evidence: a failed write rolls back the delivery,
its observation or exception, and the counter together. Only identifiers,
digests, reason codes, fixed explanations, dates, and instants are stored; the
raw request, notification text, device code, and clear-text references never
enter this module.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from itertools import batched
from pathlib import Path
from typing import Final, cast

from ..domain import (
    DeliveryId,
    FinancialTransaction,
    Money,
    NotificationObservation,
    ObservationId,
    Provider,
    ReferenceDigest,
    SourceEventId,
    TransactionId,
    ensure_utc,
    format_utc,
    parse_utc,
    require_delivery_id,
    require_source_event_id,
    require_statement_id,
)
from .schema import schema_statements

_DIGEST: Final = re.compile(r"[0-9a-f]{64}")
MAX_FILENAME_LENGTH: Final = 255
_COUNTER_COLUMNS: Final = frozenset({"accepted_count", "replay_count", "conflict_count"})

_EXPLANATIONS: Final = {
    "UNKNOWN_PROVIDER_FORMAT": (
        "no registered parser version recognizes the reported provider format"
    ),
    "MALFORMED_PAYLOAD": "authenticated delivery is not a usable notification payload",
    "EVENT_ID_CONFLICT": (
        "the same source event identity was re-delivered with a different canonical payload"
    ),
}


class StorageError(RuntimeError):
    """A storage invariant failed; ``code`` is the whole message."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class WebhookStats:
    """The singleton webhook counters; totals are derived, never stored twice."""

    accepted_count: int
    replay_count: int
    conflict_count: int

    @property
    def admitted_count(self) -> int:
        """Every authenticated, size-checked, envelope-valid attempt."""
        return self.accepted_count + self.replay_count + self.conflict_count

    @property
    def retry_count(self) -> int:
        """Repeats of an existing delivery identity: replays plus conflicts."""
        return self.replay_count + self.conflict_count


class Database:
    """A SQLite file plus the connection policy applied to every connection."""

    def __init__(self, path: Path | str, *, busy_timeout_ms: int = 5000) -> None:
        if (
            isinstance(busy_timeout_ms, bool)
            or not isinstance(busy_timeout_ms, int)
            or not 0 <= busy_timeout_ms <= 60_000
        ):
            raise StorageError("busy_timeout_invalid")
        self._path = Path(path)
        self._busy_timeout_ms = busy_timeout_ms

    def connect(self) -> sqlite3.Connection:
        """Open one connection with the locked pragmas; the caller closes it."""
        connection = sqlite3.connect(self._path, isolation_level=None)
        try:
            # busy_timeout comes first so a concurrent connection waits instead
            # of failing while the write lock is briefly held by another writer.
            connection.execute(f"PRAGMA busy_timeout = {self._busy_timeout_ms}")
            # WAL is a persistent database property; check it on every connection
            # and only take the write lock when the file is not already in WAL.
            mode = connection.execute("PRAGMA journal_mode").fetchone()
            if mode is None or str(mode[0]).lower() != "wal":
                applied = connection.execute("PRAGMA journal_mode = WAL").fetchone()
                if applied is None or str(applied[0]).lower() != "wal":
                    raise StorageError("journal_mode_unavailable")
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("PRAGMA synchronous = NORMAL")
            enabled = connection.execute("PRAGMA foreign_keys").fetchone()
            if enabled is None or enabled[0] != 1:
                raise StorageError("foreign_keys_unavailable")
        except BaseException:
            connection.close()
            raise
        return connection

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        connection = self.connect()
        try:
            yield connection
        finally:
            connection.close()

    @contextmanager
    def read_snapshot(self) -> Iterator[sqlite3.Connection]:
        """One deferred read transaction: every SELECT sees one WAL snapshot."""
        with self.connection() as connection, connection:
            connection.execute("BEGIN DEFERRED")
            yield connection

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """One ``BEGIN IMMEDIATE`` boundary: commit all, or roll back all."""
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                yield connection
            except BaseException:
                try:
                    connection.execute("ROLLBACK")
                except sqlite3.Error:
                    # SQLite may already have rolled back; closing the
                    # connection finishes the cleanup without masking the cause.
                    pass
                raise
            connection.execute("COMMIT")

    def initialize(self) -> None:
        """Apply the locked schema once; a second call is a no-op."""
        with self.transaction() as connection:
            existing = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'webhook_stats'"
            ).fetchone()
            if existing is not None:
                # NULL means legacy provenance. Never rewrite historical statements.
                columns = connection.execute("PRAGMA table_info(statements)")
                if not any(row[1] == "source_kind" for row in columns):
                    connection.execute(
                        "ALTER TABLE statements ADD COLUMN source_kind TEXT"
                        " CHECK (source_kind IN ('csv', 'yape_report'))"
                    )
                return
            for statement in schema_statements():
                connection.execute(statement)


# --- webhook delivery writes -------------------------------------------------


class DeliveryDisposition(StrEnum):
    """What one admitted delivery did to the database."""

    ACCEPTED = "accepted"
    REPLAY = "replay"
    CONFLICT = "conflict"


class IngestionCode(StrEnum):
    """The closed ingestion reason-code vocabulary (``origin = 'ingestion'``)."""

    UNKNOWN_PROVIDER_FORMAT = "UNKNOWN_PROVIDER_FORMAT"
    MALFORMED_PAYLOAD = "MALFORMED_PAYLOAD"
    EVENT_ID_CONFLICT = "EVENT_ID_CONFLICT"


@dataclass(frozen=True, slots=True)
class IngestionException:
    """An authenticated delivery that is visible but is not money."""

    code: IngestionCode

    def __post_init__(self) -> None:
        if not isinstance(self.code, IngestionCode) or self.code is IngestionCode.EVENT_ID_CONFLICT:
            raise StorageError("ingestion_code_invalid")


@dataclass(frozen=True, slots=True)
class DeliveryAttempt:
    """One authenticated delivery identity and its canonical payload digest."""

    delivery_id: DeliveryId
    transport_scope: str
    source_event_id: SourceEventId
    payload_sha256: str
    received_at: datetime

    def __post_init__(self) -> None:
        require_delivery_id(self.delivery_id)
        require_source_event_id(self.source_event_id)
        if not isinstance(self.transport_scope, str) or not 1 <= len(self.transport_scope) <= 128:
            raise StorageError("transport_scope_invalid")
        if (
            not isinstance(self.payload_sha256, str)
            or _DIGEST.fullmatch(self.payload_sha256) is None
        ):
            raise StorageError("payload_sha256_invalid")
        object.__setattr__(self, "received_at", ensure_utc(self.received_at))


@dataclass(frozen=True, slots=True)
class DeliveryResult:
    """The disposition and the logical delivery identity the caller must echo."""

    disposition: DeliveryDisposition
    delivery_id: DeliveryId


def record_delivery(
    database: Database,
    *,
    attempt: DeliveryAttempt,
    effect: NotificationObservation | IngestionException,
) -> DeliveryResult:
    """Persist one admitted delivery in a single ``BEGIN IMMEDIATE`` transaction.

    A new identity inserts the delivery plus exactly one effect and increments
    ``accepted_count``. An existing identity with the same canonical payload hash
    increments ``replay_count`` only. An existing identity with a different hash
    inserts at most one exception per distinct hash and increments
    ``conflict_count``, never touching the existing rows.
    """
    if isinstance(effect, NotificationObservation):
        _require_effect_matches(attempt, effect)
    with database.transaction() as connection:
        existing = _existing_delivery(connection, attempt)
        if existing is None:
            _insert_delivery(connection, attempt)
            if isinstance(effect, NotificationObservation):
                _insert_observation(connection, effect)
            else:
                _insert_ingestion_exception(
                    connection,
                    outcome_id=_ingestion_outcome_id(effect.code.value, attempt.delivery_id),
                    code=effect.code,
                    delivery_id=attempt.delivery_id,
                    created_at=attempt.received_at,
                )
            _bump(connection, "accepted_count")
            return DeliveryResult(DeliveryDisposition.ACCEPTED, attempt.delivery_id)

        existing_delivery_id, existing_payload_sha256 = existing
        if existing_payload_sha256 == attempt.payload_sha256:
            _bump(connection, "replay_count")
            return DeliveryResult(DeliveryDisposition.REPLAY, existing_delivery_id)

        _insert_ingestion_exception(
            connection,
            outcome_id=_ingestion_outcome_id(
                IngestionCode.EVENT_ID_CONFLICT.value,
                existing_delivery_id,
                attempt.payload_sha256,
            ),
            code=IngestionCode.EVENT_ID_CONFLICT,
            delivery_id=existing_delivery_id,
            created_at=attempt.received_at,
            ignore_existing=True,
        )
        _bump(connection, "conflict_count")
        return DeliveryResult(DeliveryDisposition.CONFLICT, existing_delivery_id)


def _require_effect_matches(
    attempt: DeliveryAttempt, observation: NotificationObservation
) -> None:
    if observation.delivery_id != attempt.delivery_id:
        raise StorageError("effect_delivery_mismatch")
    if observation.received_at != attempt.received_at:
        raise StorageError("effect_received_at_mismatch")


def _existing_delivery(
    connection: sqlite3.Connection, attempt: DeliveryAttempt
) -> tuple[DeliveryId, str] | None:
    row = connection.execute(
        "SELECT delivery_id, payload_sha256 FROM deliveries WHERE delivery_id = ?",
        (attempt.delivery_id,),
    ).fetchone()
    if row is None:
        row = connection.execute(
            "SELECT delivery_id, payload_sha256 FROM deliveries"
            " WHERE transport_scope = ? AND source_event_id = ?",
            (attempt.transport_scope, attempt.source_event_id),
        ).fetchone()
    if row is None:
        return None
    return (cast(DeliveryId, row[0]), cast(str, row[1]))


def _insert_delivery(connection: sqlite3.Connection, attempt: DeliveryAttempt) -> None:
    connection.execute(
        "INSERT INTO deliveries (delivery_id, transport_scope, source_event_id,"
        " payload_sha256, received_at) VALUES (?, ?, ?, ?, ?)",
        (
            attempt.delivery_id,
            attempt.transport_scope,
            attempt.source_event_id,
            attempt.payload_sha256,
            format_utc(attempt.received_at),
        ),
    )


def _insert_observation(
    connection: sqlite3.Connection, observation: NotificationObservation
) -> None:
    connection.execute(
        "INSERT INTO observations (observation_id, delivery_id, provider, parser_version,"
        " amount_minor, currency, reference_sha256, source_timestamp, observed_on,"
        " observed_at, received_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            observation.observation_id,
            observation.delivery_id,
            observation.provider.value,
            observation.parser_version,
            observation.money.amount_minor,
            observation.money.currency,
            observation.reference_sha256,
            None
            if observation.source_timestamp is None
            else format_utc(observation.source_timestamp),
            observation.observed_on.isoformat(),
            format_utc(observation.observed_at),
            format_utc(observation.received_at),
        ),
    )


def _ingestion_outcome_id(code: str, delivery_id: str, payload_sha256: str = "") -> str:
    """Deterministic exception identity: one per delivery/reason, one per hash."""
    parts = ("ingestion", code, delivery_id, payload_sha256)
    preimage = "\x1f".join(part for part in parts if part)
    return "exc_" + hashlib.sha256(preimage.encode("ascii")).hexdigest()[:32]


def _insert_ingestion_exception(
    connection: sqlite3.Connection,
    *,
    outcome_id: str,
    code: IngestionCode,
    delivery_id: str,
    created_at: datetime,
    ignore_existing: bool = False,
) -> None:
    statement = "INSERT OR IGNORE INTO outcomes" if ignore_existing else "INSERT INTO outcomes"
    connection.execute(
        f"{statement} (outcome_id, origin, outcome_class, reason_code, explanation,"
        " delivery_id, created_at) VALUES (?, 'ingestion', 'CONTRADICTORY', ?, ?, ?, ?)",
        (
            outcome_id,
            code.value,
            _EXPLANATIONS[code.value],
            delivery_id,
            format_utc(created_at),
        ),
    )


def _bump(connection: sqlite3.Connection, column: str) -> None:
    if column not in _COUNTER_COLUMNS:
        raise StorageError("counter_invalid")
    cursor = connection.execute(
        f"UPDATE webhook_stats SET {column} = {column} + 1 WHERE singleton = 1"
    )
    if cursor.rowcount != 1:
        raise StorageError("stats_row_missing")


# --- statement imports -------------------------------------------------------


@dataclass(frozen=True, slots=True)
class StatementImport:
    """One parsed statement file, ready to be written atomically."""

    statement_id: str
    content_sha256: str
    filename: str
    provider: Provider | None
    transactions: tuple[FinancialTransaction, ...]
    imported_at: datetime

    def __post_init__(self) -> None:
        require_statement_id(self.statement_id)
        if (
            not isinstance(self.content_sha256, str)
            or _DIGEST.fullmatch(self.content_sha256) is None
        ):
            raise StorageError("content_sha256_invalid")
        if (
            not isinstance(self.filename, str)
            or not 1 <= len(self.filename) <= MAX_FILENAME_LENGTH
        ):
            raise StorageError("filename_invalid")
        if self.provider is not None and not isinstance(self.provider, Provider):
            raise StorageError("provider_invalid")
        row_numbers = tuple(transaction.row_number for transaction in self.transactions)
        if row_numbers != tuple(range(1, len(self.transactions) + 1)):
            raise StorageError("statement_rows_invalid")
        for transaction in self.transactions:
            if transaction.statement_id != self.statement_id:
                raise StorageError("statement_row_mismatch")
        object.__setattr__(self, "imported_at", ensure_utc(self.imported_at))


@dataclass(frozen=True, slots=True)
class StatementImportResult:
    """What one import did: a new statement, or a no-op replay of a stored one."""

    statement_id: str
    row_count: int
    replayed: bool


class StatementOverlap(StorageError):
    """The incoming row may already be in an earlier report."""

    def __init__(self, row_number: int) -> None:
        self.row_number = row_number
        super().__init__("statement_overlap")


def _reject_report_overlap(connection: sqlite3.Connection, statement: StatementImport) -> None:
    # Index the bounded incoming report, not the entire payment history. Keep the
    # first row number for each key without removing identical legitimate rows.
    incoming: dict[tuple[int, str, str], int] = {}
    for txn in statement.transactions:
        if txn.source_timestamp is not None:
            key = (txn.money.amount_minor, txn.money.currency, format_utc(txn.source_timestamp))
            incoming.setdefault(key, txn.row_number)
    if not incoming or statement.provider is None:
        return
    prior = connection.execute(
        "SELECT t.amount_minor, t.currency, t.source_timestamp FROM transactions AS t"
        " JOIN statements AS s ON t.statement_id = s.statement_id"
        " WHERE s.provider = ? AND t.source_timestamp IS NOT NULL"
        " AND (s.source_kind = 'yape_report' OR (s.source_kind IS NULL AND s.filename = ?))",
        (statement.provider.value, statement.filename),
    )
    first = min((incoming[key] for key in prior if key in incoming), default=None)
    if first is not None:
        raise StatementOverlap(first)


def record_statement(
    database: Database, statement: StatementImport, *, reject_overlap: bool = False
) -> StatementImportResult:
    """Insert one statement and every row in a single ``BEGIN IMMEDIATE``.

    Importing the same exact file again returns the stored statement without
    inserting a row, so ``transaction_id`` values stay unchanged.
    """
    with database.transaction() as connection:
        existing = connection.execute(
            "SELECT statement_id, row_count FROM statements"
            " WHERE statement_id = ? OR content_sha256 = ?",
            (statement.statement_id, statement.content_sha256),
        ).fetchone()
        if existing is not None:
            return StatementImportResult(
                statement_id=cast("str", existing[0]),
                row_count=cast("int", existing[1]),
                replayed=True,
            )
        if reject_overlap:
            _reject_report_overlap(connection, statement)
        connection.execute(
            "INSERT INTO statements (statement_id, content_sha256, filename, provider,"
            " row_count, imported_at, source_kind) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                statement.statement_id,
                statement.content_sha256,
                statement.filename,
                None if statement.provider is None else statement.provider.value,
                len(statement.transactions),
                format_utc(statement.imported_at),
                "yape_report" if reject_overlap else "csv",
            ),
        )
        connection.executemany(
            "INSERT INTO transactions (transaction_id, statement_id, row_number,"
            " amount_minor, currency, booked_on, reference_sha256, source_timestamp)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    transaction.transaction_id,
                    transaction.statement_id,
                    transaction.row_number,
                    transaction.money.amount_minor,
                    transaction.money.currency,
                    transaction.booked_on.isoformat(),
                    transaction.reference_sha256,
                    None
                    if transaction.source_timestamp is None
                    else format_utc(transaction.source_timestamp),
                )
                for transaction in statement.transactions
            ],
        )
        return StatementImportResult(
            statement_id=statement.statement_id,
            row_count=len(statement.transactions),
            replayed=False,
        )


# --- reads -------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class StatementRecord:
    """A stored statement's metadata, including its reference scope."""

    statement_id: str
    content_sha256: str
    filename: str
    provider: Provider | None
    row_count: int
    imported_at: datetime


def read_webhook_stats_from_connection(connection: sqlite3.Connection) -> WebhookStats:
    row = connection.execute(
        "SELECT accepted_count, replay_count, conflict_count"
        " FROM webhook_stats WHERE singleton = 1"
    ).fetchone()
    if row is None:
        raise StorageError("stats_row_missing")
    return WebhookStats(
        accepted_count=cast("int", row[0]),
        replay_count=cast("int", row[1]),
        conflict_count=cast("int", row[2]),
    )


def read_webhook_stats(database: Database) -> WebhookStats:
    with database.connection() as connection:
        return read_webhook_stats_from_connection(connection)


def read_statements(database: Database) -> tuple[StatementRecord, ...]:
    with database.connection() as connection:
        rows = connection.execute(
            "SELECT statement_id, content_sha256, filename, provider, row_count, imported_at"
            " FROM statements ORDER BY imported_at, statement_id"
        ).fetchall()
    return tuple(
        StatementRecord(
            statement_id=cast("str", row[0]),
            content_sha256=cast("str", row[1]),
            filename=cast("str", row[2]),
            provider=None if row[3] is None else Provider(cast("str", row[3])),
            row_count=cast("int", row[4]),
            imported_at=parse_utc(cast("str", row[5])),
        )
        for row in rows
    )


def read_observations_from_connection(
    connection: sqlite3.Connection,
) -> tuple[NotificationObservation, ...]:
    rows = connection.execute(
        "SELECT observation_id, delivery_id, provider, parser_version, amount_minor,"
        " currency, reference_sha256, source_timestamp, observed_on, observed_at,"
        " received_at FROM observations ORDER BY observed_at, observation_id"
    ).fetchall()
    return tuple(
        NotificationObservation(
            observation_id=cast(ObservationId, row[0]),
            delivery_id=cast(DeliveryId, row[1]),
            provider=Provider(cast("str", row[2])),
            parser_version=cast("str", row[3]),
            money=Money(cast("int", row[4]), cast("str", row[5])),
            reference_sha256=cast(ReferenceDigest | None, row[6]),
            source_timestamp=None if row[7] is None else parse_utc(cast("str", row[7])),
            observed_on=date.fromisoformat(cast(str, row[8])),
            observed_at=parse_utc(cast("str", row[9])),
            received_at=parse_utc(cast("str", row[10])),
        )
        for row in rows
    )


def read_observations(database: Database) -> tuple[NotificationObservation, ...]:
    with database.connection() as connection:
        return read_observations_from_connection(connection)


def read_transactions_from_connection(
    connection: sqlite3.Connection,
) -> tuple[FinancialTransaction, ...]:
    rows = connection.execute(
        "SELECT transaction_id, statement_id, row_number, amount_minor, currency,"
        " booked_on, reference_sha256, source_timestamp FROM transactions"
        " ORDER BY statement_id, row_number"
    ).fetchall()
    return tuple(
        FinancialTransaction(
            transaction_id=cast(TransactionId, row[0]),
            statement_id=cast("str", row[1]),
            row_number=cast("int", row[2]),
            money=Money(cast("int", row[3]), cast("str", row[4])),
            booked_on=date.fromisoformat(cast(str, row[5])),
            reference_sha256=cast(ReferenceDigest | None, row[6]),
            source_timestamp=None if row[7] is None else parse_utc(cast("str", row[7])),
        )
        for row in rows
    )


def read_transactions(database: Database) -> tuple[FinancialTransaction, ...]:
    with database.connection() as connection:
        return read_transactions_from_connection(connection)


def read_scoped_transactions_from_connection(
    connection: sqlite3.Connection,
) -> tuple[tuple[FinancialTransaction, Provider | None], ...]:
    rows = connection.execute(
        "SELECT t.transaction_id, t.statement_id, t.row_number, t.amount_minor,"
        " t.currency, t.booked_on, t.reference_sha256, t.source_timestamp, s.provider"
        " FROM transactions AS t"
        " INNER JOIN statements AS s ON s.statement_id = t.statement_id"
        " ORDER BY t.statement_id, t.row_number"
    ).fetchall()
    return tuple(
        (
            FinancialTransaction(
                transaction_id=cast(TransactionId, row[0]),
                statement_id=cast("str", row[1]),
                row_number=cast("int", row[2]),
                money=Money(cast("int", row[3]), cast("str", row[4])),
                booked_on=date.fromisoformat(cast(str, row[5])),
                reference_sha256=cast(ReferenceDigest | None, row[6]),
                source_timestamp=None if row[7] is None else parse_utc(cast("str", row[7])),
            ),
            None if row[8] is None else Provider(cast("str", row[8])),
        )
        for row in rows
    )


def read_scoped_transactions(
    database: Database,
) -> tuple[tuple[FinancialTransaction, Provider | None], ...]:
    """Read every stored transaction paired with its statement's provider scope."""
    with database.connection() as connection:
        return read_scoped_transactions_from_connection(connection)


# --- reconciliation outcome persistence & reads ------------------------------


@dataclass(frozen=True, slots=True)
class ReconciliationOutcomeWrite:
    """One reconciliation-origin outcome ready for atomic persistence."""

    outcome_id: str
    outcome_class: str
    reason_code: str
    explanation: str
    role: str
    observation_ids: tuple[ObservationId, ...]
    transaction_ids: tuple[TransactionId, ...]
    created_at: datetime

    def __post_init__(self) -> None:
        if not isinstance(self.outcome_id, str) or not self.outcome_id:
            raise StorageError("outcome_id_invalid")
        if self.role not in ("MATCHED", "MEMBER"):
            raise StorageError("outcome_role_invalid")
        object.__setattr__(self, "created_at", ensure_utc(self.created_at))


@dataclass(frozen=True, slots=True)
class StoredOutcome:
    """One persisted outcome row (ingestion or reconciliation) with its members."""

    outcome_id: str
    origin: str
    outcome_class: str
    reason_code: str
    explanation: str
    delivery_id: DeliveryId | None
    created_at: datetime
    observation_ids: tuple[ObservationId, ...]
    transaction_ids: tuple[TransactionId, ...]
    role: str | None

    def within(self, observations: set[ObservationId], transactions: set[TransactionId]) -> bool:
        return observations.issuperset(self.observation_ids) and transactions.issuperset(
            self.transaction_ids
        )


def replace_reconciliation_outcomes_in_connection(
    connection: sqlite3.Connection,
    outcomes: Sequence[ReconciliationOutcomeWrite],
    *,
    examined_observation_ids: Sequence[ObservationId] | None = None,
    examined_transaction_ids: Sequence[TransactionId] | None = None,
) -> None:
    """Replace ``origin = 'reconciliation'`` outcomes inside an open transaction.

    When ``examined_observation_ids`` or ``examined_transaction_ids`` is given
    (a scoped/period run), only outcomes entirely within the examined membership
    are replaced; outcomes spanning other scopes or periods remain
    untouched. ``origin = 'ingestion'`` rows are never modified or deleted.
    """
    if examined_observation_ids is None and examined_transaction_ids is None:
        connection.execute("DELETE FROM outcomes WHERE origin = 'reconciliation'")
    else:
        examined_obs = set(examined_observation_ids or ())
        examined_txns = set(examined_transaction_ids or ())
        affected_ids = {
            outcome.outcome_id
            for outcome in read_outcomes_from_connection(connection, origin="reconciliation")
            if (outcome.observation_ids or outcome.transaction_ids)
            and outcome.within(examined_obs, examined_txns)
        }
        batch_size = connection.getlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER)
        for batch in batched(sorted(affected_ids), batch_size):
            placeholders = ",".join("?" for _ in batch)
            connection.execute(
                f"DELETE FROM outcomes WHERE origin = 'reconciliation'"
                f" AND outcome_id IN ({placeholders})",
                batch,
            )

    for outcome in outcomes:
        connection.execute(
            "INSERT INTO outcomes (outcome_id, origin, outcome_class, reason_code,"
            " explanation, delivery_id, created_at)"
            " VALUES (?, 'reconciliation', ?, ?, ?, NULL, ?)",
            (
                outcome.outcome_id,
                outcome.outcome_class,
                outcome.reason_code,
                outcome.explanation,
                format_utc(outcome.created_at),
            ),
        )
        if outcome.observation_ids:
            connection.executemany(
                "INSERT INTO outcome_observations"
                " (outcome_id, observation_id, outcome_class, role)"
                " VALUES (?, ?, ?, ?)",
                [
                    (outcome.outcome_id, obs_id, outcome.outcome_class, outcome.role)
                    for obs_id in outcome.observation_ids
                ],
            )
        if outcome.transaction_ids:
            connection.executemany(
                "INSERT INTO outcome_transactions"
                " (outcome_id, transaction_id, outcome_class, role)"
                " VALUES (?, ?, ?, ?)",
                [
                    (outcome.outcome_id, txn_id, outcome.outcome_class, outcome.role)
                    for txn_id in outcome.transaction_ids
                ],
            )


def replace_reconciliation_outcomes(
    database: Database,
    outcomes: Sequence[ReconciliationOutcomeWrite],
    *,
    examined_observation_ids: Sequence[ObservationId] | None = None,
    examined_transaction_ids: Sequence[TransactionId] | None = None,
) -> None:
    """Atomically replace ``origin = 'reconciliation'`` outcomes in one transaction."""
    with database.transaction() as connection:
        replace_reconciliation_outcomes_in_connection(
            connection,
            outcomes,
            examined_observation_ids=examined_observation_ids,
            examined_transaction_ids=examined_transaction_ids,
        )


def _validate_outcome_origin(origin: str | None) -> None:
    if origin is not None and origin not in ("ingestion", "reconciliation"):
        raise StorageError("origin_invalid")


def read_outcomes_from_connection(
    connection: sqlite3.Connection,
    *,
    origin: str | None = None,
) -> tuple[StoredOutcome, ...]:
    _validate_outcome_origin(origin)
    if origin is None:
        outcome_rows = connection.execute(
            "SELECT outcome_id, origin, outcome_class, reason_code, explanation,"
            " delivery_id, created_at FROM outcomes ORDER BY created_at, outcome_id"
        ).fetchall()
    else:
        outcome_rows = connection.execute(
            "SELECT outcome_id, origin, outcome_class, reason_code, explanation,"
            " delivery_id, created_at FROM outcomes WHERE origin = ?"
            " ORDER BY created_at, outcome_id",
            (origin,),
        ).fetchall()

    obs_rows = connection.execute(
        "SELECT outcome_id, observation_id, role FROM outcome_observations"
        " ORDER BY outcome_id, observation_id"
    ).fetchall()
    txn_rows = connection.execute(
        "SELECT outcome_id, transaction_id, role FROM outcome_transactions"
        " ORDER BY outcome_id, transaction_id"
    ).fetchall()

    obs_by_outcome: dict[str, list[ObservationId]] = {}
    txn_by_outcome: dict[str, list[TransactionId]] = {}
    role_by_outcome: dict[str, str] = {}

    for row in obs_rows:
        oid = cast("str", row[0])
        obs_by_outcome.setdefault(oid, []).append(cast(ObservationId, row[1]))
        role_by_outcome.setdefault(oid, cast("str", row[2]))
    for row in txn_rows:
        oid = cast("str", row[0])
        txn_by_outcome.setdefault(oid, []).append(cast(TransactionId, row[1]))
        role_by_outcome.setdefault(oid, cast("str", row[2]))

    return tuple(
        StoredOutcome(
            outcome_id=cast("str", row[0]),
            origin=cast("str", row[1]),
            outcome_class=cast("str", row[2]),
            reason_code=cast("str", row[3]),
            explanation=cast("str", row[4]),
            delivery_id=cast(DeliveryId | None, row[5]),
            created_at=parse_utc(cast("str", row[6])),
            observation_ids=tuple(obs_by_outcome.get(cast("str", row[0]), ())),
            transaction_ids=tuple(txn_by_outcome.get(cast("str", row[0]), ())),
            role=role_by_outcome.get(cast("str", row[0])),
        )
        for row in outcome_rows
    )


def read_outcomes(
    database: Database,
    *,
    origin: str | None = None,
) -> tuple[StoredOutcome, ...]:
    """Read stored outcomes (optionally filtered by ``origin``) deterministically."""
    _validate_outcome_origin(origin)
    with database.connection() as connection:
        return read_outcomes_from_connection(connection, origin=origin)


__all__ = [
    "MAX_FILENAME_LENGTH",
    "Database",
    "DeliveryAttempt",
    "DeliveryDisposition",
    "DeliveryResult",
    "IngestionCode",
    "IngestionException",
    "ReconciliationOutcomeWrite",
    "StatementImport",
    "StatementImportResult",
    "StatementRecord",
    "StorageError",
    "StoredOutcome",
    "WebhookStats",
    "read_observations",
    "read_observations_from_connection",
    "read_outcomes",
    "read_outcomes_from_connection",
    "read_scoped_transactions",
    "read_scoped_transactions_from_connection",
    "read_statements",
    "read_transactions",
    "read_transactions_from_connection",
    "read_webhook_stats",
    "read_webhook_stats_from_connection",
    "record_delivery",
    "record_statement",
    "replace_reconciliation_outcomes",
    "replace_reconciliation_outcomes_in_connection",
]
