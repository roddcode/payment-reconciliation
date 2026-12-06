"""SQLite storage: the locked schema, atomic writes, and idempotent identities.

One database file holds the delivered evidence, the statement rows, and the
singleton webhook counters. The schema ships as package source
(``SCHEMA_SQL``), every connection applies the locked pragmas, and each write
path takes ``BEGIN IMMEDIATE`` once so a concurrent duplicate serializes instead
of racing.

Public names for later slices:

- ``Database`` — open, initialize, and transact over one SQLite file.
- ``record_delivery`` / ``record_statement`` — the two atomic write paths.
- ``read_observations`` / ``read_transactions`` / ``read_statements`` /
  ``read_webhook_stats`` — deterministic reads for reconciliation, the CLI, and
  the dashboard.
"""

from __future__ import annotations

from .database import (
    MAX_FILENAME_LENGTH,
    Database,
    DeliveryAttempt,
    DeliveryDisposition,
    DeliveryResult,
    IngestionCode,
    IngestionException,
    ReconciliationOutcomeWrite,
    StatementImport,
    StatementImportResult,
    StatementRecord,
    StorageError,
    StoredOutcome,
    WebhookStats,
    read_observations,
    read_observations_from_connection,
    read_outcomes,
    read_scoped_transactions,
    read_scoped_transactions_from_connection,
    read_statements,
    read_transactions,
    read_webhook_stats,
    record_delivery,
    record_statement,
    replace_reconciliation_outcomes,
    replace_reconciliation_outcomes_in_connection,
)
from .schema import SCHEMA_SQL

__all__ = [
    "MAX_FILENAME_LENGTH",
    "SCHEMA_SQL",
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
    "read_scoped_transactions",
    "read_scoped_transactions_from_connection",
    "read_statements",
    "read_transactions",
    "read_webhook_stats",
    "record_delivery",
    "record_statement",
    "replace_reconciliation_outcomes",
    "replace_reconciliation_outcomes_in_connection",
]
