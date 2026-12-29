"""Six-phase deterministic reconciliation engine and atomic SQLite runner.

Phases (locked by ``docs/SPEC.md`` §8.1):
1. Cohort construction by provider scope and time compatibility (no amount or
   currency pre-filtering). Unknown-scope shared references are isolated first
   as ``SCOPE_UNKNOWN``.
2. Reference conflict detection (``CONFLICTING_REFERENCE``) before currency
   partitioning.
3. Currency partitioning (currencies never mix).
4. 1:1 settlement by unique mutual shared reference (``UNAMBIGUOUS_MATCH`` /
   ``MATCHED_REFERENCE``) via ``tieout_adapter``.
5. Group arithmetic (1:1, 1:N, N:1) via ``tieout_adapter``:
   ``AGGREGATE_AMBIGUOUS`` (``AGGREGATE_TOTALS_MATCH``) or ``UNMATCHED``
   (``SUBSET_EXHAUSTED``).
6. Unmatched classification (``NO_FINANCIAL_BACKING``, ``NO_NOTIFICATION``,
   ``NO_CANDIDATE_IN_WINDOW``).

This module never imports ``payment_reconciliation._tieout`` directly; all
matching arithmetic passes through ``tieout_adapter``.
"""

from __future__ import annotations

from collections import Counter, defaultdict, deque
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

from ..domain import (
    FinancialTransaction,
    NotificationObservation,
    ObservationId,
    ReferenceDigest,
    Provider,
    TransactionId,
    ensure_utc,
)
from ..storage import (
    Database,
    ReconciliationOutcomeWrite,
    read_observations_from_connection,
    read_scoped_transactions_from_connection,
    replace_reconciliation_outcomes_in_connection,
)
from ..storage.database import read_outcomes_from_connection
from .models import (
    REASON_CLASS_MAP,
    REASON_EXPLANATIONS,
    MemberRole,
    ReasonCode,
    ReconciliationConfig,
    ReconciliationOutcome,
    ReconciliationRunResult,
    ScopedTransaction,
    derive_reconciliation_outcome_id,
)
from .tieout_adapter import (
    GroupArithmeticStatus,
    evaluate_group_arithmetic,
    find_unique_reference_matches,
)


def is_time_compatible(
    observation: NotificationObservation,
    transaction: FinancialTransaction,
    intraday_window: timedelta,
) -> bool:
    """Apply the locked two-mode temporal narrowing rule (SPEC §4).

    Intraday mode when both ``observed_at`` and ``source_timestamp`` exist;
    otherwise exact calendar-date fallback (``observed_on == booked_on``).
    Time only narrows candidates; it never settles ambiguity or creates a conflict.
    """
    if transaction.source_timestamp is not None:
        return abs(observation.observed_at - transaction.source_timestamp) <= intraday_window
    return observation.observed_on == transaction.booked_on


def _make_outcome(
    reason_code: ReasonCode,
    *,
    role: MemberRole,
    observation_ids: Sequence[ObservationId] = (),
    transaction_ids: Sequence[TransactionId] = (),
) -> ReconciliationOutcome:
    outcome_class = REASON_CLASS_MAP[reason_code]
    sorted_obs = tuple(sorted(observation_ids))
    sorted_txns = tuple(sorted(transaction_ids))
    return ReconciliationOutcome(
        outcome_id=derive_reconciliation_outcome_id(
            outcome_class, reason_code, sorted_obs, sorted_txns
        ),
        outcome_class=outcome_class,
        reason_code=reason_code,
        explanation=REASON_EXPLANATIONS[reason_code],
        role=role,
        observation_ids=sorted_obs,
        transaction_ids=sorted_txns,
    )


