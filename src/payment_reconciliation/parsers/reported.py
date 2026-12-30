"""``yape/v2`` and ``plin/bbva/v1``: messages reported by other public projects.

We have not seen either message on a device. The grammars are this project's own
and follow the text that several unrelated repositories describe; the sources and
their commits are listed in ``THIRD_PARTY_NOTICES.md``. Neither message carries an
operation number, so these observations never have a reference. The 3-digit Yape
security code is required to recognize the message and then discarded: a thousand
values cannot identify a payment.
"""

from __future__ import annotations

import re
from typing import Final

from ..domain import DomainError, Provider, parse_money
from .registry import FormatVersion
from .results import ParseRejection, ParseRejectionReason, ParsedNotification, ParseResult
from .yape import YAPE_PACKAGE, YAPE_SOURCE_NAME

YAPE_V2_PARSER_VERSION: Final = "yape/v2"
PLIN_BBVA_PARSER_VERSION: Final = "plin/bbva/v1"
BBVA_PACKAGE: Final = "com.bbva.nxt_peru"
# The installed label is unverified: the store name and the short name are both plausible.
BBVA_SOURCE_NAMES: Final = ("BBVA", "BBVA Perú")

# Capitalized words, lower-case name particles in between, and an optional final
# ``*`` where the wallet cuts the name. Ordinary prose has other lower-case words.
_NAME: Final = r"[A-ZÁÉÍÓÚÑÜ][A-Za-zÁÉÍÓÚÑÜáéíóúñü'.-]{0,29}"
_PAYER: Final = rf"{_NAME}(?: (?:{_NAME}|del?|las?|los?|y)){{0,7}}\*?"
# A grouping comma is matched so that it is reported as a malformed amount.
_AMOUNT: Final = r"S/ ?(?P<amount>[0-9][0-9.,]*)"

_YAPE_V2: Final = re.compile(
    rf"{_PAYER} te envió un pago por {_AMOUNT}\. El cód\. de seguridad es: ?[0-9]{{3}}\.?"
)
_PLIN_BBVA_V1: Final = re.compile(rf"{_PAYER} te plineó {_AMOUNT}(?: ?\.)?")


def _parse(
    pattern: re.Pattern[str], text: str, provider: Provider, parser_version: str
) -> ParseResult | None:
    match = pattern.fullmatch(text)
    if match is None:
        return None
    try:
        money = parse_money(match.group("amount").removesuffix("."))
    except DomainError:
        return ParseRejection(ParseRejectionReason.MALFORMED_AMOUNT)
    return ParsedNotification(provider, parser_version, money, reference=None)


def parse_yape_v2(text: str) -> ParseResult | None:
    """Return ``None`` when the shape does not match, else a typed result."""
    return _parse(_YAPE_V2, text, Provider.YAPE, YAPE_V2_PARSER_VERSION)


def parse_plin_bbva_v1(text: str) -> ParseResult | None:
    """Return ``None`` when the shape does not match, else a typed result."""
    return _parse(_PLIN_BBVA_V1, text, Provider.PLIN, PLIN_BBVA_PARSER_VERSION)


YAPE_V2_FORMAT: Final = FormatVersion(
    provider=Provider.YAPE,
    package=YAPE_PACKAGE,
    source_name=YAPE_SOURCE_NAME,
    parser_version=YAPE_V2_PARSER_VERSION,
    parse=parse_yape_v2,
)
PLIN_BBVA_FORMATS: Final = tuple(
    FormatVersion(
        provider=Provider.PLIN,
        package=BBVA_PACKAGE,
        source_name=source_name,
        parser_version=PLIN_BBVA_PARSER_VERSION,
        parse=parse_plin_bbva_v1,
    )
    for source_name in BBVA_SOURCE_NAMES
)
