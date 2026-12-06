"""The locked SQLite schema, shipped as package source.

This is the single DDL block published in ``docs/SPEC.md`` section 7, stored as a
constant so the installed package never reads repository documentation at
runtime. ``tests/test_storage.py`` proves byte parity with the published block
and applies it to a real database, so the two definitions cannot drift.
"""

from __future__ import annotations

from typing import Final

SCHEMA_SQL: Final = """CREATE TABLE deliveries (
    delivery_id      TEXT PRIMARY KEY,
    transport_scope  TEXT NOT NULL,
    source_event_id  TEXT NOT NULL,
    payload_sha256   TEXT NOT NULL CHECK (
                         length(payload_sha256) = 64
                         AND payload_sha256 NOT GLOB '*[^0-9a-f]*'
                         AND instr(payload_sha256, char(0)) = 0),
    received_at      TEXT NOT NULL,
    UNIQUE (transport_scope, source_event_id)
);

CREATE TABLE observations (
    observation_id   TEXT PRIMARY KEY,
    delivery_id      TEXT NOT NULL UNIQUE REFERENCES deliveries (delivery_id) ON DELETE CASCADE,
    provider         TEXT NOT NULL CHECK (provider IN ('yape', 'plin')),
    parser_version   TEXT NOT NULL,
    amount_minor     INTEGER NOT NULL CHECK (
                         typeof(amount_minor) = 'integer' AND amount_minor > 0),
    currency         TEXT NOT NULL CHECK (length(currency) = 3 AND currency = upper(currency)),
    reference_sha256 TEXT CHECK (
                         reference_sha256 IS NULL OR (
                             length(reference_sha256) = 64
                             AND reference_sha256 NOT GLOB '*[^0-9a-f]*'
                             AND instr(reference_sha256, char(0)) = 0)),
    source_timestamp TEXT,
    observed_on      TEXT NOT NULL CHECK (length(observed_on) = 10),
    observed_at      TEXT NOT NULL,
    received_at      TEXT NOT NULL
);

CREATE INDEX idx_observations_cohort ON observations (observed_on, currency);

CREATE TABLE statements (
    statement_id   TEXT PRIMARY KEY,
    content_sha256 TEXT NOT NULL UNIQUE CHECK (
                       length(content_sha256) = 64
                       AND content_sha256 NOT GLOB '*[^0-9a-f]*'
                       AND instr(content_sha256, char(0)) = 0),
    filename       TEXT NOT NULL,
    provider       TEXT CHECK (provider IS NULL OR provider IN ('yape', 'plin')),
    row_count      INTEGER NOT NULL CHECK (row_count >= 0),
    imported_at    TEXT NOT NULL
);

CREATE TABLE transactions (
    transaction_id   TEXT PRIMARY KEY,
    statement_id     TEXT NOT NULL REFERENCES statements (statement_id) ON DELETE CASCADE,
    row_number       INTEGER NOT NULL CHECK (row_number >= 1),
    amount_minor     INTEGER NOT NULL CHECK (
                         typeof(amount_minor) = 'integer' AND amount_minor > 0),
    currency         TEXT NOT NULL CHECK (length(currency) = 3 AND currency = upper(currency)),
    booked_on        TEXT NOT NULL CHECK (length(booked_on) = 10),
    reference_sha256 TEXT CHECK (
                         reference_sha256 IS NULL OR (
                             length(reference_sha256) = 64
                             AND reference_sha256 NOT GLOB '*[^0-9a-f]*'
                             AND instr(reference_sha256, char(0)) = 0)),
    source_timestamp TEXT,
    UNIQUE (statement_id, row_number)
);

CREATE INDEX idx_transactions_cohort ON transactions (booked_on, currency);

CREATE TABLE obligations (
    obligation_id    TEXT PRIMARY KEY,
    amount_minor     INTEGER NOT NULL CHECK (
                         typeof(amount_minor) = 'integer' AND amount_minor > 0),
    currency         TEXT NOT NULL CHECK (length(currency) = 3 AND currency = upper(currency)),
    reference_sha256 TEXT CHECK (
                         reference_sha256 IS NULL OR (
                             length(reference_sha256) = 64
                             AND reference_sha256 NOT GLOB '*[^0-9a-f]*'
                             AND instr(reference_sha256, char(0)) = 0)),
    due_on           TEXT CHECK (due_on IS NULL OR length(due_on) = 10),
    created_at       TEXT NOT NULL
);

CREATE TABLE outcomes (
    outcome_id    TEXT PRIMARY KEY,
    origin        TEXT NOT NULL CHECK (origin IN ('ingestion', 'reconciliation')),
    outcome_class TEXT NOT NULL CHECK (outcome_class IN (
                      'UNAMBIGUOUS_MATCH', 'AGGREGATE_AMBIGUOUS',
                      'UNMATCHED', 'CONTRADICTORY')),
    reason_code   TEXT NOT NULL,
    explanation   TEXT NOT NULL,
    delivery_id   TEXT REFERENCES deliveries (delivery_id) ON DELETE CASCADE,
    created_at    TEXT NOT NULL,
    UNIQUE (outcome_id, outcome_class),
    CHECK (
        (reason_code = 'MATCHED_REFERENCE'
            AND outcome_class = 'UNAMBIGUOUS_MATCH' AND origin = 'reconciliation')
        OR (reason_code = 'AGGREGATE_TOTALS_MATCH'
            AND outcome_class = 'AGGREGATE_AMBIGUOUS' AND origin = 'reconciliation')
        OR (reason_code IN ('NO_FINANCIAL_BACKING', 'NO_NOTIFICATION',
                            'NO_CANDIDATE_IN_WINDOW', 'SCOPE_UNKNOWN', 'SUBSET_EXHAUSTED')
            AND outcome_class = 'UNMATCHED' AND origin = 'reconciliation')
        OR (reason_code = 'CONFLICTING_REFERENCE'
            AND outcome_class = 'CONTRADICTORY' AND origin = 'reconciliation')
        OR (reason_code IN ('UNKNOWN_PROVIDER_FORMAT', 'MALFORMED_PAYLOAD', 'EVENT_ID_CONFLICT')
            AND outcome_class = 'CONTRADICTORY' AND origin = 'ingestion')
    )
);

CREATE INDEX idx_outcomes_delivery ON outcomes (delivery_id);

-- The composite foreign key plus the role check make a MATCHED member
-- impossible under any class other than UNAMBIGUOUS_MATCH, in either table.
CREATE TABLE outcome_observations (
    outcome_id     TEXT NOT NULL,
    observation_id TEXT NOT NULL REFERENCES observations (observation_id) ON DELETE CASCADE,
    outcome_class  TEXT NOT NULL,
    role           TEXT NOT NULL CHECK (role IN ('MATCHED', 'MEMBER')),
    PRIMARY KEY (outcome_id, observation_id),
    FOREIGN KEY (outcome_id, outcome_class)
        REFERENCES outcomes (outcome_id, outcome_class) ON DELETE CASCADE,
    CHECK (role <> 'MATCHED' OR outcome_class = 'UNAMBIGUOUS_MATCH')
);

CREATE TABLE outcome_transactions (
    outcome_id     TEXT NOT NULL,
    transaction_id TEXT NOT NULL REFERENCES transactions (transaction_id) ON DELETE CASCADE,
    outcome_class  TEXT NOT NULL,
    role           TEXT NOT NULL CHECK (role IN ('MATCHED', 'MEMBER')),
    PRIMARY KEY (outcome_id, transaction_id),
    FOREIGN KEY (outcome_id, outcome_class)
        REFERENCES outcomes (outcome_id, outcome_class) ON DELETE CASCADE,
    CHECK (role <> 'MATCHED' OR outcome_class = 'UNAMBIGUOUS_MATCH')
);

-- A member settles at most one outcome.
CREATE UNIQUE INDEX ux_outcome_observations_matched
    ON outcome_observations (observation_id) WHERE role = 'MATCHED';

CREATE UNIQUE INDEX ux_outcome_transactions_matched
    ON outcome_transactions (transaction_id) WHERE role = 'MATCHED';

-- UNAMBIGUOUS_MATCH is strictly one observation to one transaction, so an
-- outcome may carry at most one MATCHED member of each kind.
CREATE UNIQUE INDEX ux_outcome_single_matched_observation
    ON outcome_observations (outcome_id) WHERE role = 'MATCHED';

CREATE UNIQUE INDEX ux_outcome_single_matched_transaction
    ON outcome_transactions (outcome_id) WHERE role = 'MATCHED';

CREATE TABLE webhook_stats (
    singleton      INTEGER PRIMARY KEY CHECK (singleton = 1),
    accepted_count INTEGER NOT NULL DEFAULT 0 CHECK (accepted_count >= 0),
    replay_count   INTEGER NOT NULL DEFAULT 0 CHECK (replay_count >= 0),
    conflict_count INTEGER NOT NULL DEFAULT 0 CHECK (conflict_count >= 0)
);

INSERT INTO webhook_stats (singleton) VALUES (1);"""


def schema_statements() -> tuple[str, ...]:
    """Split the locked DDL into the statements the database applies in order.

    Every statement in the published block ends on its own line with ``;`` and no
    statement contains a line that ends that way internally, so this is an exact
    split rather than a heuristic SQL tokenizer.
    """
    statements: list[str] = []
    current: list[str] = []
    for line in SCHEMA_SQL.splitlines():
        current.append(line)
        if line.rstrip().endswith(";"):
            statements.append("\n".join(current).strip())
            current = []
    if any(line.strip() for line in current):
        raise RuntimeError("schema_unterminated")
    return tuple(statements)
