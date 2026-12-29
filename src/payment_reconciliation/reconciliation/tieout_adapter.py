"""Internal adapter over the vendored ``payment_reconciliation._tieout`` engine.

This is the ONLY module in ``payment_reconciliation.reconciliation`` allowed to
import ``payment_reconciliation._tieout``. It converts application evidence
models into ``_tieout.Record`` / ``_tieout.Source`` / ``_tieout.Rule`` values,
invokes ``_tieout.reconcile``, and projects the result back into pure
application-owned dataclasses.

Key boundaries enforced here:
- Explicit real date projection: ``observed_on`` for observations and
  ``booked_on`` for transactions; a ``datetime`` is rejected before the engine
  call so instants stay application-owned.
- Exact integer minor-unit arithmetic with zero tolerance and no currency
  conversion.
- Engine output is arithmetic, never financial proof: this adapter reports
  structural findings back to ``engine.py``, which applies the locked policy.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from typing import Final

from .._tieout import BreakReason, Record, Result, Rule, RuleKind, Source, reconcile
from .._tieout.spec import AmountCondition, DateCondition, GroupSpec, ReferenceCondition
from ..domain import (
    FinancialTransaction,
    NotificationObservation,
    ObservationId,
    TransactionId,
)
from .models import ReconciliationError

_OBS_SOURCE: Final = "observations"
_TXN_SOURCE: Final = "transactions"


class GroupArithmeticStatus(StrEnum):
    """Pure arithmetic verdict for a single-currency cohort without references."""

    SINGLE_BALANCED_SET = "single_balanced_set"
    """Every member is covered by one complete, balanced member set (1:1 / 1:N / N:1)."""

    EXHAUSTED_OR_COMPETING = "exhausted_or_competing"
    """Competing complete member sets, a partial assignment, or search budget hit."""

    NO_GROUP_MATCH = "no_group_match"
    """No 1:1, 1:N, or N:1 subset arithmetic connects the two sides."""


@dataclass(frozen=True, slots=True)
class ReferenceMatchCandidate:
    """One unique 1:1 exact-reference pair reported by ``_tieout``."""

    observation_id: ObservationId
    transaction_id: TransactionId


def _require_calendar_date_only(value: date) -> date:
    """Reject ``datetime`` instances before projecting onto ``_tieout.Record``."""
    if isinstance(value, datetime) or not isinstance(value, date):
        raise ReconciliationError("calendar_date_required")
    return value


def _observation_to_record(observation: NotificationObservation) -> Record:
    attributes: dict[str, str] = {}
    if observation.reference_sha256 is not None:
        attributes["reference"] = observation.reference_sha256
    return Record(
        id=observation.observation_id,
        source=_OBS_SOURCE,
        amount=observation.money.amount_minor,
        currency=observation.money.currency,
        value_date=_require_calendar_date_only(observation.observed_on),
        attributes=attributes,
    )


def _transaction_to_record(transaction: FinancialTransaction) -> Record:
    attributes: dict[str, str] = {}
    if transaction.reference_sha256 is not None:
        attributes["reference"] = transaction.reference_sha256
    return Record(
        id=transaction.transaction_id,
        source=_TXN_SOURCE,
        amount=transaction.money.amount_minor,
        currency=transaction.money.currency,
        value_date=_require_calendar_date_only(transaction.booked_on),
        attributes=attributes,
    )


def _date_window_for_cohort(
    observations: Sequence[NotificationObservation],
    transactions: Sequence[FinancialTransaction],
) -> DateCondition:
    """Span covering all already-narrowed calendar dates in one cohort."""
    dates = [
        _require_calendar_date_only(obs.observed_on) for obs in observations
    ] + [
        _require_calendar_date_only(txn.booked_on) for txn in transactions
    ]
    span_days = (max(dates) - min(dates)).days
    return DateCondition(min_days=-span_days, max_days=span_days, field="value_date")


def find_unique_reference_matches(
    observations: Sequence[NotificationObservation],
    transactions: Sequence[FinancialTransaction],
) -> tuple[ReferenceMatchCandidate, ...]:
    """Use ``_tieout.reconcile`` for exact 1:1 matching on non-empty reference digests.

    Only references that appear exactly once on each side enter the engine:
    ``_tieout`` breaks ties between repeated references by date proximity, and
    proximity is not evidence.
    """
    obs_references = Counter(obs.reference_sha256 for obs in observations)
    txn_references = Counter(txn.reference_sha256 for txn in transactions)
    unique = {
        reference
        for reference, count in obs_references.items()
        if reference is not None and count == 1 and txn_references[reference] == 1
    }
    ref_observations = [obs for obs in observations if obs.reference_sha256 in unique]
    ref_transactions = [txn for txn in transactions if txn.reference_sha256 in unique]
    if not ref_observations or not ref_transactions:
        return ()

    sources = (
        Source.from_records(_OBS_SOURCE, (_observation_to_record(o) for o in ref_observations)),
        Source.from_records(_TXN_SOURCE, (_transaction_to_record(t) for t in ref_transactions)),
    )
    rule = Rule(
        id="exact-reference-1to1",
        left=_OBS_SOURCE,
        right=_TXN_SOURCE,
        kind=RuleKind.ONE_TO_ONE,
        amount=AmountCondition(tolerance=0, sign="same"),
        date=_date_window_for_cohort(ref_observations, ref_transactions),
        references=(
            ReferenceCondition(
                left="reference",
                right="reference",
                op="equals",
                min_length=1,
            ),
        ),
    )
    result = reconcile(sources, (rule,))
    obs_lookup: dict[str, ObservationId] = {
        str(obs.observation_id): obs.observation_id for obs in ref_observations
    }
    txn_lookup: dict[str, TransactionId] = {
        str(txn.transaction_id): txn.transaction_id for txn in ref_transactions
    }
    candidates = [
        ReferenceMatchCandidate(
            observation_id=obs_lookup[match.left_ids[0]],
            transaction_id=txn_lookup[match.right_ids[0]],
        )
        for match in result.matches
        if len(match.left_ids) == 1 and len(match.right_ids) == 1
    ]
    candidates.sort(key=lambda item: (item.observation_id, item.transaction_id))
    return tuple(candidates)


def _run_rule(
    sources: tuple[Source, Source],
    rule: Rule,
) -> Result:
    return reconcile(sources, (rule,))


def evaluate_group_arithmetic(
    observations: Sequence[NotificationObservation],
    transactions: Sequence[FinancialTransaction],
    *,
    max_group_size: int,
    search_budget: int,
) -> GroupArithmeticStatus:
    """Evaluate 1:1, 1:N, and N:1 exact-sum arithmetic via ``_tieout.reconcile``.

    Preconditions: ``observations`` and ``transactions`` are both non-empty and
    already partitioned into a single currency and time-connected cohort.
    """
    if not observations or not transactions:
        return GroupArithmeticStatus.NO_GROUP_MATCH

    currencies = {obs.money.currency for obs in observations} | {
        txn.money.currency for txn in transactions
    }
    if len(currencies) != 1:
        raise ReconciliationError("mixed_currency_in_group_arithmetic")

    sources = (
        Source.from_records(_OBS_SOURCE, (_observation_to_record(o) for o in observations)),
        Source.from_records(_TXN_SOURCE, (_transaction_to_record(t) for t in transactions)),
    )
    date_cond = _date_window_for_cohort(observations, transactions)
    exact_amount = AmountCondition(tolerance=0, sign="same")
    group_spec = GroupSpec(max_size=max_group_size, search_budget=search_budget)

    obs_count = len(observations)
    txn_count = len(transactions)

    # 1x1 without distinguishing reference (e.g. S6).
    if obs_count == 1 and txn_count == 1:
        one_to_one = _run_rule(
            sources,
            Rule(
                id="group-1to1",
                left=_OBS_SOURCE,
                right=_TXN_SOURCE,
                kind=RuleKind.ONE_TO_ONE,
                amount=exact_amount,
                date=date_cond,
            ),
        )
        if len(one_to_one.matches) == 1 and not one_to_one.breaks:
            return GroupArithmeticStatus.SINGLE_BALANCED_SET
        return GroupArithmeticStatus.NO_GROUP_MATCH

    # 1:N (e.g. S1)
    if obs_count == 1 and txn_count >= 2:
        res = _run_rule(
            sources,
            Rule(
                id="group-1toN",
                left=_OBS_SOURCE,
                right=_TXN_SOURCE,
                kind=RuleKind.ONE_TO_MANY,
                amount=exact_amount,
                date=date_cond,
                group=group_spec,
            ),
        )
        return _classify_single_direction(res)

    # N:1 (e.g. S2)
    if obs_count >= 2 and txn_count == 1:
        res = _run_rule(
            sources,
            Rule(
                id="group-Nto1",
                left=_OBS_SOURCE,
                right=_TXN_SOURCE,
                kind=RuleKind.MANY_TO_ONE,
                amount=exact_amount,
                date=date_cond,
                group=group_spec,
            ),
        )
        return _classify_single_direction(res)

    # M:N (both sides >= 2): run 1:1, 1:N, and N:1 independently so one rule
    # cannot greedily pre-empt a competing grouping (e.g. S3 vs S8).
    res_1to1 = _run_rule(
        sources,
        Rule(
            id="group-1to1",
            left=_OBS_SOURCE,
            right=_TXN_SOURCE,
            kind=RuleKind.ONE_TO_ONE,
            amount=exact_amount,
            date=date_cond,
        ),
    )
    res_1to_n = _run_rule(
        sources,
        Rule(
            id="group-1toN",
            left=_OBS_SOURCE,
            right=_TXN_SOURCE,
            kind=RuleKind.ONE_TO_MANY,
            amount=exact_amount,
            date=date_cond,
            group=group_spec,
        ),
    )
    res_n_to_1 = _run_rule(
        sources,
        Rule(
            id="group-Nto1",
            left=_OBS_SOURCE,
            right=_TXN_SOURCE,
            kind=RuleKind.MANY_TO_ONE,
            amount=exact_amount,
            date=date_cond,
            group=group_spec,
        ),
    )

    obs_amounts = Counter(obs.money.amount_minor for obs in observations)
    txn_amounts = Counter(txn.money.amount_minor for txn in transactions)

    # S3 and general identical-multiset 1:1 permutations:
    # every record is either matched or AMBIGUOUS under 1:1 (zero UNMATCHED),
    # both sides have the exact same amount multiset, so the only freedom is
    # permutation inside one complete balanced member set, unless an amount is
    # also the sum of smaller ones: then a different grouping balances as well.
    if obs_amounts == txn_amounts and all(
        item.reason is BreakReason.AMBIGUOUS for item in res_1to1.breaks
    ):
        if _some_amount_is_a_sum_of_smaller_ones(observations, transactions, group_spec):
            return GroupArithmeticStatus.EXHAUSTED_OR_COMPETING
        return GroupArithmeticStatus.SINGLE_BALANCED_SET

    # Clean complete decomposition in one grouping direction (zero breaks, zero
    # competing groupings in the other direction).
    complete_1to_n = bool(res_1to_n.matches) and not res_1to_n.breaks
    complete_n_to_1 = bool(res_n_to_1.matches) and not res_n_to_1.breaks
    if complete_1to_n ^ complete_n_to_1:
        return GroupArithmeticStatus.SINGLE_BALANCED_SET
    if complete_1to_n and complete_n_to_1:
        # Both directions completely cover all records with distinct decompositions.
        return GroupArithmeticStatus.EXHAUSTED_OR_COMPETING

    # Check if any direction found a partial match, ambiguity, or hit search budget.
    for res in (res_1to1, res_1to_n, res_n_to_1):
        if res.matches:
            return GroupArithmeticStatus.EXHAUSTED_OR_COMPETING
        if any(
            item.reason in (BreakReason.AMBIGUOUS, BreakReason.SEARCH_LIMIT)
            for item in res.breaks
        ):
            return GroupArithmeticStatus.EXHAUSTED_OR_COMPETING

    return GroupArithmeticStatus.NO_GROUP_MATCH


def _some_amount_is_a_sum_of_smaller_ones(
    observations: Sequence[NotificationObservation],
    transactions: Sequence[FinancialTransaction],
    group_spec: GroupSpec,
) -> bool:
    """True when 1:N arithmetic fits, or when the search budget cannot rule it out."""
    one_per_amount = {obs.money.amount_minor: obs for obs in observations}
    for amount, observation in one_per_amount.items():
        smaller = [txn for txn in transactions if txn.money.amount_minor < amount]
        if len(smaller) < 2:
            continue
        result = _run_rule(
            (
                Source.from_records(_OBS_SOURCE, (_observation_to_record(observation),)),
                Source.from_records(_TXN_SOURCE, (_transaction_to_record(t) for t in smaller)),
            ),
            Rule(
                id="competing-1toN",
                left=_OBS_SOURCE,
                right=_TXN_SOURCE,
                kind=RuleKind.ONE_TO_MANY,
                amount=AmountCondition(tolerance=0, sign="same"),
                date=_date_window_for_cohort((observation,), smaller),
                group=group_spec,
            ),
        )
        if _classify_single_direction(result) is not GroupArithmeticStatus.NO_GROUP_MATCH:
            return True
    return False


def _classify_single_direction(result: Result) -> GroupArithmeticStatus:
    if result.matches and not result.breaks:
        return GroupArithmeticStatus.SINGLE_BALANCED_SET
    if result.matches or any(
        item.reason in (BreakReason.AMBIGUOUS, BreakReason.SEARCH_LIMIT)
        for item in result.breaks
    ):
        return GroupArithmeticStatus.EXHAUSTED_OR_COMPETING
    return GroupArithmeticStatus.NO_GROUP_MATCH


__all__ = [
    "GroupArithmeticStatus",
    "ReferenceMatchCandidate",
    "evaluate_group_arithmetic",
    "find_unique_reference_matches",
]
