"""Packaging and public-specification checks for the scaffold slice.

They pin what the scaffold promises: the distribution imports and reports its
version, no console script points at a CLI module that does not exist yet, and
the attribution files are present with the provenance of the vendored matching
engine. The engine itself is private source under
``payment_reconciliation/_tieout``; no external ``tieout`` distribution is
installed or declared, and that boundary is proved in ``test_vendored_tieout``.

They also execute ``docs/SPEC.md`` where a structural proof is possible: the
collector wire example is parsed as JSON (strict integer ``schema_version``,
exact field set, UTC instant), the normative cohorts are parsed from their
table, and the locked schema is applied to a throwaway SQLite database, so its
identity, money, digest, counter, class, and single-match constraints are
enforced rather than merely described.
"""

from __future__ import annotations

import importlib
import importlib.metadata
import json
import re
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Final, cast

import pytest

PACKAGE: Final = "payment_reconciliation"
DISTRIBUTION: Final = "payment-reconciliation"
VENDORED_ENGINE: Final = "payment_reconciliation._tieout"
VENDORED_VERSION: Final = "0.1.0"
REPO_ROOT: Final = Path(__file__).resolve().parent.parent
SPEC_PATH: Final = REPO_ROOT / "docs" / "SPEC.md"


def test_package_imports_and_reports_installed_version() -> None:
    module = importlib.import_module(PACKAGE)
    assert getattr(module, "__version__", None) == importlib.metadata.version(DISTRIBUTION)


def test_vendored_engine_imports_without_a_console_script() -> None:
    engine = importlib.import_module(VENDORED_ENGINE)
    assert getattr(engine, "__version__", None) == VENDORED_VERSION
    assert callable(engine.reconcile)


def test_console_script_is_declared_and_resolves() -> None:
    entries = {
        entry.name: entry
        for entry in importlib.metadata.entry_points(group="console_scripts")
    }
    assert DISTRIBUTION in entries
    assert entries[DISTRIBUTION].value == "payment_reconciliation.cli:main"
    assert callable(entries[DISTRIBUTION].load())


