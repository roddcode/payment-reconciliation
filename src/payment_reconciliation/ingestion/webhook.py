"""Authenticated AndroidMessage487 v1 ingestion, independent of the HTTP layer.

Two validation tiers keep a rejection unambiguous. The envelope tier checks the
wire shape strictly (no unknown keys, the nine required keys present, declared
types and bounds, ``occurred_at`` a UTC instant) and reports only fixed
identifiers. The semantics tier checks the content: ``schema_version`` must be
the integer ``1``, ``message_type`` must denote a notification, and the emitter
plus text must resolve to a registered parser version. An authenticated delivery
that fails the semantics tier is persisted as an ingestion exception, never as
money.

The canonical payload hash is the idempotency key: keys sorted, separators
``(",", ":")``, UTF-8, no NaN/Infinity, and all nine required keys plus
``title``, ``sender``, and ``channel_id`` present. An absent optional key
canonicalizes to ``null``, so omitting a nullable field and sending it as
``null`` are the same delivery. ``notification_key`` (collector 1.3.0) joins the
canonical form only when it has a value, so hashes stored before it existed
still recognize their retries. It is never an identity: Android can reuse it.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from ..domain import (
    DeliveryId,
    DomainError,
    NotificationObservation,
    SourceEventId,
    derive_delivery_id,
    derive_observation_id,
    derive_transport_scope,
    new_source_event_id,
    parse_utc,
    reported_calendar_date,
)
from ..parsers import DEFAULT_REGISTRY, ParseRejection, ParsedNotification, ParserRegistry
from ..storage import (
    Database,
    DeliveryAttempt,
    DeliveryDisposition,
    DeliveryResult,
    IngestionCode,
    IngestionException,
    record_delivery,
)

MAX_WEBHOOK_BODY_BYTES: Final = 65536
NOTIFICATION_MESSAGE_TYPE: Final = "notification"
_RANGE_ERROR_TYPES: Final = frozenset(
    {
        "string_too_short",
        "string_too_long",
        "string_pattern_mismatch",
        "too_short",
        "too_long",
        "greater_than",
        "less_than",
    }
)


class EnvelopeError(ValueError):
    """Envelope validation failed; ``errors`` is the closed identifier vocabulary."""

    def __init__(self, errors: tuple[str, ...]) -> None:
        self.errors = errors
        super().__init__(",".join(errors))


class AndroidMessage487Payload(BaseModel):
    """The thirteen documented wire keys; anything else is an envelope error."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    schema_version: int
    event_id: str = Field(min_length=1, max_length=128)
    device_id: str = Field(min_length=1, max_length=128)
    device_code: str = Field(min_length=1, max_length=128)
    message_type: str = Field(min_length=1, max_length=32)
    occurred_at: str
    source: str = Field(min_length=1, max_length=128)
    source_name: str = Field(min_length=1, max_length=64)
    text: str = Field(min_length=1, max_length=2048)
    title: str | None = None
    sender: str | None = None
    channel_id: str | None = None
    notification_key: str | None = None

    @field_validator("event_id")
    @classmethod
    def _require_source_event_id(cls, value: str) -> str:
        try:
            new_source_event_id(value)
        except DomainError:
            raise ValueError("event_id is not a bounded opaque identifier") from None
        return value

    @field_validator("occurred_at")
    @classmethod
    def _require_utc_instant(cls, value: str) -> str:
        try:
            parse_utc(value)
        except DomainError:
            raise ValueError("occurred_at is not a UTC ISO-8601 instant") from None
        return value


@dataclass(frozen=True, slots=True)
class IngestResult:
    """The disposition, the logical delivery identity, and the source event."""

    status: DeliveryDisposition
    delivery_id: DeliveryId
    source_event_id: SourceEventId


def validate_envelope(payload: Mapping[str, object]) -> AndroidMessage487Payload:
    """Validate the wire shape, or raise ``EnvelopeError`` with fixed identifiers.

    Field names are attacker-controlled, so only the closed reason identifiers
    are reported; the submitted key, value, and Pydantic ``input``/``ctx`` never
    leave this function.
    """
    try:
        return AndroidMessage487Payload.model_validate(dict(payload))
    except ValidationError as error:
        identifiers = tuple(sorted({_identifier(detail) for detail in error.errors()}))
        raise EnvelopeError(identifiers) from None


