"""Deterministic payment reconciliation over stored evidence.

All matching arithmetic is delegated to the vendored engine behind the private
``tieout_adapter`` boundary; no ``payment_reconciliation._tieout`` type is
re-exported here.
"""

from __future__ import annotations

from .engine import is_time_compatible, reconcile_database, reconcile_evidence
from .models import (
    DEFAULT_INTRADAY_WINDOW,
    DEFAULT_MAX_GROUP_SIZE,
    DEFAULT_SEARCH_BUDGET,
    REASON_CLASS_MAP,
    REASON_EXPLANATIONS,
    MemberRole,
    OutcomeClass,
    OutcomeOrigin,
    ReasonCode,
    ReconciliationConfig,
    ReconciliationError,
    ReconciliationOutcome,
    ReconciliationRunResult,
    ScopedTransaction,
    derive_reconciliation_outcome_id,
)

__all__ = [
    "DEFAULT_INTRADAY_WINDOW",
    "DEFAULT_MAX_GROUP_SIZE",
    "DEFAULT_SEARCH_BUDGET",
    "REASON_CLASS_MAP",
    "REASON_EXPLANATIONS",
    "MemberRole",
    "OutcomeClass",
    "OutcomeOrigin",
    "ReasonCode",
    "ReconciliationConfig",
    "ReconciliationError",
    "ReconciliationOutcome",
    "ReconciliationRunResult",
    "ScopedTransaction",
    "derive_reconciliation_outcome_id",
    "is_time_compatible",
    "reconcile_database",
    "reconcile_evidence",
]
