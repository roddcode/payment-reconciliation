"""Ingestion pipeline tests: envelope, canonical identity, and typed persistence.

These exercise the transport-independent part of the webhook: the strict
two-tier envelope, the canonical payload hash (sorted keys, compact separators,
all documented keys with optional keys normalized to ``null``), the derivation of the
delivery identity, and the mapping of a parsed notification or an explicit
ingestion exception into one atomic storage write. The HTTP contract itself is
tested in ``tests/test_webhook.py``.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Final, cast

import pytest

from payment_reconciliation.domain import (
    derive_delivery_id,
    derive_observation_id,
    hash_reference,
    new_source_event_id,
)
from payment_reconciliation.ingestion import (
    AndroidMessage487Payload,
    EnvelopeError,
    WebhookIngestor,
    canonical_payload_sha256,
    validate_envelope,
)
from payment_reconciliation.storage import (
    Database,
    DeliveryDisposition,
    IngestionCode,
    read_observations,
    read_webhook_stats,
)

DEVICE: Final = "e7b2c1d4-3a91-4b7e-9a2c-5f8d0e1a2b3c"
EVENT: Final = "9f0c1d2b7a4e4c53b0f1a4d8c0e9b712"
DELIVERY_ID: Final = derive_delivery_id(DEVICE, new_source_event_id(EVENT))
OBSERVATION_ID: Final = derive_observation_id(DELIVERY_ID)
SECURITY_CODE: Final = "424242"
TEXT: Final = (
    "Cliente S***o te envió un pago por S/ 25.00\n"
    "Nro. de operación: OP-SYNTH-0001\n"
    f"Código de seguridad: {SECURITY_CODE}"
)
PAYLOAD: Final[dict[str, object]] = {
    "schema_version": 1,
    "event_id": EVENT,
    "device_id": DEVICE,
    "device_code": "device-local-code",
    "message_type": "notification",
    "occurred_at": "2026-01-15T23:59:59.999999Z",
    "source": "com.bcp.innovacxion.yapeapp",
    "source_name": "Yape",
    "text": TEXT,
    "title": "Yape",
    "sender": None,
    "channel_id": None,
}
OPTIONAL_KEYS: Final = ("title", "sender", "channel_id")


def _payload(**overrides: object) -> dict[str, object]:
    payload = dict(PAYLOAD)
    payload.update(overrides)
    return payload


def _required_only() -> dict[str, object]:
    return {key: value for key, value in PAYLOAD.items() if key not in OPTIONAL_KEYS}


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


def _error_codes(payload: dict[str, object]) -> list[str]:
    with pytest.raises(EnvelopeError) as error:
        validate_envelope(payload)
    return list(error.value.errors)


# --- envelope ----------------------------------------------------------------


def test_envelope_accepts_the_published_wire_example() -> None:
    model = validate_envelope(PAYLOAD)
    assert isinstance(model, AndroidMessage487Payload)
    assert model.schema_version == 1
    assert model.event_id == EVENT
    assert model.message_type == "notification"
    assert model.title == "Yape"
    assert model.sender is None
    assert model.channel_id is None


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("1", ["value_type"]),
        (1.0, ["value_type"]),
        (True, ["value_type"]),
        (None, ["value_type"]),
    ],
)
def test_schema_version_must_be_the_json_integer(value: object, expected: list[str]) -> None:
    assert _error_codes(_payload(schema_version=value)) == expected


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"unknown_key": "x"}, ["unknown_key"]),
        ({"text": None}, ["value_type"]),
        ({"text": 5}, ["value_type"]),
        ({"title": 5}, ["value_type"]),
        ({"text": ""}, ["value_range"]),
        ({"event_id": "bad id"}, ["value_range"]),
        ({"event_id": "a" * 129}, ["value_range"]),
        ({"message_type": "n" * 33}, ["value_range"]),
        ({"text": "x" * 2049}, ["value_range"]),
        ({"device_code": ""}, ["value_range"]),
    ],
)
def test_envelope_bounds_types_and_unknown_keys(
    overrides: dict[str, object], expected: list[str]
) -> None:
    assert _error_codes(_payload(**overrides)) == expected


def test_missing_required_key_is_reported_without_its_name() -> None:
    payload = _payload()
    del payload["text"]
    with pytest.raises(EnvelopeError) as error:
        validate_envelope(payload)
    assert error.value.errors == ("missing_key",)
    assert "text" not in str(error.value)


@pytest.mark.parametrize(
    "occurred_at",
    [
        "2026-01-15T14:32:07+00:00",
        "2026-01-15 14:32:07Z",
        "2026-01-15T14:32:07",
        "2026-02-30T14:32:07Z",
        "2026-01-15T14:32:07.1234567Z",
        "2026-01-15T14:32:07z",
    ],
)
def test_occurred_at_must_be_a_utc_iso_instant(occurred_at: str) -> None:
    assert _error_codes(_payload(occurred_at=occurred_at)) == ["timestamp_format"]


def test_occurred_at_wrong_type_is_a_type_error() -> None:
    assert _error_codes(_payload(occurred_at=5)) == ["value_type"]


def test_error_identifiers_are_sorted_and_unique() -> None:
    payload = _payload(event_id="")
    payload["extra_one"] = 1
    payload["extra_two"] = 2
    assert _error_codes(payload) == ["unknown_key", "value_range"]


def test_lone_surrogates_are_rejected_as_out_of_range() -> None:
    # Valid JSON may carry an escaped lone surrogate; it is not UTF-8 text and
    # must be rejected at the envelope instead of crashing the canonical hash.
    surrogate = chr(0xD800)
    assert _error_codes(_payload(text=surrogate)) == ["value_range"]
    assert _error_codes(_payload(device_id=surrogate)) == ["value_range"]


def test_envelope_error_carries_no_payload_data() -> None:
    with pytest.raises(EnvelopeError) as error:
        validate_envelope(_payload(secret_probe="SECRET-VALUE"))
    assert error.value.errors == ("unknown_key",)
    assert "SECRET-VALUE" not in str(error.value)
    assert "secret_probe" not in str(error.value)
    assert not hasattr(error.value, "input")


# --- canonical identity ------------------------------------------------------


def test_absent_and_null_optional_keys_share_one_canonical_hash() -> None:
    omitted = validate_envelope(_required_only())
    explicit_null = validate_envelope(
        {
            "text": PAYLOAD["text"],
            "channel_id": None,
            "sender": None,
            "title": None,
            "source_name": "Yape",
            "source": "com.bcp.innovacxion.yapeapp",
            "occurred_at": PAYLOAD["occurred_at"],
            "message_type": "notification",
            "device_code": "device-local-code",
            "device_id": DEVICE,
            "event_id": EVENT,
            "schema_version": 1,
        }
    )
    assert canonical_payload_sha256(omitted) == canonical_payload_sha256(explicit_null)

    titled = validate_envelope(_payload(title="Yape"))
    assert canonical_payload_sha256(titled) != canonical_payload_sha256(omitted)


def test_canonical_hash_is_the_documented_sha256() -> None:
    model = validate_envelope(_required_only())
    canonical = (
        '{"channel_id":null,"device_code":"device-local-code",'
        f'"device_id":"{DEVICE}","event_id":"{EVENT}","message_type":"notification",'
        f'"occurred_at":"{PAYLOAD["occurred_at"]}","schema_version":1,"sender":null,'
        '"source":"com.bcp.innovacxion.yapeapp","source_name":"Yape",'
        f'"text":{json.dumps(TEXT, ensure_ascii=False)},"title":null}}'
    )
    expected = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    assert canonical_payload_sha256(model) == expected


def test_notification_key_joins_the_canonical_hash_only_when_it_is_sent() -> None:
    """Upgrading the server must not turn a stored delivery's retry into a conflict."""
    without_key = canonical_payload_sha256(validate_envelope(_payload()))
    null_key = canonical_payload_sha256(validate_envelope(_payload(notification_key=None)))
    with_key = canonical_payload_sha256(validate_envelope(_payload(notification_key="0|a|1|b|2")))
    other_key = canonical_payload_sha256(validate_envelope(_payload(notification_key="0|a|1|c|2")))

    assert null_key == without_key
    assert len({without_key, with_key, other_key}) == 3