def _identifier(detail: Mapping[str, object]) -> str:
    kind = detail.get("type")
    if kind == "missing":
        return "missing_key"
    if kind == "extra_forbidden":
        return "unknown_key"
    if kind == "value_error":
        if detail.get("loc") == ("occurred_at",):
            return "timestamp_format"
        return "value_range"
    if kind in _RANGE_ERROR_TYPES or kind == "string_unicode":
        # A lone UTF-16 surrogate is a JSON string that is not text we can store
        # or hash; pydantic reports it as ``string_unicode``.
        return "value_range"
    if isinstance(kind, str) and kind.endswith("_type"):
        return "value_type"
    return "value_type"


def canonical_payload_sha256(payload: AndroidMessage487Payload) -> str:
    """SHA-256 of the canonical JSON defined in the module docstring."""
    fields = payload.model_dump()
    if fields["notification_key"] is None:
        del fields["notification_key"]
    canonical = json.dumps(
        fields,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


class WebhookIngestor:
    """Turn one validated payload into exactly one atomic storage write."""

    def __init__(
        self, database: Database, *, registry: ParserRegistry = DEFAULT_REGISTRY
    ) -> None:
        self._database = database
        self._registry = registry

    def ingest(self, payload: AndroidMessage487Payload) -> IngestResult:
        source_event_id = new_source_event_id(payload.event_id)
        delivery_id = derive_delivery_id(payload.device_id, source_event_id)
        received_at = datetime.now(UTC)
        attempt = DeliveryAttempt(
            delivery_id=delivery_id,
            transport_scope=derive_transport_scope(payload.device_id),
            source_event_id=source_event_id,
            payload_sha256=canonical_payload_sha256(payload),
            received_at=received_at,
        )
        effect = self._effect(payload, delivery_id, received_at)
        result = record_delivery(self._database, attempt=attempt, effect=effect)
        return _ingest_result(result, source_event_id)

    def _effect(
        self,
        payload: AndroidMessage487Payload,
        delivery_id: DeliveryId,
        received_at: datetime,
    ) -> NotificationObservation | IngestionException:
        malformed = _malformed_reason(payload)
        if malformed is not None:
            return IngestionException(malformed)
        parsed = self._registry.parse_notification(
            source=payload.source,
            source_name=payload.source_name,
            text=payload.text,
        )
        if isinstance(parsed, ParseRejection):
            return IngestionException(IngestionCode.UNKNOWN_PROVIDER_FORMAT)
        return _observation(payload, parsed, delivery_id, received_at)


def _malformed_reason(payload: AndroidMessage487Payload) -> IngestionCode | None:
    if payload.schema_version != 1:
        return IngestionCode.MALFORMED_PAYLOAD
    if payload.message_type != NOTIFICATION_MESSAGE_TYPE:
        return IngestionCode.MALFORMED_PAYLOAD
    return None


def _observation(
    payload: AndroidMessage487Payload,
    parsed: ParsedNotification,
    delivery_id: DeliveryId,
    received_at: datetime,
) -> NotificationObservation:
    # The strict instant is parsed first; the observed date is then projected
    # from the reported text, never re-derived through a conversion.
    observed_at = parse_utc(payload.occurred_at)
    observed_on = reported_calendar_date(payload.occurred_at)
    return NotificationObservation(
        observation_id=derive_observation_id(delivery_id),
        delivery_id=delivery_id,
        provider=parsed.provider,
        parser_version=parsed.parser_version,
        money=parsed.money,
        observed_on=observed_on,
        observed_at=observed_at,
        received_at=received_at,
        reference_sha256=parsed.reference,
        source_timestamp=None,
    )


def _ingest_result(result: DeliveryResult, source_event_id: SourceEventId) -> IngestResult:
    return IngestResult(
        status=result.disposition,
        delivery_id=result.delivery_id,
        source_event_id=source_event_id,
    )


__all__ = [
    "MAX_WEBHOOK_BODY_BYTES",
    "NOTIFICATION_MESSAGE_TYPE",
    "AndroidMessage487Payload",
    "EnvelopeError",
    "IngestResult",
    "WebhookIngestor",
    "canonical_payload_sha256",
    "validate_envelope",
]
