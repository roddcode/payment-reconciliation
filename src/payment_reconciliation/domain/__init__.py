"""Domain layer: money, time, the five identities, and independent evidence.

This package owns application policy around the vendored engine. The matching
core stays private at ``payment_reconciliation._tieout``; its ``Record`` is an
internal math view, never an evidence model here. Money arithmetic comes from
``_tieout.money``, which is the single currency table and the single conversion
to integer minor units.
"""

from __future__ import annotations

from .errors import DomainError
from .evidence import FinancialTransaction, NotificationObservation, Obligation, Provider
from .ids import (
    DeliveryId,
    ObservationId,
    ObligationId,
    SourceEventId,
    TransactionId,
    derive_delivery_id,
    derive_observation_id,
    derive_transaction_id,
    derive_transport_scope,
    new_obligation_id,
    new_source_event_id,
    require_delivery_id,
    require_observation_id,
    require_obligation_id,
    require_source_event_id,
    require_statement_id,
    require_transaction_id,
)
from .money import (
    MAX_MINOR_UNITS,
    MIN_MINOR_UNITS,
    SUPPORTED_CURRENCY,
    Money,
    checked_minor_units,
    parse_money,
)
from .references import ReferenceDigest, hash_reference, require_reference_digest
from .timestamps import (
    ensure_utc,
    format_utc,
    parse_utc,
    reported_calendar_date,
    require_calendar_date,
)

__all__ = [
    "MAX_MINOR_UNITS",
    "MIN_MINOR_UNITS",
    "SUPPORTED_CURRENCY",
    "DeliveryId",
    "DomainError",
    "FinancialTransaction",
    "Money",
    "NotificationObservation",
    "ObservationId",
    "Obligation",
    "ObligationId",
    "Provider",
    "ReferenceDigest",
    "SourceEventId",
    "TransactionId",
    "checked_minor_units",
    "derive_delivery_id",
    "derive_observation_id",
    "derive_transaction_id",
    "derive_transport_scope",
    "ensure_utc",
    "format_utc",
    "hash_reference",
    "new_obligation_id",
    "new_source_event_id",
    "parse_money",
    "parse_utc",
    "reported_calendar_date",
    "require_calendar_date",
    "require_delivery_id",
    "require_observation_id",
    "require_obligation_id",
    "require_reference_digest",
    "require_source_event_id",
    "require_statement_id",
    "require_transaction_id",
]
