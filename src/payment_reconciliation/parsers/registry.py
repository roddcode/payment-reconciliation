"""Emitter-scoped, versioned parser registry.

Selection never trusts a display name, a package name alone, or the presence of
an amount. A grammar runs only when the wire package is explicitly allowlisted
*and* the wire display label matches that emitter's validated hint *and* the text
matches the registered grammar version. Formats are tried in registration order,
so a newer version is registered before the older one it supersedes.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass

from ..domain import Provider
from .results import ParseRejection, ParseRejectionReason, ParseResult


@dataclass(frozen=True, slots=True)
class FormatVersion:
    """One versioned grammar bound to one emitter application."""

    provider: Provider
    package: str
    source_name: str
    parser_version: str
    parse: Callable[[str], ParseResult | None]


def _display_hint(source_name: str) -> str:
    return source_name.strip().casefold()


class ParserRegistry:
    """An immutable registry of format versions with deterministic precedence."""

    def __init__(self, formats: Iterable[FormatVersion] = ()) -> None:
        self._formats = tuple(formats)

    def parse_notification(
        self, *, source: str, source_name: str, text: str
    ) -> ParseResult:
        """Resolve the emitter first, then try its grammars in order."""
        hint = _display_hint(source_name)
        if not source or not hint:
            return ParseRejection(ParseRejectionReason.UNKNOWN_EMITTER)
        emitter_matched = False
        for format_version in self._formats:
            if format_version.package != source:
                continue
            if _display_hint(format_version.source_name) != hint:
                continue
            emitter_matched = True
            result = format_version.parse(text)
            if result is not None:
                return result
        reason = (
            ParseRejectionReason.UNKNOWN_FORMAT
            if emitter_matched
            else ParseRejectionReason.UNKNOWN_EMITTER
        )
        return ParseRejection(reason)
