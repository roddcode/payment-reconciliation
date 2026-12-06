"""Application money policy around the vendored tieout money implementation.

The arithmetic is not reimplemented here. ``normalize_currency`` and
``to_minor_units`` from ``payment_reconciliation._tieout.money`` are the single
currency table and the single Decimal-to-minor-unit conversion, and the latter
refuses to round. This module adds only what v0.1 policy needs on top:

* the accepted text is a canonical plain decimal string (no sign, no grouping,
  no exponent, at most two decimal places);
* the only supported currency is ``PEN``;
* every value stays inside SQLite's signed 64-bit ``INTEGER`` range, and stored
  money is strictly positive.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import (
    MAX_EMAX,
    MIN_EMIN,
    ROUND_HALF_EVEN,
    Context,
    Decimal,
    DecimalException,
    DivisionByZero,
    InvalidOperation,
    Overflow,
    localcontext,
)

from .._tieout.errors import MoneyError
from .._tieout.money import normalize_currency, to_minor_units
from .errors import DomainError

MIN_MINOR_UNITS = -(2**63)
MAX_MINOR_UNITS = 2**63 - 1
SUPPORTED_CURRENCY = "PEN"

# Signed int64 cents need at most 19 significant digits; 28 is the decimal
# default and comfortably sufficient. ``len(text)`` widens it further, so an
# out-of-range or fractional value is never rounded into an accepted one.
_MINIMUM_CONVERSION_PRECISION = 28
_CONVERSION_TRAPS = [InvalidOperation, DivisionByZero, Overflow]

# ASCII digits only: ``\d`` would also accept Arabic-Indic or full-width digits.
_PLAIN_DECIMAL = re.compile(r"[0-9]+(?:\.[0-9]{1,2})?")


def checked_minor_units(value: int) -> int:
    """Validate an integer amount against the exact SQLite ``INTEGER`` range."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise DomainError("amount_not_integer")
    if not MIN_MINOR_UNITS <= value <= MAX_MINOR_UNITS:
        raise DomainError("amount_out_of_range")
    return value


def _canonical_currency(currency: str) -> str:
    try:
        canonical = normalize_currency(currency)
    except MoneyError:
        raise DomainError("currency_invalid") from None
    if canonical != currency:
        raise DomainError("currency_not_canonical")
    if canonical != SUPPORTED_CURRENCY:
        raise DomainError("currency_unsupported")
    return canonical


@dataclass(frozen=True, slots=True)
class Money:
    """An exact positive amount: integer minor units plus an ISO 4217 code."""

    amount_minor: int
    currency: str

    def __post_init__(self) -> None:
        amount = checked_minor_units(self.amount_minor)
        if amount <= 0:
            raise DomainError("amount_positive_required")
        _canonical_currency(self.currency)


def parse_money(text: str, currency: str = SUPPORTED_CURRENCY) -> Money:
    """Parse a canonical amount string into exact minor units, never rounding."""
    canonical = _canonical_currency(currency)
    if not isinstance(text, str) or _PLAIN_DECIMAL.fullmatch(text) is None:
        raise DomainError("amount_format")
    try:
        # The vendored conversion is exact, but ``scaleb``/``to_integral_value``
        # honor the ambient decimal context: a caller with ``prec=4`` would turn
        # 123.45 into 1.234E+4. Isolate the one arithmetic implementation in a
        # fresh, deterministic context (fixed rounding and traps) instead of
        # reimplementing it here.
        with localcontext(_conversion_context(text)):
            amount_minor = to_minor_units(Decimal(text), canonical)
    except (DecimalException, MoneyError):
        raise DomainError("amount_format") from None
    return Money(amount_minor, canonical)


def _conversion_context(text: str) -> Context:
    """Exact context for this input, independent of the caller's decimal context."""
    return Context(
        prec=max(_MINIMUM_CONVERSION_PRECISION, len(text)),
        rounding=ROUND_HALF_EVEN,
        Emin=MIN_EMIN,
        Emax=MAX_EMAX,
        capitals=1,
        clamp=0,
        flags=[],
        traps=_CONVERSION_TRAPS,
    )