def _bipartite_components(
    observations: Sequence[NotificationObservation],
    transactions: Sequence[FinancialTransaction],
    intraday_window: timedelta,
) -> list[tuple[list[NotificationObservation], list[FinancialTransaction]]]:
    """Partition observations and transactions into time-compatible connected components."""
    obs_count = len(observations)
    txn_count = len(transactions)
    adj_obs: list[list[int]] = [[] for _ in range(obs_count)]
    adj_txn: list[list[int]] = [[] for _ in range(txn_count)]

    for oi, obs in enumerate(observations):
        for ti, txn in enumerate(transactions):
            if is_time_compatible(obs, txn, intraday_window):
                adj_obs[oi].append(ti)
                adj_txn[ti].append(oi)

    visited_obs = [False] * obs_count
    visited_txn = [False] * txn_count
    components: list[tuple[list[NotificationObservation], list[FinancialTransaction]]] = []

    for start_oi in range(obs_count):
        if visited_obs[start_oi]:
            continue
        comp_obs: list[NotificationObservation] = []
        comp_txn: list[FinancialTransaction] = []
        queue: deque[tuple[str, int]] = deque([("o", start_oi)])
        visited_obs[start_oi] = True
        while queue:
            kind, idx = queue.popleft()
            if kind == "o":
                comp_obs.append(observations[idx])
                for ti in adj_obs[idx]:
                    if not visited_txn[ti]:
                        visited_txn[ti] = True
                        queue.append(("t", ti))
            else:
                comp_txn.append(transactions[idx])
                for oi in adj_txn[idx]:
                    if not visited_obs[oi]:
                        visited_obs[oi] = True
                        queue.append(("o", oi))
        components.append((comp_obs, comp_txn))

    for ti in range(txn_count):
        if not visited_txn[ti]:
            components.append(([], [transactions[ti]]))

    return components


def _cohorts_with_repeated_references(
    observations: Sequence[NotificationObservation],
    transactions: Sequence[FinancialTransaction],
    consumed: set[ObservationId],
    intraday_window: timedelta,
) -> list[
    tuple[list[NotificationObservation], list[FinancialTransaction], set[ReferenceDigest | None]]
]:
    """Cohorts of the remaining evidence, with the references repeated around them.

    Repetitions are counted before the consumed observations leave: removing them
    can hide a second copy or split the cohort, and neither makes a reference unique.
    """
    cohorts = []
    for all_obs, all_txns in _bipartite_components(observations, transactions, intraday_window):
        repeated = {
            reference
            for side in (all_obs, all_txns)
            for reference, count in Counter(item.reference_sha256 for item in side).items()
            if count > 1
        }
        remaining = [obs for obs in all_obs if obs.observation_id not in consumed]
        for comp_obs, comp_txns in _bipartite_components(remaining, all_txns, intraday_window):
            cohorts.append((comp_obs, comp_txns, repeated))
    return cohorts


def _extract_unknown_scope_references(
    observations: Sequence[NotificationObservation],
    unknown_txns: Sequence[FinancialTransaction],
    intraday_window: timedelta,
) -> tuple[
    list[ReconciliationOutcome],
    set[ObservationId],
    set[TransactionId],
]:
    """Isolate time-compatible shared references whose statement provider scope is unknown."""
    obs_by_ref: dict[str, list[NotificationObservation]] = defaultdict(list)
    for obs in observations:
        if obs.reference_sha256 is not None:
            obs_by_ref[obs.reference_sha256].append(obs)

    txns_by_ref: dict[str, list[FinancialTransaction]] = defaultdict(list)
    for txn in unknown_txns:
        if txn.reference_sha256 is not None:
            txns_by_ref[txn.reference_sha256].append(txn)

    outcomes: list[ReconciliationOutcome] = []
    consumed_obs: set[ObservationId] = set()
    consumed_txns: set[TransactionId] = set()

    for ref in sorted(obs_by_ref.keys() & txns_by_ref.keys()):
        for comp_obs, comp_txns in _bipartite_components(
            obs_by_ref[ref], txns_by_ref[ref], intraday_window
        ):
            if comp_obs and comp_txns:
                outcomes.append(
                    _make_outcome(
                        ReasonCode.SCOPE_UNKNOWN,
                        role=MemberRole.MEMBER,
                        observation_ids=[o.observation_id for o in comp_obs],
                        transaction_ids=[t.transaction_id for t in comp_txns],
                    )
                )
                consumed_obs.update(o.observation_id for o in comp_obs)
                consumed_txns.update(t.transaction_id for t in comp_txns)

    return outcomes, consumed_obs, consumed_txns