def test_license_and_third_party_notices_are_present() -> None:
    license_text = (REPO_ROOT / "LICENSE").read_text(encoding="utf-8")
    assert "Apache License" in license_text
    assert "Version 2.0" in license_text

    vendored = importlib.import_module(VENDORED_ENGINE)
    assert vendored.__file__ is not None
    vendored_license = (Path(vendored.__file__).parent / "LICENSE").read_text(encoding="utf-8")
    assert vendored_license == license_text, "the vendored copy must ship the Apache-2.0 text"

    notices = (REPO_ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    assert "tieout" in notices
    assert VENDORED_VERSION in notices
    assert "Apache-2.0" in notices
    assert "d0d9d9b2d3eeea2469f3db427fb41b38ea6a4067" in notices


# --- public specification checks -------------------------------------------------
#
# The specification is executable where a structural proof is possible: the wire
# example is parsed as JSON, the normative cohorts are parsed from their table,
# and the locked schema is applied to a throwaway SQLite database so its
# constraints are enforced rather than described.

_FENCE: Final = re.compile(r"^```(?P<lang>[a-z]*)\n(?P<body>.*?)\n```$", re.DOTALL | re.MULTILINE)
_RECEIVED_AT: Final = "2026-05-01T12:00:00Z"
_BOOKED_ON: Final = "2026-05-01"
_HEX_64: Final = "c" * 64
_WEBHOOK_FIELDS: Final = frozenset(
    {
        "schema_version",
        "event_id",
        "device_id",
        "device_code",
        "message_type",
        "occurred_at",
        "source",
        "source_name",
        "text",
        "title",
        "sender",
        "channel_id",
    }
)
_OUTCOME_CLASSES: Final = frozenset(
    {"UNAMBIGUOUS_MATCH", "AGGREGATE_AMBIGUOUS", "UNMATCHED", "CONTRADICTORY"}
)
_REASON_CODES: Final = frozenset(
    {
        "MATCHED_REFERENCE",
        "AGGREGATE_TOTALS_MATCH",
        "NO_FINANCIAL_BACKING",
        "NO_NOTIFICATION",
        "NO_CANDIDATE_IN_WINDOW",
        "SCOPE_UNKNOWN",
        "SUBSET_EXHAUSTED",
        "CONFLICTING_REFERENCE",
        "UNKNOWN_PROVIDER_FORMAT",
        "MALFORMED_PAYLOAD",
        "EVENT_ID_CONFLICT",
    }
)
# Cohort -> (outcome class, reason code). The table itself carries the amounts.
_NORMATIVE_COHORTS: Final = {
    "S1": ("AGGREGATE_AMBIGUOUS", "AGGREGATE_TOTALS_MATCH"),
    "S2": ("AGGREGATE_AMBIGUOUS", "AGGREGATE_TOTALS_MATCH"),
    "S3": ("AGGREGATE_AMBIGUOUS", "AGGREGATE_TOTALS_MATCH"),
    "S4": ("UNAMBIGUOUS_MATCH", "MATCHED_REFERENCE"),
    "S5": ("CONTRADICTORY", "CONFLICTING_REFERENCE"),
    "S6": ("AGGREGATE_AMBIGUOUS", "AGGREGATE_TOTALS_MATCH"),
    "S7": ("UNMATCHED", "NO_CANDIDATE_IN_WINDOW"),
    "S8": ("UNMATCHED", "SUBSET_EXHAUSTED"),
}
_REASON_ROW: Final = re.compile(
    r"^\|\s*`(?P<code>[A-Z_]+)`\s*\|\s*`(?P<outcome_class>[A-Z_]+)`\s*\|\s*`(?P<origin>[a-z]+)`\s*\|",
    re.MULTILINE,
)
_COHORT_ROW: Final = re.compile(
    r"^\|\s*(?P<cohort>S[0-9]+)\s*\|(?P<observations>[^|]*)\|(?P<rows>[^|]*)\|"
    r"\s*`(?P<outcome_class>[A-Z_]+)`\s*\|\s*`(?P<reason_code>[A-Z_]+)`\s*\|$",
    re.MULTILINE,
)


def _fenced(language: str) -> list[str]:
    text = SPEC_PATH.read_text(encoding="utf-8")
    return [
        match.group("body") for match in _FENCE.finditer(text) if match.group("lang") == language
    ]


def _json_examples() -> list[dict[str, object]]:
    examples: list[dict[str, object]] = []
    for body in _fenced("json"):
        parsed = json.loads(body)
        if not isinstance(parsed, dict):
            message = "SPEC JSON examples must be objects"
            raise AssertionError(message)
        examples.append(cast("dict[str, object]", parsed))
    return examples


def _ddl_block() -> str:
    blocks = [body for body in _fenced("sql") if "CREATE TABLE" in body]
    if len(blocks) != 1:
        message = f"SPEC must contain exactly one SQL DDL block, found {len(blocks)}"
        raise AssertionError(message)
    return blocks[0]


def test_spec_webhook_example_uses_the_collector_wire_types() -> None:
    payloads = [example for example in _json_examples() if "schema_version" in example]
    if len(payloads) != 1:
        message = f"SPEC must show exactly one payload example, found {len(payloads)}"
        raise AssertionError(message)
    payload = payloads[0]

    schema_version = payload["schema_version"]
    assert type(schema_version) is int, "AndroidMessage487 sends schema_version as a JSON integer"
    assert schema_version == 1
    assert set(payload) == _WEBHOOK_FIELDS

    occurred_at = payload["occurred_at"]
    assert isinstance(occurred_at, str)
    parsed_occurred_at = datetime.fromisoformat(occurred_at)
    assert parsed_occurred_at.utcoffset() == timedelta(0)


def test_spec_ack_example_confirms_the_same_event() -> None:
    examples = _json_examples()
    payloads = [example for example in examples if "schema_version" in example]
    acks = [example for example in examples if example.get("status") == "accepted"]
    if len(payloads) != 1 or len(acks) != 1:
        message = f"SPEC must show one payload ({len(payloads)}) and one ack ({len(acks)})"
        raise AssertionError(message)
    assert acks[0] == {"status": "accepted", "event_id": payloads[0]["event_id"]}


def test_spec_reason_codes_match_the_locked_vocabulary() -> None:
    ddl = _ddl_block()
    ddl_classes = re.search(r"outcome_class IN \((?P<body>.*?)\)", ddl, re.DOTALL)
    assert ddl_classes is not None, "SPEC DDL must constrain outcome_class"
    declared_classes = set(re.findall(r"'([A-Z_]+)'", ddl_classes.group("body")))
    assert declared_classes == set(_OUTCOME_CLASSES)

    text = SPEC_PATH.read_text(encoding="utf-8")
    rows = {
        match.group("code"): (match.group("outcome_class"), match.group("origin"))
        for match in _REASON_ROW.finditer(text)
    }
    assert set(rows) == set(_REASON_CODES)
    assert {outcome_class for outcome_class, _ in rows.values()} == set(_OUTCOME_CLASSES)
    assert {origin for _, origin in rows.values()} == {"ingestion", "reconciliation"}


def test_spec_normative_cohorts_cover_the_ambiguous_groups() -> None:
    text = SPEC_PATH.read_text(encoding="utf-8")
    rows = {
        match.group("cohort"): (
            match.group("outcome_class"),
            match.group("reason_code"),
            match.group("observations"),
            match.group("rows"),
        )
        for match in _COHORT_ROW.finditer(text)
    }
    assert set(rows) == set(_NORMATIVE_COHORTS)
    for cohort, expected in _NORMATIVE_COHORTS.items():
        assert rows[cohort][:2] == expected, f"cohort {cohort} must be {expected}"

    settling = [cohort for cohort, values in rows.items() if values[0] == "UNAMBIGUOUS_MATCH"]
    assert settling == ["S4"], "only a unique shared reference may settle a cohort"

    duplicate_tens = rows["S3"]
    assert duplicate_tens[2].count("10.00") == 2, "S3 must be the duplicate-10.00 2x2"
    assert duplicate_tens[3].count("10.00") == 2, "S3 must be the duplicate-10.00 2x2"

    one_to_many, many_to_one = rows["S1"], rows["S2"]
    assert "25.00" in one_to_many[2]
    assert "10.00" in one_to_many[3] and "15.00" in one_to_many[3]
    assert "25.00" in many_to_one[3]
    assert "10.00" in many_to_one[2] and "15.00" in many_to_one[2]

    competing = rows["S8"]
    assert competing[2].count("S/") == 4, "S8 must carry four competing observations"
    assert competing[3].count("S/") == 2, "S8 must carry two competing statement rows"


# The connection lives in a temporary directory that pytest removes afterwards.
@pytest.fixture()
def spec_database() -> Iterator[sqlite3.Connection]:
    ddl = _ddl_block()
    with tempfile.TemporaryDirectory(prefix="payrecon-spec-") as directory:
        connection = sqlite3.connect(Path(directory) / "spec.sqlite")
        connection.execute("PRAGMA foreign_keys = ON")
        connection.executescript(ddl)
        try:
            yield connection
        finally:
            connection.close()


def _count(db: sqlite3.Connection, table: str) -> int:
    row = db.execute(f"SELECT count(*) FROM {table}").fetchone()
    assert row is not None
    return cast("int", row[0])


def _insert_delivery(
    db: sqlite3.Connection,
    delivery_id: str = "dlv_1",
    transport_scope: str = "am487/dev_1",
    source_event_id: str = "evt_1",
    payload_sha256: str = "a" * 64,
) -> None:
    db.execute(
        "INSERT INTO deliveries (delivery_id, transport_scope, source_event_id,"
        " payload_sha256, received_at) VALUES (?, ?, ?, ?, ?)",
        (delivery_id, transport_scope, source_event_id, payload_sha256, _RECEIVED_AT),
    )


def _insert_observation(
    db: sqlite3.Connection,
    observation_id: str = "obs_1",
    reference_sha256: str | None = None,
    delivery_id: str = "dlv_obs_1",
    amount_minor: int = 2500,
) -> None:
    _insert_delivery(
        db,
        delivery_id=delivery_id,
        transport_scope="am487/dev_1",
        source_event_id=f"evt_{delivery_id}",
    )
    db.execute(
        "INSERT INTO observations (observation_id, delivery_id, provider, parser_version,"
        " amount_minor, currency, reference_sha256, observed_on, observed_at, received_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            observation_id,
            delivery_id,
            "yape",
            "1",
            amount_minor,
            "PEN",
            reference_sha256,
            _BOOKED_ON,
            _RECEIVED_AT,
            _RECEIVED_AT,
        ),
    )


