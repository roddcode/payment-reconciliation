"""Domain errors.

A rejection message is a fixed identifier. The offending input is never part of
it, so no notification text, payer label, reference, or security code can leak
into an exception, a log line, or an API response by accident.
"""

from __future__ import annotations


class DomainError(ValueError):
    """A value failed domain policy; ``code`` is the whole message."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)
