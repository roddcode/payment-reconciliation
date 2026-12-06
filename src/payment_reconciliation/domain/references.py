"""Hash-only payment references, normalized identically on both channels.

A reference is normalized before it is hashed: surrounding whitespace is
trimmed, internal whitespace runs collapse to a single space, and the result is
uppercased. A missing, empty, or whitespace-only reference is ``None`` and is
never hashed, so the digest of an empty string can never join two rows.
"""

from __future__ import annotations

import hashlib
import re
from typing import NewType

from .errors import DomainError

ReferenceDigest = NewType("ReferenceDigest", str)

# Lowercase hex only, exactly 64 characters; a NUL cannot appear in this set.
_DIGEST = re.compile(r"[0-9a-f]{64}")


def hash_reference(raw: str | None) -> ReferenceDigest | None:
    """Normalize and hash one reference, or return ``None`` for a blank one."""
    if raw is None:
        return None
    normalized = " ".join(raw.split()).upper()
    if not normalized:
        return None
    return ReferenceDigest(hashlib.sha256(normalized.encode("utf-8")).hexdigest())


def require_reference_digest(value: ReferenceDigest | None) -> ReferenceDigest | None:
    """Reject anything that is not a stored digest, so clear text cannot enter."""
    if value is not None and (
        not isinstance(value, str) or _DIGEST.fullmatch(value) is None
    ):
        raise DomainError("reference_digest_invalid")
    return value