def test_device_code_is_part_of_the_canonical_identity() -> None:
    first = validate_envelope(_payload())
    second = validate_envelope(_payload(device_code="another-device-code"))
    assert canonical_payload_sha256(first) != canonical_payload_sha256(second)


# --- persistence -------------------------------------------------------------


def test_ingestor_persists_one_observation_from_the_synthetic_payload(
    database: Database,
) -> None:
    ingestor = WebhookIngestor(database)
    result = ingestor.ingest(validate_envelope(PAYLOAD))

    assert result.status is DeliveryDisposition.ACCEPTED
    assert result.delivery_id == DELIVERY_ID
    assert result.source_event_id == EVENT
    assert read_webhook_stats(database).accepted_count == 1
    assert _count(database, "deliveries") == 1
    assert _count(database, "observations") == 1
    assert _count(database, "outcomes") == 0

    observation = read_observations(database)[0]
    assert observation.observation_id == OBSERVATION_ID
    assert observation.delivery_id == DELIVERY_ID
    assert observation.provider.value == "yape"
    assert observation.parser_version == "yape/v1"
    assert observation.money.amount_minor == 2500
    assert observation.money.currency == "PEN"
    assert observation.reference_sha256 == hash_reference("OP-SYNTH-0001")
    assert observation.observed_on == date(2026, 1, 15)
    assert observation.observed_at == datetime(2026, 1, 15, 23, 59, 59, 999999, tzinfo=UTC)
    assert observation.source_timestamp is None, "the transport reports no provider instant"
    assert observation.received_at.tzinfo is not None
    assert abs(observation.received_at - datetime.now(UTC)) < timedelta(minutes=5)