def _observation_narrowed_out_on_same_day(
    observation: NotificationObservation,
    all_unsettled_txns: Sequence[ScopedTransaction],
    intraday_window: timedelta,
) -> bool:
    """True if a same-day unsettled transaction was narrowed away by scope, time, or currency."""
    for scoped in all_unsettled_txns:
        txn = scoped.transaction
        if txn.booked_on != observation.observed_on:
            continue
        if scoped.provider is not None and scoped.provider is not observation.provider:
            return True
        if txn.money.currency != observation.money.currency:
            return True
        if not is_time_compatible(observation, txn, intraday_window):
            return True
    return False


def reconcile_evidence(
    observations: Sequence[NotificationObservation],
    transactions: Sequence[ScopedTransaction],
    *,
    config: ReconciliationConfig | None = None,
    executed_at: datetime | None = None,
) -> ReconciliationRunResult:
    """Classify observations and scoped statement transactions deterministically."""
    cfg = config or ReconciliationConfig()
    run_time = ensure_utc(executed_at or datetime.now(UTC))

    # Deterministic input ordering so results never depend on caller order.
    ordered_obs = sorted(observations, key=lambda o: o.observation_id)
    ordered_txns = sorted(transactions, key=lambda st: st.transaction.transaction_id)

    outcomes: list[ReconciliationOutcome] = []

    # Phase 0: unknown provider scope with shared non-empty reference -> SCOPE_UNKNOWN.
    unknown_scoped = [st for st in ordered_txns if st.provider is None]
    scope_outcomes, consumed_obs_ids, consumed_txn_ids = _extract_unknown_scope_references(
        ordered_obs,
        [st.transaction for st in unknown_scoped],
        cfg.intraday_window,
    )
    outcomes.extend(scope_outcomes)

    # Remaining unknown-scope transactions have no admissible provider scope.
    for st in unknown_scoped:
        if st.transaction.transaction_id not in consumed_txn_ids:
            outcomes.append(
                _make_outcome(
                    ReasonCode.NO_NOTIFICATION,
                    role=MemberRole.MEMBER,
                    transaction_ids=(st.transaction.transaction_id,),
                )
            )
            consumed_txn_ids.add(st.transaction.transaction_id)

    # Group remaining evidence by known Provider.
    obs_by_provider: dict[Provider, list[NotificationObservation]] = defaultdict(list)
    for obs in ordered_obs:
        obs_by_provider[obs.provider].append(obs)

    txns_by_provider: dict[Provider, list[FinancialTransaction]] = defaultdict(list)
    for st in ordered_txns:
        if st.provider is not None and st.transaction.transaction_id not in consumed_txn_ids:
            txns_by_provider[st.provider].append(st.transaction)

    all_providers = sorted(
        obs_by_provider.keys() | txns_by_provider.keys(), key=lambda p: p.value
    )
    # Track unsettled observations for final NO_FINANCIAL_BACKING vs NO_CANDIDATE_IN_WINDOW
    # decision once we know which transactions were settled.
    deferred_unmatched_obs: list[tuple[NotificationObservation, bool]] = []
    settled_txn_ids: set[TransactionId] = set()

    for provider in all_providers:
        # Phase 1: Cohorts by time compatibility only (no amount/currency filter).
        cohorts = _cohorts_with_repeated_references(
            obs_by_provider.get(provider, ()),
            txns_by_provider.get(provider, ()),
            consumed_obs_ids,
            cfg.intraday_window,
        )
        for cohort_obs, cohort_txns, repeated_references in cohorts:
            if not cohort_txns:
                for obs in cohort_obs:
                    deferred_unmatched_obs.append((obs, False))
                continue
            if not cohort_obs:
                for txn in cohort_txns:
                    outcomes.append(
                        _make_outcome(
                            ReasonCode.NO_NOTIFICATION,
                            role=MemberRole.MEMBER,
                            transaction_ids=(txn.transaction_id,),
                        )
                    )
                continue

            # Phase 2: Reference conflicts BEFORE currency partitioning.
            obs_by_ref: dict[str, list[NotificationObservation]] = defaultdict(list)
            for obs in cohort_obs:
                if obs.reference_sha256 is not None:
                    obs_by_ref[obs.reference_sha256].append(obs)
            txns_by_ref: dict[str, list[FinancialTransaction]] = defaultdict(list)
            for txn in cohort_txns:
                if txn.reference_sha256 is not None:
                    txns_by_ref[txn.reference_sha256].append(txn)

            conflicted_obs: set[ObservationId] = set()
            conflicted_txns: set[TransactionId] = set()
            for ref in sorted(obs_by_ref.keys() & txns_by_ref.keys()):
                ref_obs = obs_by_ref[ref]
                ref_txns = txns_by_ref[ref]
                if not any(
                    is_time_compatible(o, t, cfg.intraday_window)
                    for o in ref_obs
                    for t in ref_txns
                ):
                    continue
                money_keys = {
                    (o.money.amount_minor, o.money.currency) for o in ref_obs
                } | {
                    (t.money.amount_minor, t.money.currency) for t in ref_txns
                }
                if len(money_keys) > 1:
                    outcomes.append(
                        _make_outcome(
                            ReasonCode.CONFLICTING_REFERENCE,
                            role=MemberRole.MEMBER,
                            observation_ids=[o.observation_id for o in ref_obs],
                            transaction_ids=[t.transaction_id for t in ref_txns],
                        )
                    )
                    conflicted_obs.update(o.observation_id for o in ref_obs)
                    conflicted_txns.update(t.transaction_id for t in ref_txns)

            rem_cohort_obs = [o for o in cohort_obs if o.observation_id not in conflicted_obs]
            rem_cohort_txns = [t for t in cohort_txns if t.transaction_id not in conflicted_txns]

            # Phase 3: Currency partitioning (currencies never mix).
            obs_by_curr: dict[str, list[NotificationObservation]] = defaultdict(list)
            for obs in rem_cohort_obs:
                obs_by_curr[obs.money.currency].append(obs)
            txns_by_curr: dict[str, list[FinancialTransaction]] = defaultdict(list)
            for txn in rem_cohort_txns:
                txns_by_curr[txn.money.currency].append(txn)

            cohort_txn_currencies = set(txns_by_curr.keys())
            for currency in sorted(obs_by_curr.keys() | txns_by_curr.keys()):
                part_obs = obs_by_curr.get(currency, [])
                part_txns = txns_by_curr.get(currency, [])

                if not part_txns:
                    has_other_currency_txn = bool(cohort_txn_currencies - {currency})
                    for obs in part_obs:
                        deferred_unmatched_obs.append((obs, has_other_currency_txn))
                    continue
                if not part_obs:
                    for txn in part_txns:
                        outcomes.append(
                            _make_outcome(
                                ReasonCode.NO_NOTIFICATION,
                                role=MemberRole.MEMBER,
                                transaction_ids=(txn.transaction_id,),
                            )
                        )
                    continue

                # Phase 4: 1:1 settlement by unique mutual shared reference.
                obs_map = {o.observation_id: o for o in part_obs}
                txn_map = {t.transaction_id: t for t in part_txns}
                ref_matches = find_unique_reference_matches(
                    part_obs, part_txns, repeated_references
                )
                matched_obs_ids: set[ObservationId] = set()
                matched_txn_ids: set[TransactionId] = set()
                for candidate in ref_matches:
                    obs = obs_map[candidate.observation_id]
                    txn = txn_map[candidate.transaction_id]
                    if not is_time_compatible(obs, txn, cfg.intraday_window):
                        continue
                    outcomes.append(
                        _make_outcome(
                            ReasonCode.MATCHED_REFERENCE,
                            role=MemberRole.MATCHED,
                            observation_ids=(obs.observation_id,),
                            transaction_ids=(txn.transaction_id,),
                        )
                    )
                    matched_obs_ids.add(obs.observation_id)
                    matched_txn_ids.add(txn.transaction_id)
                    settled_txn_ids.add(txn.transaction_id)

                rem_obs = [o for o in part_obs if o.observation_id not in matched_obs_ids]
                rem_txns = [t for t in part_txns if t.transaction_id not in matched_txn_ids]

                if not rem_obs and not rem_txns:
                    continue

                # Phase 5: Group arithmetic over each remaining time-connected sub-component.
                for sub_obs, sub_txns in _bipartite_components(
                    rem_obs, rem_txns, cfg.intraday_window
                ):
                    if not sub_txns:
                        for obs in sub_obs:
                            deferred_unmatched_obs.append((obs, False))
                        continue
                    if not sub_obs:
                        for txn in sub_txns:
                            outcomes.append(
                                _make_outcome(
                                    ReasonCode.NO_NOTIFICATION,
                                    role=MemberRole.MEMBER,
                                    transaction_ids=(txn.transaction_id,),
                                )
                            )
                        continue

                    status = evaluate_group_arithmetic(
                        sub_obs,
                        sub_txns,
                        max_group_size=cfg.max_group_size,
                        search_budget=cfg.search_budget,
                    )
                    if status is GroupArithmeticStatus.SINGLE_BALANCED_SET:
                        outcomes.append(
                            _make_outcome(
                                ReasonCode.AGGREGATE_TOTALS_MATCH,
                                role=MemberRole.MEMBER,
                                observation_ids=[o.observation_id for o in sub_obs],
                                transaction_ids=[t.transaction_id for t in sub_txns],
                            )
                        )
                    elif status is GroupArithmeticStatus.EXHAUSTED_OR_COMPETING:
                        outcomes.append(
                            _make_outcome(
                                ReasonCode.SUBSET_EXHAUSTED,
                                role=MemberRole.MEMBER,
                                observation_ids=[o.observation_id for o in sub_obs],
                                transaction_ids=[t.transaction_id for t in sub_txns],
                            )
                        )
                    else:
                        for obs in sub_obs:
                            deferred_unmatched_obs.append((obs, False))
                        for txn in sub_txns:
                            outcomes.append(
                                _make_outcome(
                                    ReasonCode.NO_NOTIFICATION,
                                    role=MemberRole.MEMBER,
                                    transaction_ids=(txn.transaction_id,),
                                )
                            )

    # Phase 6: Finalize unmatched observations.
    unsettled_txns = [
        st
        for st in ordered_txns
        if st.transaction.transaction_id not in settled_txn_ids
        and st.transaction.transaction_id not in consumed_txn_ids
    ]
    for obs, narrowed_in_cohort in deferred_unmatched_obs:
        reason = (
            ReasonCode.NO_CANDIDATE_IN_WINDOW
            if narrowed_in_cohort
            or _observation_narrowed_out_on_same_day(obs, unsettled_txns, cfg.intraday_window)
            else ReasonCode.NO_FINANCIAL_BACKING
        )
        outcomes.append(
            _make_outcome(
                reason,
                role=MemberRole.MEMBER,
                observation_ids=(obs.observation_id,),
            )
        )

    outcomes.sort(
        key=lambda item: (item.outcome_class.value, item.reason_code.value, item.outcome_id)
    )
    return ReconciliationRunResult(
        outcomes=tuple(outcomes),
        examined_observations=len(ordered_obs),
        examined_transactions=len(ordered_txns),
        executed_at=run_time,
    )