def _insert_statement(
    db: sqlite3.Connection,
    statement_id: str = "stmt_1",
    provider: str | None = "yape",
    content_sha256: str = _HEX_64,
) -> None:
    db.execute(
        "INSERT INTO statements (statement_id, content_sha256, filename, provider,"
        " row_count, imported_at) VALUES (?, ?, ?, ?, ?, ?)",
        (statement_id, content_sha256, "may.csv", provider, 1, _RECEIVED_AT),
    )


def _insert_transaction(
    db: sqlite3.Connection,
    transaction_id: str = "txn_1",
    reference_sha256: str | None = None,
    statement_id: str = "stmt_1",
    row_number: int = 1,
    amount_minor: int = 2500,
) -> None:
    db.execute(
        "INSERT INTO transactions (transaction_id, statement_id, row_number, amount_minor,"
        " currency, booked_on, reference_sha256, source_timestamp)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            transaction_id,
            statement_id,
            row_number,
            amount_minor,
            "PEN",
            _BOOKED_ON,
            reference_sha256,
            None,
        ),
    )


def _insert_obligation(
    db: sqlite3.Connection,
    obligation_id: str = "obl_1",
    amount_minor: int = 2500,
    reference_sha256: str | None = None,
) -> None:
    db.execute(
        "INSERT INTO obligations (obligation_id, amount_minor, currency, reference_sha256,"
        " due_on, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (obligation_id, amount_minor, "PEN", reference_sha256, None, _RECEIVED_AT),
    )


