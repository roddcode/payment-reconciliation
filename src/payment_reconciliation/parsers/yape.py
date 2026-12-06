"""``yape/v1``: one synthetic, narrowly documented Yape text grammar.

The grammar is this project's own and was not copied from a third-party parser.
It makes no claim about real device text beyond the fixed phrase the grammar
anchors on. The amount is parsed with the domain's exact ``Decimal`` policy (no
``float``, no rounding), the payer is never captured, and the security-code line
is recognized only so it can be discarded: it is never a reference.
"""

from __future__ import annotations

import re
from typing import Final

from ..domain import DomainError, Provider, hash_reference, parse_money
from .registry import FormatVersion
from .results import ParseRejection, ParseRejectionReason, ParsedNotification, ParseResult

YAPE_PACKAGE: Final = "com.bcp.innovacxion.yapeapp"
YAPE_SOURCE_NAME: Final = "Yape"
YAPE_PARSER_VERSION: Final = "yape/v1"

_OPERATION_REFERENCE = r"[A-Za-z0-9][A-Za-z0-9-]{3,39}"
# The documented synthetic payer: one ASCII name-like token and one masked
# surname token. Any longer prose, a denial sentence, or an unmasked name is an
# unknown format; the full match below anchors line 1 at the start of ``text``.
_MASKED_PAYER = r"[A-Z][a-z]{2,15} [A-Z]\*{2,6}[a-z]?"
# Lines: the masked payer and fixed received-payment phrase, an optional
# operation reference, and an optional security-code line, in that order.
# ``\n`` only; each line accepts one optional terminal full stop. The amount
# token is deliberately permissive so malformed money is reported as such
# instead of silently matching a prefix.
_YAPE_V1 = re.compile(
    rf"(?:{_MASKED_PAYER}) te envió un pago por S/ (?P<amount>[0-9][0-9.]*)"
    rf"(?:\nNro\. de operación: *(?P<reference>{_OPERATION_REFERENCE})?\.?)?"
    r"(?:\nCódigo de seguridad: *[0-9]{4,8}\.?)?"
)


def parse_yape_v1(text: str) -> ParseResult | None:
    """Return ``None`` when the shape does not match, else a typed result."""
    match = _YAPE_V1.fullmatch(text)
    if match is None:
        return None
    try:
        money = parse_money(match.group("amount").removesuffix("."))
    except DomainError:
        return ParseRejection(ParseRejectionReason.MALFORMED_AMOUNT)
    return ParsedNotification(
        provider=Provider.YAPE,
        parser_version=YAPE_PARSER_VERSION,
        money=money,
        reference=hash_reference(match.group("reference")),
    )


YAPE_FORMAT: Final = FormatVersion(
    provider=Provider.YAPE,
    package=YAPE_PACKAGE,
    source_name=YAPE_SOURCE_NAME,
    parser_version=YAPE_PARSER_VERSION,
    parse=parse_yape_v1,
)