def reconcile_database(
    database: Database,
    *,
    config: ReconciliationConfig | None = None,
    executed_at: datetime | None = None,
    provider: Provider | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
) -> ReconciliationRunResult:
    """Reconcile stored evidence and atomically replace reconciliation outcomes.

    Reading evidence and replacing outcomes occur inside a single
    ``BEGIN IMMEDIATE`` transaction so concurrent webhook deliveries, CSV
    imports, and simultaneous reconciliation runs serialize on SQLite's write
    lock and never commit stale outcomes.

    When ``provider``, ``date_from``, or ``date_to`` is specified, only the
    matching slice of evidence is examined and only reconciliation outcomes
    touching those examined members are replaced; outcomes for other scopes
    and periods remain untouched. An existing outcome with both in-scope and
    out-of-scope members is kept intact, its in-scope members are excluded from
    recomputation and deletion, and it is counted in the result as unchecked.
    ``origin = 'ingestion'`` outcomes are never modified.
    """
    is_scoped = provider is not None or date_from is not None or date_to is not None
    unchecked_crossing_outcomes = 0

    with database.transaction() as connection:
        observations = read_observations_from_connection(connection)
        scoped_rows = read_scoped_transactions_from_connection(connection)

        filtered_obs = [
            obs
            for obs in observations
            if (provider is None or obs.provider is provider)
            and (date_from is None or obs.observed_on >= date_from)
            and (date_to is None or obs.observed_on <= date_to)
        ]
        filtered_txns = [
            ScopedTransaction(transaction=txn, provider=txn_provider)
            for txn, txn_provider in scoped_rows
            if (provider is None or txn_provider is provider)
            and (date_from is None or txn.booked_on >= date_from)
            and (date_to is None or txn.booked_on <= date_to)
        ]
        if is_scoped:
            in_scope_obs = {obs.observation_id for obs in filtered_obs}
            in_scope_txns = {txn.transaction.transaction_id for txn in filtered_txns}
            reserved_obs: set[ObservationId] = set()
            reserved_txns: set[TransactionId] = set()
            for outcome in read_outcomes_from_connection(
                connection, origin="reconciliation"
            ):
                if not outcome.within(in_scope_obs, in_scope_txns):
                    kept_obs = in_scope_obs.intersection(outcome.observation_ids)
                    kept_txns = in_scope_txns.intersection(outcome.transaction_ids)
                    unchecked_crossing_outcomes += bool(kept_obs or kept_txns)
                    reserved_obs.update(kept_obs)
                    reserved_txns.update(kept_txns)
            filtered_obs = [
                obs for obs in filtered_obs if obs.observation_id not in reserved_obs
            ]
            filtered_txns = [
                txn
                for txn in filtered_txns
                if txn.transaction.transaction_id not in reserved_txns
            ]

        run_result = reconcile_evidence(
            filtered_obs,
            filtered_txns,
            config=config,
            executed_at=executed_at,
        )
        writes = tuple(
            ReconciliationOutcomeWrite(
                outcome_id=outcome.outcome_id,
                outcome_class=outcome.outcome_class.value,
                reason_code=outcome.reason_code.value,
                explanation=outcome.explanation,
                role=outcome.role.value,
                observation_ids=outcome.observation_ids,
                transaction_ids=outcome.transaction_ids,
                created_at=run_result.executed_at,
            )
            for outcome in run_result.outcomes
        )
        if is_scoped:
            replace_reconciliation_outcomes_in_connection(
                connection,
                writes,
                examined_observation_ids=[o.observation_id for o in filtered_obs],
                examined_transaction_ids=[t.transaction.transaction_id for t in filtered_txns],
            )
        else:
            replace_reconciliation_outcomes_in_connection(connection, writes)
    return replace(run_result, unchecked_crossing_outcomes=unchecked_crossing_outcomes)


__all__ = [
    "is_time_compatible",
    "reconcile_database",
    "reconcile_evidence",
]