def _insert_outcome(
    db: sqlite3.Connection,
    outcome_id: str = "out_1",
    origin: str = "reconciliation",
    outcome_class: str = "UNAMBIGUOUS_MATCH",
    reason_code: str = "MATCHED_REFERENCE",
    delivery_id: str | None = None,
) -> None:
    db.execute(
        "INSERT INTO outcomes (outcome_id, origin, outcome_class, reason_code,"
        " explanation, delivery_id, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (outcome_id, origin, outcome_class, reason_code, "locked", delivery_id, _RECEIVED_AT),
    )


def _link(
    db: sqlite3.Connection,
    outcome_id: str,
    outcome_class: str,
    role: str,
    *,
    observation_id: str | None = None,
    transaction_id: str | None = None,
) -> None:
    if observation_id is not None:
        db.execute(
            "INSERT INTO outcome_observations (outcome_id, observation_id, outcome_class, role)"
            " VALUES (?, ?, ?, ?)",
            (outcome_id, observation_id, outcome_class, role),
        )
        return
    assert transaction_id is not None
    db.execute(
        "INSERT INTO outcome_transactions (outcome_id, transaction_id, outcome_class, role)"
        " VALUES (?, ?, ?, ?)",
        (outcome_id, transaction_id, outcome_class, role),
    )


def test_spec_ddl_applies_and_seeds_one_webhook_stats_row(
    spec_database: sqlite3.Connection,
) -> None:
    stats = spec_database.execute(
        "SELECT accepted_count, replay_count, conflict_count FROM webhook_stats"
    ).fetchall()
    assert stats == [(0, 0, 0)]

    with pytest.raises(sqlite3.IntegrityError):
        spec_database.execute("INSERT INTO webhook_stats (singleton) VALUES (1)")
    with pytest.raises(sqlite3.IntegrityError):
        spec_database.execute("INSERT INTO webhook_stats (singleton) VALUES (2)")


def test_spec_ddl_keeps_identity_in_one_place(spec_database: sqlite3.Connection) -> None:
    columns = {
        cast("str", row[1])
        for row in spec_database.execute("PRAGMA table_info(observations)").fetchall()
    }
    assert columns == {
        "observation_id",
        "delivery_id",
        "provider",
        "parser_version",
        "amount_minor",
        "currency",
        "reference_sha256",
        "source_timestamp",
        "observed_on",
        "observed_at",
        "received_at",
    }, "observations must not duplicate the delivery identity columns"


def test_spec_ddl_rejects_duplicate_identity_and_invalid_money(
    spec_database: sqlite3.Connection,
) -> None:
    db = spec_database
    _insert_delivery(db)
    with pytest.raises(sqlite3.IntegrityError):
        _insert_delivery(db, delivery_id="dlv_2")

    _insert_observation(db)
    for broken in (0, -1):
        before = _count(db, "observations")
        with pytest.raises(sqlite3.IntegrityError):
            _insert_observation(
                db,
                observation_id=f"obs_bad_{broken}",
                delivery_id=f"dlv_bad_{broken}",
                amount_minor=broken,
            )
        assert _count(db, "observations") == before

    with pytest.raises(sqlite3.IntegrityError):
        _insert_statement(db, provider="otro")

    _insert_statement(db)
    with pytest.raises(sqlite3.IntegrityError):
        _insert_statement(db, statement_id="stmt_2", content_sha256=_HEX_64)

    before = _count(db, "outcomes")
    with pytest.raises(sqlite3.IntegrityError):
        _insert_outcome(
            db,
            outcome_id="out_bad",
            origin="ingestion",
            outcome_class="UNMATCHED",
            reason_code="NO_NOTIFICATION",
        )
    assert _count(db, "outcomes") == before


