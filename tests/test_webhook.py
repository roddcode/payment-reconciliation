"""HTTP contract tests for the authenticated AndroidMessage487 webhook.

The endpoint is a real ASGI app — no monkeypatched handler — and every write goes
through real SQLite connections. The tests pin the published contract: auth before
the body is read, actual body bytes (chunked included) limited to 64 KiB, strict
two-tier validation, exact response bodies, counters that move only for admitted
attempts, one redacted durable exception per distinct conflicting payload, and
redacted logs. The concurrency test drives 100 authenticated deliveries from
independent threads and therefore independent SQLite connections/transactions.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Final, cast

import httpx
import pytest
from fastapi import FastAPI

from payment_reconciliation.api import WEBHOOK_PATH, WEBHOOK_TOKEN_ENV, create_app
from payment_reconciliation.domain import derive_delivery_id, new_source_event_id
from payment_reconciliation.ingestion import MAX_WEBHOOK_BODY_BYTES
from payment_reconciliation.storage import Database, read_webhook_stats

TOKEN: Final = "synthetic-test-token-not-a-real-key"
DEVICE: Final = "e7b2c1d4-3a91-4b7e-9a2c-5f8d0e1a2b3c"
EVENT: Final = "9f0c1d2b7a4e4c53b0f1a4d8c0e9b712"
DELIVERY_ID: Final = derive_delivery_id(DEVICE, new_source_event_id(EVENT))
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
    "occurred_at": "2026-01-15T14:32:07Z",
    "source": "com.bcp.innovacxion.yapeapp",
    "source_name": "Yape",
    "text": TEXT,
    "title": "Yape",
    "sender": None,
    "channel_id": None,
}
ACCEPTED_BODY: Final = (
    b'{"status":"accepted","event_id":"9f0c1d2b7a4e4c53b0f1a4d8c0e9b712"}'
)
BASE_URL: Final = "http://payrecon.test"


@pytest.fixture()
def database(tmp_path: Path) -> Database:
    instance = Database(tmp_path / "payrecon.sqlite3")
    instance.initialize()
    return instance


@pytest.fixture()
def app(database: Database, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    monkeypatch.setenv(WEBHOOK_TOKEN_ENV, TOKEN)
    return create_app(database)


def _payload(**overrides: object) -> dict[str, object]:
    payload = dict(PAYLOAD)
    payload.update(overrides)
    return payload


def _body(payload: dict[str, object] | None = None) -> bytes:
    return json.dumps(PAYLOAD if payload is None else payload).encode("utf-8")


def _auth(token: str = TOKEN) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _post(
    app: FastAPI,
    *,
    content: bytes | AsyncIterator[bytes] | None = None,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    return asyncio.run(_post_async(app, content=content, headers=headers))


async def _post_async(
    app: FastAPI,
    *,
    content: bytes | AsyncIterator[bytes] | None,
    headers: dict[str, str] | None,
) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url=BASE_URL) as client:
        return await client.post(WEBHOOK_PATH, content=content, headers=headers)


async def _chunks(body: bytes, size: int = 1024) -> AsyncIterator[bytes]:
    for start in range(0, len(body), size):
        yield body[start : start + size]


def _stats(database: Database) -> tuple[int, int, int]:
    stats = read_webhook_stats(database)
    return (stats.accepted_count, stats.replay_count, stats.conflict_count)


def _count(database: Database, table: str) -> int:
    with database.connection() as connection:
        row = connection.execute(f"SELECT count(*) FROM {table}").fetchone()
    assert row is not None
    return cast("int", row[0])


# --- admitted deliveries -----------------------------------------------------


def test_new_delivery_is_accepted_with_the_published_ack(
    app: FastAPI, database: Database
) -> None:
    response = _post(app, content=_body(), headers=_auth())

    assert response.status_code == 202
    assert response.content == ACCEPTED_BODY
    assert response.headers["content-type"].startswith("application/json")
    assert _stats(database) == (1, 0, 0)
    assert _count(database, "deliveries") == 1
    assert _count(database, "observations") == 1
    assert _count(database, "outcomes") == 0


def test_retry_returns_the_same_ack_and_moves_only_telemetry(
    app: FastAPI, database: Database
) -> None:
    body = _body()
    first = _post(app, content=body, headers=_auth())
    with database.connection() as connection:
        received = connection.execute("SELECT received_at FROM observations").fetchone()

    replay = _post(app, content=body, headers=_auth())

    assert first.status_code == 202
    assert replay.status_code == 200
    assert replay.content == ACCEPTED_BODY
    assert _stats(database) == (1, 1, 0)
    assert _count(database, "observations") == 1
    with database.connection() as connection:
        assert connection.execute("SELECT received_at FROM observations").fetchone() == received


def test_absent_and_null_optional_keys_share_one_delivery_identity(
    app: FastAPI, database: Database
) -> None:
    without_optional = {
        key: value
        for key, value in PAYLOAD.items()
        if key not in {"title", "sender", "channel_id"}
    }
    explicit_null = {
        "channel_id": None,
        "text": PAYLOAD["text"],
        "source_name": "Yape",
        "sender": None,
        "source": "com.bcp.innovacxion.yapeapp",
        "occurred_at": PAYLOAD["occurred_at"],
        "message_type": "notification",
        "device_code": "device-local-code",
        "device_id": DEVICE,
        "event_id": EVENT,
        "schema_version": 1,
        "title": None,
    }

    first = _post(app, content=_body(without_optional), headers=_auth())
    replay = _post(app, content=_body(explicit_null), headers=_auth())

    assert first.status_code == 202
    assert replay.status_code == 200
    assert replay.content == ACCEPTED_BODY
    assert _stats(database) == (1, 1, 0)
    assert _count(database, "observations") == 1


def test_collector_1_3_notification_key_is_accepted_and_never_groups_payments(
    app: FastAPI, database: Database, caplog: pytest.LogCaptureFixture
) -> None:
    """Android may reuse one key for two payments, so only ``event_id`` is identity."""
    key = "0|com.bcp.innovacxion.yapeapp|42|SYNTHETIC-KEY|10123"
    first = _body(_payload(notification_key=key))
    second = _body(_payload(notification_key=key, event_id="second-synthetic-event"))

    with caplog.at_level(logging.DEBUG):
        statuses = [
            _post(app, content=body, headers=_auth()).status_code
            for body in (first, first, second)
        ]

    assert statuses == [202, 200, 202]
    assert _stats(database) == (2, 1, 0)
    assert _count(database, "observations") == 2
    assert "SYNTHETIC-KEY" not in caplog.text
    with database.connection() as connection:
        assert "SYNTHETIC-KEY" not in "\n".join(connection.iterdump())


def test_same_event_with_different_content_is_an_explicit_conflict(
    app: FastAPI, database: Database
) -> None:
    accepted = _post(app, content=_body(), headers=_auth())
    changed = _body(_payload(text=TEXT.replace("25.00", "30.00")))

    conflict = _post(app, content=changed, headers=_auth())

    assert accepted.status_code == 202
    assert conflict.status_code == 409
    assert conflict.json() == {
        "status": "conflict",
        "delivery_id": str(DELIVERY_ID),
    }
    assert set(conflict.json()) == {"status", "delivery_id"}, "no payload echo"
    assert _stats(database) == (1, 0, 1)
    assert _count(database, "observations") == 1
    assert _count(database, "outcomes") == 1
    with database.connection() as connection:
        observation = connection.execute("SELECT amount_minor FROM observations").fetchone()
        reason = connection.execute("SELECT reason_code, origin FROM outcomes").fetchone()
    assert observation == (2500,), "the existing observation is never rewritten"
    assert reason == ("EVENT_ID_CONFLICT", "ingestion")

    repeat = _post(app, content=changed, headers=_auth())
    assert repeat.status_code == 409
    assert _stats(database) == (1, 0, 2)
    assert _count(database, "outcomes") == 1, "one exception per distinct conflicting hash"

    changed_again = _body(_payload(text=TEXT.replace("25.00", "40.00")))
    other = _post(app, content=changed_again, headers=_auth())
    assert other.status_code == 409
    assert _stats(database) == (1, 0, 3)
    assert _count(database, "outcomes") == 2


def test_identical_text_with_a_different_event_id_is_a_second_delivery(
    app: FastAPI, database: Database
) -> None:
    first = _post(app, content=_body(), headers=_auth())
    second = _post(app, content=_body(_payload(event_id="evt-synthetic-0002")), headers=_auth())

    assert (first.status_code, second.status_code) == (202, 202)
    assert _stats(database) == (2, 0, 0)
    assert _count(database, "deliveries") == 2
    assert _count(database, "observations") == 2, (
        "two legitimate identical payments are never content-deduplicated"
    )


def test_same_event_id_on_another_device_is_a_second_delivery(
    app: FastAPI, database: Database
) -> None:
    first = _post(app, content=_body(), headers=_auth())
    second = _post(app, content=_body(_payload(device_id="another-device")), headers=_auth())

    assert (first.status_code, second.status_code) == (202, 202)
    assert _stats(database) == (2, 0, 0)
    assert _count(database, "observations") == 2


def test_semantic_rejection_is_acknowledged_and_recorded(
    app: FastAPI, database: Database
) -> None:
    response = _post(app, content=_body(_payload(schema_version=0)), headers=_auth())

    assert response.status_code == 202
    assert response.content == ACCEPTED_BODY
    assert _stats(database) == (1, 0, 0)
    assert _count(database, "observations") == 0
    with database.connection() as connection:
        reason = connection.execute("SELECT reason_code FROM outcomes").fetchone()
    assert reason == ("MALFORMED_PAYLOAD",), "an authenticated but unusable payload is visible"


def test_unknown_provider_format_is_acknowledged_without_money(
    app: FastAPI, database: Database
) -> None:
    response = _post(
        app,
        content=_body(_payload(source="com.example.other-wallet")),
        headers=_auth(),
    )
    assert response.status_code == 202
    assert _count(database, "observations") == 0
    with database.connection() as connection:
        reason = connection.execute("SELECT reason_code FROM outcomes").fetchone()
    assert reason == ("UNKNOWN_PROVIDER_FORMAT",)


# --- authentication and limits ----------------------------------------------


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer wrong-token"},
        {"Authorization": "Bearer "},
        {"Authorization": "Basic synthetic-test-token-not-a-real-key"},
        {"Authorization": "synthetic-test-token-not-a-real-key"},
    ],
)
def test_missing_or_invalid_bearer_token_is_rejected_without_effects(
    app: FastAPI, database: Database, headers: dict[str, str]
) -> None:
    response = _post(app, content=_body(), headers=headers)

    assert response.status_code == 401
    assert response.content == b""
    assert _stats(database) == (0, 0, 0)
    assert _count(database, "deliveries") == 0


def test_authentication_happens_before_the_body_is_read(
    app: FastAPI, database: Database
) -> None:
    invalid_json = _post(app, content=b"not json at all", headers={})
    oversized = _post(app, content=b"x" * (MAX_WEBHOOK_BODY_BYTES + 1), headers={})

    assert invalid_json.status_code == 401
    assert oversized.status_code == 401
    assert _stats(database) == (0, 0, 0)


def test_app_fails_closed_without_a_configured_token(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(WEBHOOK_TOKEN_ENV, raising=False)
    with pytest.raises(RuntimeError, match=WEBHOOK_TOKEN_ENV):
        create_app(database)

    monkeypatch.setenv(WEBHOOK_TOKEN_ENV, "")
    with pytest.raises(RuntimeError, match=WEBHOOK_TOKEN_ENV):
        create_app(database)


def test_oversized_body_with_content_length_is_rejected_without_effects(
    app: FastAPI, database: Database
) -> None:
    response = _post(app, content=b"x" * (MAX_WEBHOOK_BODY_BYTES + 1), headers=_auth())

    assert response.status_code == 413
    assert response.content == b""
    assert _stats(database) == (0, 0, 0)
    assert _count(database, "deliveries") == 0


def test_oversized_chunked_body_is_rejected_without_effects(
    app: FastAPI, database: Database
) -> None:
    oversized = b"{" + b"x" * (MAX_WEBHOOK_BODY_BYTES + 1)
    # A streaming body has no Content-Length, so the limit must be enforced on
    # the bytes actually received.
    streamed = httpx.Request("POST", BASE_URL + WEBHOOK_PATH, content=_chunks(oversized))
    assert "content-length" not in streamed.headers
    assert streamed.headers["transfer-encoding"] == "chunked"

    response = _post(app, content=_chunks(oversized), headers=_auth())

    assert response.status_code == 413
    assert response.content == b""
    assert _stats(database) == (0, 0, 0)
    assert _count(database, "deliveries") == 0


def test_chunked_body_within_the_limit_is_accepted(
    app: FastAPI, database: Database
) -> None:
    response = _post(app, content=_chunks(_body()), headers=_auth())

    assert response.status_code == 202
    assert response.content == ACCEPTED_BODY
    assert _stats(database) == (1, 0, 0)


def test_body_at_the_exact_limit_is_accepted(app: FastAPI, database: Database) -> None:
    body = _body()
    padded = body + b" " * (MAX_WEBHOOK_BODY_BYTES - len(body))
    assert len(padded) == MAX_WEBHOOK_BODY_BYTES

    padded_response = _post(app, content=padded, headers=_auth())
    replay = _post(app, content=body, headers=_auth())

    assert padded_response.status_code == 202
    assert replay.status_code == 200, "trailing whitespace does not change the canonical payload"
    assert _stats(database) == (1, 1, 0)


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"not json",
        b"[1,2]",
        b'"text"',
        b"null",
        b'{"unterminated": ',
        b'{"schema_version": NaN}',
    ],
)
def test_unparseable_json_is_rejected_with_400_and_writes_nothing(
    app: FastAPI, database: Database, content: bytes
) -> None:
    response = _post(app, content=content, headers=_auth())

    assert response.status_code == 400
    assert response.content == b'{"status":"rejected","reason":"invalid_json"}'
    assert _stats(database) == (0, 0, 0)
    assert _count(database, "deliveries") == 0
    assert _count(database, "outcomes") == 0


def test_deeply_nested_json_is_rejected_as_invalid_json(
    app: FastAPI, database: Database
) -> None:
    response = _post(app, content=b"[" * 20_000 + b"]" * 20_000, headers=_auth())

    assert response.status_code == 400
    assert response.content == b'{"status":"rejected","reason":"invalid_json"}'
    assert _stats(database) == (0, 0, 0)


def test_unencodable_content_is_rejected_without_a_server_error(
    app: FastAPI, database: Database
) -> None:
    # ``json.dumps`` escapes a lone surrogate, so the request is valid JSON.
    body = json.dumps(_payload(text=chr(0xD800))).encode("ascii")

    response = _post(app, content=body, headers=_auth())

    assert response.status_code == 422
    assert response.json() == {
        "status": "rejected",
        "reason": "invalid_envelope",
        "errors": ["value_range"],
    }
    assert _stats(database) == (0, 0, 0)
    assert _count(database, "deliveries") == 0


# --- envelope validation -----------------------------------------------------


@pytest.mark.parametrize(
    ("mutation", "expected"),
    [
        ({"unknown_attacker_key": "SECRET-VALUE"}, ["unknown_key"]),
        ({"schema_version": "1"}, ["value_type"]),
        ({"schema_version": 1.0}, ["value_type"]),
        ({"schema_version": True}, ["value_type"]),
        ({"text": ""}, ["value_range"]),
        ({"text": "x" * 2049}, ["value_range"]),
        ({"event_id": "bad id"}, ["value_range"]),
        ({"occurred_at": "2026-01-15T14:32:07+00:00"}, ["timestamp_format"]),
        (
            {"event_id": "", "unknown_attacker_key": "SECRET-VALUE"},
            ["unknown_key", "value_range"],
        ),
    ],
)
def test_envelope_failure_returns_fixed_identifiers_and_writes_nothing(
    app: FastAPI,
    database: Database,
    mutation: dict[str, object],
    expected: list[str],
) -> None:
    response = _post(app, content=_body(_payload(**mutation)), headers=_auth())

    assert response.status_code == 422
    assert response.json() == {
        "status": "rejected",
        "reason": "invalid_envelope",
        "errors": expected,
    }
    assert set(response.json()) == {"status", "reason", "errors"}
    assert "SECRET-VALUE" not in response.text
    assert "unknown_attacker_key" not in response.text
    assert "input" not in response.text
    assert _stats(database) == (0, 0, 0)
    assert _count(database, "deliveries") == 0
    assert _count(database, "observations") == 0
    assert _count(database, "outcomes") == 0


def test_missing_required_key_is_rejected_without_persisting(
    app: FastAPI, database: Database
) -> None:
    payload = _payload()
    del payload["text"]

    response = _post(app, content=_body(payload), headers=_auth())

    assert response.status_code == 422
    assert response.json()["errors"] == ["missing_key"]
    assert _stats(database) == (0, 0, 0)


# --- concurrency -------------------------------------------------------------


def test_concurrent_100_authenticated_deliveries_persist_one_effect(
    app: FastAPI, database: Database
) -> None:
    body = _body()

    def deliver(_: int) -> httpx.Response:
        return _post(app, content=body, headers=_auth())

    with ThreadPoolExecutor(max_workers=100) as pool:
        responses = list(pool.map(deliver, range(100)))

    statuses = sorted(response.status_code for response in responses)
    assert statuses == [200] * 99 + [202]
    assert {response.content for response in responses} == {ACCEPTED_BODY}
    assert _stats(database) == (1, 99, 0)
    assert _count(database, "deliveries") == 1
    assert _count(database, "observations") == 1
    assert _count(database, "outcomes") == 0


# --- privacy and logging -----------------------------------------------------

_FORBIDDEN_LOG_FRAGMENTS: Final = (
    TOKEN,
    "Bearer",
    TEXT,
    SECURITY_CODE,
    "OP-SYNTH-0001",
    "Cliente S***o",
    DEVICE,
    "device-local-code",
    "com.bcp.innovacxion.yapeapp",
)


def test_logs_are_allowlisted_and_redacted(
    app: FastAPI, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    _post(app, content=_body(), headers=_auth())
    _post(app, content=_body(), headers=_auth())
    _post(app, content=_body(_payload(text="Pago recibido: S/ 25.00")), headers=_auth())
    _post(app, content=_body(), headers={})
    _post(app, content=b"null", headers=_auth())
    _post(app, content=_body(_payload(text="")), headers=_auth())

    messages = [record.getMessage() for record in caplog.records]
    joined = "\n".join(messages)
    assert "status=202" in joined
    assert "status=200" in joined
    assert "status=409" in joined
    assert "status=401" in joined
    assert "status=400" in joined
    assert "status=422" in joined
    for forbidden in _FORBIDDEN_LOG_FRAGMENTS:
        assert forbidden not in joined, f"log output leaked {forbidden!r}"


def test_accepted_response_echoes_only_the_event_id(
    app: FastAPI, database: Database
) -> None:
    response = _post(app, content=_body(), headers=_auth())

    assert response.json() == {"status": "accepted", "event_id": EVENT}
    assert set(response.json()) == {"status", "event_id"}


def test_database_never_stores_raw_transport_content(
    app: FastAPI, database: Database
) -> None:
    transport_only = _payload(
        title="Synthetic title",
        sender="Synthetic sender",
        channel_id="synthetic-channel",
    )
    _post(app, content=_body(transport_only), headers=_auth())
    _post(
        app,
        content=_body({**transport_only, "text": TEXT.replace("25.00", "30.00")}),
        headers=_auth(),
    )

    dump = _dump(database)
    for forbidden in (
        TEXT,
        SECURITY_CODE,
        "OP-SYNTH-0001",
        "Cliente S***o",
        DEVICE,
        "device-local-code",
        "com.bcp.innovacxion.yapeapp",
        "Synthetic title",
        "Synthetic sender",
        "synthetic-channel",
        "Bearer",
        TOKEN,
    ):
        assert forbidden not in dump


def _dump(database: Database) -> str:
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


def test_the_wire_event_id_is_stored_unchanged(database: Database, app: FastAPI) -> None:
    model_event_id = EVENT
    _post(app, content=_body(), headers=_auth())
    with database.connection() as connection:
        row = connection.execute(
            "SELECT source_event_id, payload_sha256, received_at FROM deliveries"
        ).fetchone()
    assert row is not None
    assert row[0] == model_event_id
    digest = cast("str", row[1])
    assert len(digest) == 64 and digest == digest.lower()
    received_at = cast("str", row[2])
    assert datetime.fromisoformat(received_at.replace("Z", "+00:00")).tzinfo == UTC
    # The stored payload hash is the canonical JSON hash, never the raw body hash.
    assert digest != hashlib.sha256(_body()).hexdigest()
