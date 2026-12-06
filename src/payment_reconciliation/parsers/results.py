"""Typed parser outcomes: an explicit success, or an explicit redacted rejection.

A rejection carries one closed reason identifier and nothing else, so no
notification text, payer label, reference, or security code can travel with it.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from ..domain import Money, Provider, ReferenceDigest


class ParseRejectionReason(StrEnum):
    """Why no versioned grammar accepted the text."""

    UNKNOWN_EMITTER = "unknown_emitter"
    UNKNOWN_FORMAT = "unknown_format"
    MALFORMED_AMOUNT = "malformed_amount"


@dataclass(frozen=True, slots=True)
class ParsedNotification:
    """Exactly what a grammar establishes: channel, version, money, reference."""

    provider: Provider
    parser_version: str
    money: Money
    reference: ReferenceDigest | None


@dataclass(frozen=True, slots=True)
class ParseRejection:
    """No observation may be built from this result."""

    reason: ParseRejectionReason


type ParseResult = ParsedNotification | ParseRejection