def test_spec_ddl_rejects_fractional_amounts(spec_database: sqlite3.Connection) -> None:
    db = spec_database
    _insert_observation(db)
    _insert_statement(db)
    _insert_transaction(db)
    _insert_obligation(db)
    # The delivery exists, so a rejected observation is rejected for its amount.
    _insert_delivery(
        db,
        delivery_id="dlv_frac",
        transport_scope="am487/dev_frac",
        source_event_id="evt_frac",
    )

    before = {table: _count(db, table) for table in ("observations", "transactions", "obligations")}

    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            "INSERT INTO obligations (obligation_id, amount_minor, currency, created_at)"
            " VALUES (?, ?, ?, ?)",
            ("obl_frac", 12.5, "PEN", _RECEIVED_AT),
        )
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            "INSERT INTO transactions (transaction_id, statement_id, row_number, amount_minor,"
            " currency, booked_on) VALUES (?, ?, ?, ?, ?, ?)",
            ("txn_frac", "stmt_1", 2, 12.5, "PEN", _BOOKED_ON),
        )
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            "INSERT INTO observations (observation_id, delivery_id, provider, parser_version,"
            " amount_minor, currency, observed_on, observed_at, received_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("obs_frac", "dlv_frac", "yape", "1", 12.5, "PEN", _BOOKED_ON, _RECEIVED_AT,
             _RECEIVED_AT),
        )

    assert {table: _count(db, table) for table in before} == before

    _insert_obligation(db, obligation_id="obl_ok")
    assert _count(db, "obligations") == 2


def test_spec_ddl_requires_lowercase_hex_digests(spec_database: sqlite3.Connection) -> None:
    db = spec_database
    for index, broken in enumerate(("A" * 64, "z" * 64, "abc", "a" * 63)):
        before = _count(db, "deliveries")
        with pytest.raises(sqlite3.IntegrityError):
            _insert_delivery(
                db,
                delivery_id=f"dlv_digest_{index}",
                transport_scope=f"am487/dev_{index}",
                source_event_id=f"evt_digest_{index}",
                payload_sha256=broken,
            )
        assert _count(db, "deliveries") == before

    _insert_observation(db)
    for index, broken in enumerate(("REF-1", "A" * 64, "a" * 63)):
        before = _count(db, "observations")
        with pytest.raises(sqlite3.IntegrityError):
            _insert_observation(
                db,
                observation_id=f"obs_ref_{index}",
                delivery_id=f"dlv_ref_{index}",
                reference_sha256=broken,
            )
        assert _count(db, "observations") == before

    observations_before = _count(db, "observations")
    _insert_observation(
        db,
        observation_id="obs_ref_ok",
        delivery_id="dlv_ref_ok",
        reference_sha256="b" * 64,
    )
    assert _count(db, "observations") == observations_before + 1

    with pytest.raises(sqlite3.IntegrityError):
        _insert_statement(db, content_sha256="C" * 64)

    _insert_statement(db)
    before = _count(db, "transactions")
    with pytest.raises(sqlite3.IntegrityError):
        _insert_transaction(db, reference_sha256="ref-1")
    assert _count(db, "transactions") == before
    _insert_transaction(db, reference_sha256="d" * 64)

    before = _count(db, "obligations")
    with pytest.raises(sqlite3.IntegrityError):
        _insert_obligation(db, reference_sha256="ref-1")
    assert _count(db, "obligations") == before
    _insert_obligation(db, reference_sha256="e" * 64)


