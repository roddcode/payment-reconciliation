"""Reconciliation contract types: outcomes, reason codes, roles, and run summaries.

These types belong exclusively to the application layer. No vendored
``payment_reconciliation._tieout`` type ever appears here or in any public
reconciliation signature.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Final

from ..domain import (
    FinancialTransaction,
    ObservationId,
    Provider,
    TransactionId,
    ensure_utc,
    require_observation_id,
    require_transaction_id,
)

DEFAULT_INTRADAY_WINDOW: Final = timedelta(minutes=15)
DEFAULT_MAX_GROUP_SIZE: Final = 5
DEFAULT_SEARCH_BUDGET: Final = 50_000


class ReconciliationError(ValueError):
    """A reconciliation contract invariant failed; ``code`` is the whole message."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


class OutcomeOrigin(StrEnum):
    """Which pipeline produced an outcome row."""

    INGESTION = "ingestion"
    RECONCILIATION = "reconciliation"


class OutcomeClass(StrEnum):
    """The four locked reconciliation outcome classes."""

    UNAMBIGUOUS_MATCH = "UNAMBIGUOUS_MATCH"
    AGGREGATE_AMBIGUOUS = "AGGREGATE_AMBIGUOUS"
    UNMATCHED = "UNMATCHED"
    CONTRADICTORY = "CONTRADICTORY"


class ReasonCode(StrEnum):
    """The locked reconciliation reason-code vocabulary (``origin = 'reconciliation'``)."""

    MATCHED_REFERENCE = "MATCHED_REFERENCE"
    AGGREGATE_TOTALS_MATCH = "AGGREGATE_TOTALS_MATCH"
    NO_FINANCIAL_BACKING = "NO_FINANCIAL_BACKING"
    NO_NOTIFICATION = "NO_NOTIFICATION"
    NO_CANDIDATE_IN_WINDOW = "NO_CANDIDATE_IN_WINDOW"
    SCOPE_UNKNOWN = "SCOPE_UNKNOWN"
    SUBSET_EXHAUSTED = "SUBSET_EXHAUSTED"
    CONFLICTING_REFERENCE = "CONFLICTING_REFERENCE"


class MemberRole(StrEnum):
    """How a member participates in a reconciliation outcome."""

    MATCHED = "MATCHED"
    MEMBER = "MEMBER"


REASON_CLASS_MAP: Final[dict[ReasonCode, OutcomeClass]] = {
    ReasonCode.MATCHED_REFERENCE: OutcomeClass.UNAMBIGUOUS_MATCH,
    ReasonCode.AGGREGATE_TOTALS_MATCH: OutcomeClass.AGGREGATE_AMBIGUOUS,
    ReasonCode.NO_FINANCIAL_BACKING: OutcomeClass.UNMATCHED,
    ReasonCode.NO_NOTIFICATION: OutcomeClass.UNMATCHED,
    ReasonCode.NO_CANDIDATE_IN_WINDOW: OutcomeClass.UNMATCHED,
    ReasonCode.SCOPE_UNKNOWN: OutcomeClass.UNMATCHED,
    ReasonCode.SUBSET_EXHAUSTED: OutcomeClass.UNMATCHED,
    ReasonCode.CONFLICTING_REFERENCE: OutcomeClass.CONTRADICTORY,
}

REASON_EXPLANATIONS: Final[dict[ReasonCode, str]] = {
    ReasonCode.MATCHED_REFERENCE: (
        "one observation and one statement row share a unique mutual reference digest "
        "in the same known provider scope with exact amount, currency, and admissible time"
    ),
    ReasonCode.AGGREGATE_TOTALS_MATCH: (
        "cohort forms one complete, balanced member set in one currency; "
        "only permutation inside the set is undetermined, so no pairing is assigned"
    ),
    ReasonCode.NO_FINANCIAL_BACKING: (
        "observation has no corroborating statement row"
    ),
    ReasonCode.NO_NOTIFICATION: (
        "statement row has no corroborating notification observation"
    ),
    ReasonCode.NO_CANDIDATE_IN_WINDOW: (
        "no admissible statement candidate survived scope, currency, and time narrowing"
    ),
    ReasonCode.SCOPE_UNKNOWN: (
        "both sides carry a reference digest but at least one provider scope is unknown, "
        "so reference equality is inadmissible"
    ),
    ReasonCode.SUBSET_EXHAUSTED: (
        "several distinct complete member sets compete or only a partial assignment exists; "
        "no best-effort pairing is guessed"
    ),
    ReasonCode.CONFLICTING_REFERENCE: (
        "the same non-empty scoped reference carries an incompatible amount or currency"
    ),
}


@dataclass(frozen=True, slots=True)
class ScopedTransaction:
    """One financial statement transaction paired with its statement's provider scope."""

    transaction: FinancialTransaction
    provider: Provider | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.transaction, FinancialTransaction):
            raise ReconciliationError("transaction_invalid")
        if self.provider is not None and not isinstance(self.provider, Provider):
            raise ReconciliationError("provider_invalid")


