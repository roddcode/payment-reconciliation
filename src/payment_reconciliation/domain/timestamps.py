"""UTC instants and the separate reported calendar date.

Instants and calendar dates stay apart. An instant is stored as UTC ISO-8601 and
is normalized to UTC on the way in. ``observed_on`` and ``booked_on`` are real
calendar dates taken from the source exactly as reported; they are never derived
by converting an instant, so a late local payment keeps its local date. A
missing provider instant stays ``None`` and is never filled from a clock.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timezone

from .errors import DomainError

_UTC_INSTANT = re.compile(
    r"(?P<date>[0-9]{4}-[0-9]{2}-[0-9]{2})"
    r"T(?P<clock>[0-9]{2}:[0-9]{2}:[0-9]{2})(?:\.(?P<fraction>[0-9]{1,6}))?Z"
)


def _require_shape(value: str) -> re.Match[str]:
    if not isinstance(value, str):
        raise DomainError("timestamp_format")
    match = _UTC_INSTANT.fullmatch(value)
    if match is None:
        raise DomainError("timestamp_format")
    return match


def parse_utc(value: str) -> datetime:
    """Parse the documented ``YYYY-MM-DDTHH:MM:SS[.ffffff]Z`` instant."""
    _require_shape(value)
    try:
        moment = datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError:
        raise DomainError("timestamp_format") from None
    return moment.astimezone(timezone.utc)


def ensure_utc(value: datetime) -> datetime:
    """Normalize an aware datetime to UTC; a naive datetime is rejected."""
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise DomainError("timestamp_not_aware")
    return value.astimezone(timezone.utc)


def format_utc(value: datetime) -> str:
    """Render a normalized instant; microseconds appear only when non-zero."""
    moment = ensure_utc(value)
    stamp = moment.strftime("%Y-%m-%dT%H:%M:%S")
    if moment.microsecond:
        stamp = f"{stamp}.{moment.microsecond:06d}"
    return f"{stamp}Z"


def reported_calendar_date(value: str) -> date:
    """Keep the date component of the reported value; never convert it."""
    match = _require_shape(value)
    try:
        return date.fromisoformat(match.group("date"))
    except ValueError:
        raise DomainError("date_invalid") from None


def require_calendar_date(value: date) -> date:
    """Accept a real ``date``; a ``datetime`` is not a calendar date here."""
    if isinstance(value, datetime) or not isinstance(value, date):
        raise DomainError("date_invalid")
    return value