def test_spec_ddl_rejects_nul_padded_digests(spec_database: sqlite3.Connection) -> None:
    """SQLite length() and GLOB stop at an embedded NUL, so a padded digest must be
    rejected explicitly in every digest column."""
    db = spec_database
    nul_padded = "a" * 64 + "\x00" + "zz"

    before = _count(db, "deliveries")
    with pytest.raises(sqlite3.IntegrityError):
        _insert_delivery(
            db,
            delivery_id="dlv_nul",
            transport_scope="am487/dev_nul",
            source_event_id="evt_nul",
            payload_sha256=nul_padded,
        )
    assert _count(db, "deliveries") == before

    with pytest.raises(sqlite3.IntegrityError):
        _insert_statement(db, content_sha256=nul_padded)
    assert _count(db, "statements") == 0

    _insert_statement(db, content_sha256="c" * 64)
    before = _count(db, "transactions")
    with pytest.raises(sqlite3.IntegrityError):
        _insert_transaction(db, reference_sha256=nul_padded)
    assert _count(db, "transactions") == before

    before = _count(db, "obligations")
    with pytest.raises(sqlite3.IntegrityError):
        _insert_obligation(db, reference_sha256=nul_padded)
    assert _count(db, "obligations") == before

    before = _count(db, "observations")
    with pytest.raises(sqlite3.IntegrityError):
        _insert_observation(
            db,
            observation_id="obs_nul",
            delivery_id="dlv_obs_nul",
            reference_sha256=nul_padded,
        )
    assert _count(db, "observations") == before

    # Plain lowercase hex and nullable references still work.
    _insert_observation(db)
    _insert_observation(
        db, observation_id="obs_hex", delivery_id="dlv_obs_hex", reference_sha256="d" * 64
    )
    _insert_transaction(db, transaction_id="txn_hex", reference_sha256="e" * 64)
    _insert_obligation(db, reference_sha256=None)
    assert _count(db, "observations") == 2
    assert _count(db, "transactions") == 1
    assert _count(db, "obligations") == 1


def test_spec_ddl_limits_matched_roles_to_one_pair(
    spec_database: sqlite3.Connection,
) -> None:
    db = spec_database
    _insert_statement(db)
    for index in (1, 2):
        _insert_observation(db, observation_id=f"obs_{index}", delivery_id=f"dlv_obs_{index}")
        _insert_outcome(db, outcome_id=f"out_{index}")
        _insert_transaction(db, transaction_id=f"txn_{index}", row_number=index)
        _link(db, f"out_{index}", "UNAMBIGUOUS_MATCH", "MATCHED", transaction_id=f"txn_{index}")

    _link(db, "out_1", "UNAMBIGUOUS_MATCH", "MATCHED", observation_id="obs_1")
    with pytest.raises(sqlite3.IntegrityError):
        _link(db, "out_2", "UNAMBIGUOUS_MATCH", "MATCHED", observation_id="obs_1")
    with pytest.raises(sqlite3.IntegrityError):
        _link(db, "out_1", "UNAMBIGUOUS_MATCH", "MATCHED", observation_id="obs_2")


def test_spec_ddl_forbids_matched_roles_outside_unambiguous_outcomes(
    spec_database: sqlite3.Connection,
) -> None:
    db = spec_database
    _insert_statement(db)
    _insert_observation(db, observation_id="obs_1", delivery_id="dlv_obs_1")
    _insert_transaction(db, transaction_id="txn_1")
    _insert_observation(db, observation_id="obs_2", delivery_id="dlv_obs_2")
    _insert_transaction(db, transaction_id="txn_2", row_number=2)

    _insert_outcome(
        db,
        outcome_id="out_group",
        outcome_class="AGGREGATE_AMBIGUOUS",
        reason_code="AGGREGATE_TOTALS_MATCH",
    )
    with pytest.raises(sqlite3.IntegrityError):
        _link(db, "out_group", "AGGREGATE_AMBIGUOUS", "MATCHED", observation_id="obs_1")
    with pytest.raises(sqlite3.IntegrityError):
        _link(db, "out_group", "AGGREGATE_AMBIGUOUS", "MATCHED", transaction_id="txn_1")

    _link(db, "out_group", "AGGREGATE_AMBIGUOUS", "MEMBER", observation_id="obs_1")
    _link(db, "out_group", "AGGREGATE_AMBIGUOUS", "MEMBER", transaction_id="txn_1")
    assert _count(db, "outcome_observations") == 1
    assert _count(db, "outcome_transactions") == 1

    _insert_outcome(
        db,
        outcome_id="out_unmatched",
        outcome_class="UNMATCHED",
        reason_code="NO_FINANCIAL_BACKING",
    )
    with pytest.raises(sqlite3.IntegrityError):
        _link(db, "out_unmatched", "UNMATCHED", "MATCHED", observation_id="obs_2")

    _insert_outcome(db, outcome_id="out_match")
    _link(db, "out_match", "UNAMBIGUOUS_MATCH", "MATCHED", observation_id="obs_2")
    _link(db, "out_match", "UNAMBIGUOUS_MATCH", "MATCHED", transaction_id="txn_2")

    # The class copy is immutable in practice: a reason code fixes its class, and
    # the composite key blocks a parent rename under existing members.
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("UPDATE outcomes SET outcome_class = 'UNMATCHED' WHERE outcome_id = 'out_group'")
    parent = db.execute(
        "SELECT outcome_class FROM outcomes WHERE outcome_id = 'out_group'"
    ).fetchone()
    assert parent == ("AGGREGATE_AMBIGUOUS",)