def test_ingestor_replay_and_conflict_keep_one_observation(database: Database) -> None:
    ingestor = WebhookIngestor(database)
    first = ingestor.ingest(validate_envelope(PAYLOAD))
    replay = ingestor.ingest(validate_envelope(PAYLOAD))
    conflict = ingestor.ingest(validate_envelope(_payload(text=TEXT.replace("25.00", "30.00"))))

    assert first.status is DeliveryDisposition.ACCEPTED
    assert replay.status is DeliveryDisposition.REPLAY
    assert conflict.status is DeliveryDisposition.CONFLICT
    assert conflict.delivery_id == DELIVERY_ID

    stats = read_webhook_stats(database)
    assert (stats.accepted_count, stats.replay_count, stats.conflict_count) == (1, 1, 1)
    assert _count(database, "observations") == 1
    assert _count(database, "outcomes") == 1
    with database.connection() as connection:
        reason = connection.execute("SELECT reason_code FROM outcomes").fetchone()
    assert reason == ("EVENT_ID_CONFLICT",)


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"schema_version": 0}, IngestionCode.MALFORMED_PAYLOAD),
        ({"schema_version": 2}, IngestionCode.MALFORMED_PAYLOAD),
        ({"message_type": "data"}, IngestionCode.MALFORMED_PAYLOAD),
        ({"source": "com.example.unknown"}, IngestionCode.UNKNOWN_PROVIDER_FORMAT),
        ({"source_name": "Plin"}, IngestionCode.UNKNOWN_PROVIDER_FORMAT),
        ({"source_name": "otro"}, IngestionCode.UNKNOWN_PROVIDER_FORMAT),
        ({"text": "Pago recibido: S/ 25.00"}, IngestionCode.UNKNOWN_PROVIDER_FORMAT),
        ({"text": TEXT.replace("25.00", "25.001")}, IngestionCode.UNKNOWN_PROVIDER_FORMAT),
    ],
)
def test_semantic_rejections_are_recorded_as_ingestion_exceptions(
    database: Database, overrides: dict[str, object], expected: IngestionCode
) -> None:
    ingestor = WebhookIngestor(database)
    result = ingestor.ingest(validate_envelope(_payload(**overrides)))

    assert result.status is DeliveryDisposition.ACCEPTED
    assert _count(database, "observations") == 0
    assert _count(database, "outcomes") == 1
    with database.connection() as connection:
        row = connection.execute(
            "SELECT origin, outcome_class, reason_code, delivery_id, explanation FROM outcomes"
        ).fetchone()
    assert row is not None
    assert row[0:3] == ("ingestion", "CONTRADICTORY", expected.value)
    assert row[3] == DELIVERY_ID
    assert TEXT not in cast("str", row[4])


def test_text_and_parser_content_are_not_persisted(database: Database) -> None:
    WebhookIngestor(database).ingest(validate_envelope(PAYLOAD))
    dump = _dump_text(database)
    for forbidden in (TEXT, SECURITY_CODE, "OP-SYNTH-0001", "Cliente S***o", DEVICE):
        assert forbidden not in dump
    assert "com.bcp.innovacxion.yapeapp" not in dump
    assert "device-local-code" not in dump


def _dump_text(database: Database) -> str:
    values: list[str] = []
    with database.connection() as connection:
        tables = [
            cast("str", row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        ]
        for table in tables:
            for row in connection.execute(f"SELECT * FROM {table}").fetchall():
                values.extend(str(value) for value in row if value is not None)
    return "\n".join(values)


def test_ingestor_rolls_back_a_failed_semantic_write(database: Database) -> None:
    with database.connection() as connection:
        connection.execute(
            "CREATE TRIGGER fail_outcome BEFORE INSERT ON outcomes"
            " BEGIN SELECT RAISE(ABORT, 'forced'); END"
        )
    with pytest.raises(sqlite3.IntegrityError):
        WebhookIngestor(database).ingest(validate_envelope(_payload(schema_version=0)))
    assert read_webhook_stats(database).accepted_count == 0
    assert _count(database, "deliveries") == 0
    assert _count(database, "outcomes") == 0
