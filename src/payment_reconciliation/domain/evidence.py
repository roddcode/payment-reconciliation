"""Three independent evidence models, and the payment channel they name.

A notification observation, an independently imported financial transaction,
and an optional commercial obligation are separate facts. None of them carries a
confirmation flag or a link to another model: a parsed notification can never
become a confirmed payment on its own. ``Provider`` is the payment channel
namespace persisted with an observation; the emitter application that delivered
the notification is a parser concern and is never stored.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum

from .errors import DomainError
from .ids import (
    DeliveryId,
    ObservationId,
    ObligationId,
    TransactionId,
    derive_observation_id,
    derive_transaction_id,
    require_delivery_id,
    require_observation_id,
    require_obligation_id,
    require_statement_id,
    require_transaction_id,
)
from .money import Money
from .references import ReferenceDigest, require_reference_digest
from .timestamps import ensure_utc, require_calendar_date


class Provider(StrEnum):
    """Payment channel namespace, not the banking app that emitted the notification."""

    YAPE = "yape"
    PLIN = "plin"


def _require_money(value: Money) -> Money:
    if not isinstance(value, Money):
        raise DomainError("money_invalid")
    return value


def _require_provider(value: Provider) -> Provider:
    if not isinstance(value, Provider):
        raise DomainError("provider_invalid")
    return value


def _require_parser_version(value: str) -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= 64:
        raise DomainError("parser_version_invalid")
    return value


@dataclass(frozen=True, slots=True, kw_only=True)
class NotificationObservation:
    """What one provider notification reported, with no claim that funds settled."""

    observation_id: ObservationId
    delivery_id: DeliveryId
    provider: Provider
    parser_version: str
    money: Money
    observed_on: date
    observed_at: datetime
    received_at: datetime
    reference_sha256: ReferenceDigest | None = None
    source_timestamp: datetime | None = None

    def __post_init__(self) -> None:
        require_observation_id(self.observation_id)
        require_delivery_id(self.delivery_id)
        if self.observation_id != derive_observation_id(self.delivery_id):
            raise DomainError("observation_id_mismatch")
        _require_provider(self.provider)
        _require_parser_version(self.parser_version)
        _require_money(self.money)
        require_calendar_date(self.observed_on)
        require_reference_digest(self.reference_sha256)
        object.__setattr__(self, "observed_at", ensure_utc(self.observed_at))
        object.__setattr__(self, "received_at", ensure_utc(self.received_at))
        if self.source_timestamp is not None:
            object.__setattr__(self, "source_timestamp", ensure_utc(self.source_timestamp))


@dataclass(frozen=True, slots=True, kw_only=True)
class FinancialTransaction:
    """One money movement from an independent statement row."""

    transaction_id: TransactionId
    statement_id: str
    row_number: int
    money: Money
    booked_on: date
    reference_sha256: ReferenceDigest | None = None
    source_timestamp: datetime | None = None

    def __post_init__(self) -> None:
        require_transaction_id(self.transaction_id)
        require_statement_id(self.statement_id)
        if isinstance(self.row_number, bool) or not isinstance(self.row_number, int):
            raise DomainError("row_number_invalid")
        if self.row_number < 1:
            raise DomainError("row_number_invalid")
        if self.transaction_id != derive_transaction_id(self.statement_id, self.row_number):
            raise DomainError("transaction_id_mismatch")
        _require_money(self.money)
        require_calendar_date(self.booked_on)
        require_reference_digest(self.reference_sha256)
        if self.source_timestamp is not None:
            object.__setattr__(self, "source_timestamp", ensure_utc(self.source_timestamp))


@dataclass(frozen=True, slots=True, kw_only=True)
class Obligation:
    """An optional commercial sale or invoice: an independent dimension."""

    obligation_id: ObligationId
    money: Money
    created_at: datetime
    due_on: date | None = None
    reference_sha256: ReferenceDigest | None = None

    def __post_init__(self) -> None:
        require_obligation_id(self.obligation_id)
        _require_money(self.money)
        require_reference_digest(self.reference_sha256)
        object.__setattr__(self, "created_at", ensure_utc(self.created_at))
        if self.due_on is not None:
            require_calendar_date(self.due_on)