def test_spec_ddl_requires_reason_codes_to_agree_with_class_and_origin(
    spec_database: sqlite3.Connection,
) -> None:
    db = spec_database
    invalid = (
        ("reconciliation", "UNMATCHED", "MATCHED_REFERENCE"),
        ("ingestion", "CONTRADICTORY", "NO_NOTIFICATION"),
        ("ingestion", "CONTRADICTORY", "MADE_UP_CODE"),
        ("reconciliation", "UNAMBIGUOUS_MATCH", "AGGREGATE_TOTALS_MATCH"),
    )
    for index, (origin, outcome_class, reason_code) in enumerate(invalid):
        before = _count(db, "outcomes")
        with pytest.raises(sqlite3.IntegrityError):
            _insert_outcome(
                db,
                outcome_id=f"out_invalid_{index}",
                origin=origin,
                outcome_class=outcome_class,
                reason_code=reason_code,
            )
        assert _count(db, "outcomes") == before

    _insert_delivery(db)
    valid = (
        ("reconciliation", "UNAMBIGUOUS_MATCH", "MATCHED_REFERENCE"),
        ("reconciliation", "AGGREGATE_AMBIGUOUS", "AGGREGATE_TOTALS_MATCH"),
        ("reconciliation", "UNMATCHED", "SCOPE_UNKNOWN"),
        ("reconciliation", "CONTRADICTORY", "CONFLICTING_REFERENCE"),
        ("ingestion", "CONTRADICTORY", "UNKNOWN_PROVIDER_FORMAT"),
    )
    for index, (origin, outcome_class, reason_code) in enumerate(valid):
        _insert_outcome(
            db,
            outcome_id=f"out_valid_{index}",
            origin=origin,
            outcome_class=outcome_class,
            reason_code=reason_code,
            delivery_id=None if origin == "reconciliation" else "dlv_1",
        )
    assert _count(db, "outcomes") == len(valid)


# --- storage and ingestion packaging ----------------------------------------


def test_storage_and_ingestion_are_public_import_surfaces() -> None:
    """The installed package ships the schema and the pipeline, not repo docs."""
    storage = importlib.import_module("payment_reconciliation.storage")
    ingestion = importlib.import_module("payment_reconciliation.ingestion")
    api = importlib.import_module("payment_reconciliation.api")

    schema = getattr(storage, "SCHEMA_SQL")
    assert isinstance(schema, str)
    assert schema.lstrip().startswith("CREATE TABLE deliveries")
    assert "CREATE TABLE webhook_stats" in schema
    assert callable(storage.Database)
    assert callable(ingestion.import_statement)
    assert callable(ingestion.validate_envelope)
    assert callable(api.create_app)


def test_runtime_packages_never_read_repository_documentation() -> None:
    """The schema is package source; a runtime docs/SPEC.md read would break installs."""
    package = importlib.import_module("payment_reconciliation")
    assert package.__file__ is not None
    package_root = Path(package.__file__).parent
    sources = sorted(
        path
        for name in ("storage", "ingestion", "api")
        for path in (package_root / name).glob("*.py")
    )
    assert {path.parent.name for path in sources} == {"storage", "ingestion", "api"}
    for path in sources:
        text = path.read_text(encoding="utf-8")
        for forbidden in ("read_text(", "open(", "Path(__file__)"):
            assert forbidden not in text, f"{path} must not read repository files at runtime"


def test_wheel_data_files_stay_within_the_package() -> None:
    """No build configuration asks for repository documentation to be installed."""
    manifest = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert "packages = [\"src/payment_reconciliation\"]" in manifest
    assert "docs/SPEC.md" not in manifest


