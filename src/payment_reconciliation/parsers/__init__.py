"""Versioned, deterministic notification parsers with explicit rejections.

Parser selection requires all three: an explicitly allowlisted emitter package,
that emitter's validated display hint, and a matching versioned text grammar. A
display label alone, a generic package, or an amount by itself selects nothing;
``sender``, ``channel_id``, and ``title`` are not inputs to selection because
they are not evidence of a payment.

Plin is an interoperable payment channel embedded in several banking
applications, not one universal application with one format. A Plin grammar is
therefore always banker/emitter specific. Only the message reported for the BBVA
application is registered; Plin from any other bank is an unknown emitter.
"""

from __future__ import annotations

from typing import Final

from .registry import FormatVersion, ParserRegistry
from .reported import PLIN_BBVA_FORMATS, YAPE_V2_FORMAT
from .results import (
    ParseRejection,
    ParseRejectionReason,
    ParseResult,
    ParsedNotification,
)
from .yape import (
    YAPE_FORMAT,
    YAPE_PACKAGE,
    YAPE_PARSER_VERSION,
    YAPE_SOURCE_NAME,
    parse_yape_v1,
)

DEFAULT_REGISTRY: Final = ParserRegistry((YAPE_V2_FORMAT, YAPE_FORMAT, *PLIN_BBVA_FORMATS))

__all__ = [
    "DEFAULT_REGISTRY",
    "PLIN_BBVA_FORMATS",
    "YAPE_FORMAT",
    "YAPE_PACKAGE",
    "YAPE_PARSER_VERSION",
    "YAPE_SOURCE_NAME",
    "YAPE_V2_FORMAT",
    "FormatVersion",
    "ParseRejection",
    "ParseRejectionReason",
    "ParseResult",
    "ParsedNotification",
    "ParserRegistry",
    "parse_yape_v1",
]