@dataclass(frozen=True, slots=True)
class ReconciliationConfig:
    """Deterministic knobs for one reconciliation run."""

    intraday_window: timedelta = DEFAULT_INTRADAY_WINDOW
    max_group_size: int = DEFAULT_MAX_GROUP_SIZE
    search_budget: int = DEFAULT_SEARCH_BUDGET

    def __post_init__(self) -> None:
        if not isinstance(self.intraday_window, timedelta) or self.intraday_window < timedelta(0):
            raise ReconciliationError("intraday_window_invalid")
        if (
            isinstance(self.max_group_size, bool)
            or not isinstance(self.max_group_size, int)
            or not 1 <= self.max_group_size <= 20
        ):
            raise ReconciliationError("max_group_size_invalid")
        if (
            isinstance(self.search_budget, bool)
            or not isinstance(self.search_budget, int)
            or self.search_budget < 1
        ):
            raise ReconciliationError("search_budget_invalid")


def derive_reconciliation_outcome_id(
    outcome_class: OutcomeClass,
    reason_code: ReasonCode,
    observation_ids: Sequence[ObservationId],
    transaction_ids: Sequence[TransactionId],
) -> str:
    """Deterministic outcome identity, independent of input order."""
    obs_part = ",".join(sorted(observation_ids))
    txn_part = ",".join(sorted(transaction_ids))
    preimage = "\x1f".join(
        ("reconciliation", outcome_class.value, reason_code.value, obs_part, txn_part)
    )
    return "out_" + hashlib.sha256(preimage.encode("ascii")).hexdigest()[:32]


@dataclass(frozen=True, slots=True)
class ReconciliationOutcome:
    """One classified reconciliation outcome with its exact member set and role."""

    outcome_id: str
    outcome_class: OutcomeClass
    reason_code: ReasonCode
    explanation: str
    role: MemberRole
    observation_ids: tuple[ObservationId, ...]
    transaction_ids: tuple[TransactionId, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.outcome_id, str) or not self.outcome_id.startswith("out_"):
            raise ReconciliationError("outcome_id_invalid")
        if not isinstance(self.outcome_class, OutcomeClass):
            raise ReconciliationError("outcome_class_invalid")
        if not isinstance(self.reason_code, ReasonCode):
            raise ReconciliationError("reason_code_invalid")
        expected_class = REASON_CLASS_MAP[self.reason_code]
        if self.outcome_class is not expected_class:
            raise ReconciliationError("outcome_reason_mismatch")
        if not isinstance(self.explanation, str) or not self.explanation:
            raise ReconciliationError("explanation_invalid")
        if not isinstance(self.role, MemberRole):
            raise ReconciliationError("role_invalid")
        if (
            self.role is MemberRole.MATCHED
            and self.outcome_class is not OutcomeClass.UNAMBIGUOUS_MATCH
        ):
            raise ReconciliationError("matched_role_forbidden")
        if self.outcome_class is OutcomeClass.UNAMBIGUOUS_MATCH:
            if (
                self.role is not MemberRole.MATCHED
                or len(self.observation_ids) != 1
                or len(self.transaction_ids) != 1
            ):
                raise ReconciliationError("unambiguous_match_cardinality_invalid")
        if not self.observation_ids and not self.transaction_ids:
            raise ReconciliationError("outcome_empty")
        for observation_id in self.observation_ids:
            require_observation_id(observation_id)
        for transaction_id in self.transaction_ids:
            require_transaction_id(transaction_id)
        if len(set(self.observation_ids)) != len(self.observation_ids):
            raise ReconciliationError("duplicate_observation_member")
        if len(set(self.transaction_ids)) != len(self.transaction_ids):
            raise ReconciliationError("duplicate_transaction_member")

    @property
    def display_label(self) -> str:
        """Directional display label for CLI and dashboard views."""
        if (
            self.outcome_class is OutcomeClass.UNMATCHED
            and self.observation_ids
            and not self.transaction_ids
        ):
            return "UNCORROBORATED"
        return self.outcome_class.value


@dataclass(frozen=True, slots=True)
class ReconciliationRunResult:
    """Summary of one deterministic reconciliation run (zero LLM inferences)."""

    outcomes: tuple[ReconciliationOutcome, ...]
    examined_observations: int
    examined_transactions: int
    executed_at: datetime
    unchecked_crossing_outcomes: int = 0
    """Earlier outcomes a scoped run kept because they cross its filter."""
    llm_inferences: int = 0
    inference_cost_usd: str = "$0.00"

    def __post_init__(self) -> None:
        object.__setattr__(self, "executed_at", ensure_utc(self.executed_at))
        if self.llm_inferences != 0 or self.inference_cost_usd != "$0.00":
            raise ReconciliationError("llm_runtime_forbidden")

    def counts_by_class(self) -> dict[OutcomeClass, int]:
        counts = {outcome_class: 0 for outcome_class in OutcomeClass}
        for outcome in self.outcomes:
            counts[outcome.outcome_class] += 1
        return counts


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
]