_COPY_IGNORE: Final = shutil.ignore_patterns(
    ".git",
    ".venv",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    ".hypothesis",
    "dist",
    "build",
    "*.egg-info",
    "odd",
    ".atl",
    "WRITING_NOTES.md",
)
_INTERNAL_FILES: Final = {
    "odd/tasks/internal.md": "internal odd note\n",
    ".atl/session.json": '{"internal": true}\n',
    ".env": "INTERNAL_SECRET=not-real\n",
    ".env.local": "INTERNAL_SECRET=not-real\n",
    "internal.db": "not a sqlite database\n",
    "internal.sqlite3": "not a sqlite database\n",
    "src/payment_reconciliation/.env.local": "INTERNAL_SECRET=not-real\n",
    "tests/internal.sqlite3": "not a sqlite database\n",
    "docs/WRITING_NOTES.md": "internal writing notes\n",
}


def _build_artifact(project: Path, directory: Path, target: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(
        [sys.executable, "-m", "hatchling", "build", "-t", target, "-d", str(directory)],
        cwd=project,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    suffix = ".whl" if target == "wheel" else ".tar.gz"
    artifacts = list(directory.glob(f"*{suffix}"))
    assert len(artifacts) == 1, artifacts
    return artifacts[0]


def _license_file_metadata(metadata: str) -> set[str]:
    return {
        line.removeprefix("License-File:").strip()
        for line in metadata.splitlines()
        if line.startswith("License-File:")
    }


def _internal_members(members: set[str]) -> set[str]:
    internal: set[str] = set()
    for member in members:
        parts = member.split("/")
        name = parts[-1]
        if (
            "odd" in parts
            or ".atl" in parts
            or name.startswith(".env")
            or name.endswith((".db", ".sqlite3"))
            or member == "docs/WRITING_NOTES.md"
        ):
            internal.add(member)
    return internal


def test_built_wheel_and_sdist_ship_legal_files_and_no_internal_files(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    shutil.copytree(REPO_ROOT, project, ignore=_COPY_IGNORE)
    for relative, contents in _INTERNAL_FILES.items():
        target = project / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(contents, encoding="utf-8")
        assert target.is_file()

    dist = tmp_path / "dist"
    wheel_path = _build_artifact(project, dist, "wheel")
    sdist_path = _build_artifact(project, dist, "sdist")

    legal = {
        "LICENSE": (REPO_ROOT / "LICENSE").read_bytes(),
        "src/payment_reconciliation/_tieout/LICENSE": (
            REPO_ROOT / "src/payment_reconciliation/_tieout/LICENSE"
        ).read_bytes(),
        "THIRD_PARTY_NOTICES.md": (REPO_ROOT / "THIRD_PARTY_NOTICES.md").read_bytes(),
    }
    expected_license_files = set(legal)

    with zipfile.ZipFile(wheel_path) as wheel:
        wheel_names = set(wheel.namelist())
        metadata_name = next(name for name in wheel_names if name.endswith(".dist-info/METADATA"))
        dist_info = metadata_name.rsplit("/", 1)[0]
        metadata = wheel.read(metadata_name).decode("utf-8")
        for relative, expected in legal.items():
            member = f"{dist_info}/licenses/{relative}"
            assert member in wheel_names
            assert wheel.read(member) == expected
        package_license = "payment_reconciliation/_tieout/LICENSE"
        assert package_license in wheel_names
        assert wheel.read(package_license) == legal["src/payment_reconciliation/_tieout/LICENSE"]
        assert _license_file_metadata(metadata) == expected_license_files
        assert _internal_members(wheel_names) == set()

    with tarfile.open(sdist_path, "r:gz") as sdist:
        names = sdist.getnames()
        roots = {name.split("/", 1)[0] for name in names}
        assert len(roots) == 1
        root = roots.pop()
        relative_names = {name.split("/", 1)[1] for name in names if "/" in name}
        pkg_info = sdist.extractfile(f"{root}/PKG-INFO")
        assert pkg_info is not None
        pkg_text = pkg_info.read().decode("utf-8")
        for relative, expected in legal.items():
            assert relative in relative_names
            extracted = sdist.extractfile(f"{root}/{relative}")
            assert extracted is not None
            assert extracted.read() == expected
        assert _license_file_metadata(pkg_text) == expected_license_files
        assert _internal_members(relative_names) == set()
