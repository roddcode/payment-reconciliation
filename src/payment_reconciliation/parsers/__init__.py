"""Versioned, deterministic notification parsers with explicit rejections.

Parser selection requires all three: an explicitly allowlisted emitter package,
that emitter's validated display hint, and a matching versioned text grammar. A
display label alone, a generic package, or an amount by itself selects nothing;
``sender``, ``channel_id``, and ``title`` are not inputs to selection because
they are not evidence of a payment.

Plin is an interoperable payment channel embedded in several banking
applications, not one universal application with one format. A Plin grammar is
therefore always banker/emitter specific; v0.1 registers no verified Plin
format, so every Plin delivery is rejected as an unknown emitter until one is
documented and tested. The registry seam supports such a format per emitter.
"""

from __future__ import annotations

from typing import Final

from .registry import FormatVersion, ParserRegistry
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

DEFAULT_REGISTRY: Final = ParserRegistry((YAPE_FORMAT,))

__all__ = [
    "DEFAULT_REGISTRY",
    "YAPE_FORMAT",
    "YAPE_PACKAGE",
    "YAPE_PARSER_VERSION",
    "YAPE_SOURCE_NAME",
    "FormatVersion",
    "ParseRejection",
    "ParseRejectionReason",
    "ParseResult",
    "ParsedNotification",
    "ParserRegistry",
    "parse_yape_v1",
]
