"""The five typed identities and the single derivation of each one.

``delivery_id`` is derived exactly once, from the canonical §2 preimage, so the
collector's retry, our storage, and any replay agree. The raw device identifier
never enters a stored value: only a digest and its 16-character prefix do.
``source_event_id`` stays the collector's opaque device-scoped event id, and two
events with different ids are always different deliveries even when their
content is byte-identical.
"""

from __future__ import annotations

import hashlib
import re
from typing import NewType

from .errors import DomainError

DeliveryId = NewType("DeliveryId", str)
SourceEventId = NewType("SourceEventId", str)
ObservationId = NewType("ObservationId", str)
TransactionId = NewType("TransactionId", str)
ObligationId = NewType("ObligationId", str)

_SOURCE_EVENT_ID = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
_STATEMENT_ID = re.compile(r"stmt_[0-9a-f]{32}")
_HEX32 = re.compile(r"[0-9a-f]{32}")
_SCOPE_PREFIX = "android-message487/"


def _bounded(value: str, maximum: int, code: str) -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= maximum:
        raise DomainError(code)
    return value


def _device_digest(device_id: str) -> str:
    raw = _bounded(device_id, 128, "device_id_invalid")
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def derive_transport_scope(device_id: str) -> str:
    """Collector namespace plus the device digest prefix; no raw device id."""
    return _SCOPE_PREFIX + _device_digest(device_id)[:16]


def derive_delivery_id(device_id: str, source_event_id: SourceEventId) -> DeliveryId:
    """Derive the one delivery identity: ``sha256(utf8(v1 0x1F digest 0x1F event))``."""
    digest = _device_digest(device_id)
    event = require_source_event_id(source_event_id)
    preimage = (
        b"v1\x1f"
        + digest.encode("ascii")
        + b"\x1f"
        + event.encode("ascii")
    )
    return DeliveryId("dlv_" + hashlib.sha256(preimage).hexdigest()[:32])


def derive_observation_id(delivery_id: DeliveryId) -> ObservationId:
    """Observation identity follows its delivery, so replays resolve to one row."""
    require_delivery_id(delivery_id)
    digest = hashlib.sha256(delivery_id.encode("utf-8")).hexdigest()[:32]
    return ObservationId("obs_" + digest)


def derive_transaction_id(statement_id: str, row_number: int) -> TransactionId:
    """Transaction identity follows its statement file and 1-based data row."""
    require_statement_id(statement_id)
    if isinstance(row_number, bool) or not isinstance(row_number, int) or row_number < 1:
        raise DomainError("row_number_invalid")
    digest = hashlib.sha256(f"{statement_id}:{row_number}".encode("utf-8")).hexdigest()[:32]
    return TransactionId("txn_" + digest)


def new_obligation_id(raw: str) -> ObligationId:
    """Obligation identity is opaque and supplied by the caller, 1..64 chars."""
    return ObligationId(_bounded(raw, 64, "obligation_id_invalid"))


def new_source_event_id(raw: str) -> SourceEventId:
    """The collector's opaque event id, unchanged, 1..128 allowed characters."""
    if not isinstance(raw, str) or _SOURCE_EVENT_ID.fullmatch(raw) is None:
        raise DomainError("source_event_id_invalid")
    return SourceEventId(raw)


def require_source_event_id(value: SourceEventId) -> SourceEventId:
    return new_source_event_id(value)


def require_statement_id(value: str) -> str:
    if not isinstance(value, str) or _STATEMENT_ID.fullmatch(value) is None:
        raise DomainError("statement_id_invalid")
    return value


def require_delivery_id(value: DeliveryId) -> DeliveryId:
    if (
        not isinstance(value, str)
        or not value.startswith("dlv_")
        or _HEX32.fullmatch(value[4:]) is None
    ):
        raise DomainError("delivery_id_invalid")
    return value


def require_observation_id(value: ObservationId) -> ObservationId:
    if (
        not isinstance(value, str)
        or not value.startswith("obs_")
        or _HEX32.fullmatch(value[4:]) is None
    ):
        raise DomainError("observation_id_invalid")
    return value


def require_transaction_id(value: TransactionId) -> TransactionId:
    if (
        not isinstance(value, str)
        or not value.startswith("txn_")
        or _HEX32.fullmatch(value[4:]) is None
    ):
        raise DomainError("transaction_id_invalid")
    return value


def require_obligation_id(value: ObligationId) -> ObligationId:
    return ObligationId(_bounded(value, 64, "obligation_id_invalid"))
