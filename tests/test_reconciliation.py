"""Adversarial, normative, property, and SQLite persistence tests for Slice 3.

Covers:
- the private ``_tieout`` boundary (only ``tieout_adapter.py`` imports it);
- all eight normative synthetic cohorts (S1–S8) from ``docs/SPEC.md`` §8.3;
- reference conflicts before currency partitioning, unknown provider scope,
  intraday windowing vs. date-only fallback, partial assignments, and search
  budget exhaustion;
- all five flagship demo scenarios end-to-end through real SQLite, webhook
  ingestion, CSV import, and atomic ``reconcile_database`` runs;
- Hypothesis order-invariance and accounting-conservation properties.
"""

from __future__ import annotations

import random
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from itertools import combinations
from pathlib import Path
from typing import Final

import pytest
from fastapi.testclient import TestClient
from hypothesis import given, settings
from hypothesis import strategies as st

from payment_reconciliation.api import create_app
from payment_reconciliation.domain import (
    FinancialTransaction,
    Money,
    NotificationObservation,
    Provider,
    derive_delivery_id,
    derive_observation_id,
    derive_transaction_id,
    hash_reference,
    new_source_event_id,
)
from payment_reconciliation.ingestion import import_statement
from payment_reconciliation.reconciliation import (
    MemberRole,
    OutcomeClass,
    ReasonCode,
    ReconciliationConfig,
    ReconciliationError,
    ReconciliationOutcome,
    ScopedTransaction,
    is_time_compatible,
    reconcile_database,
    reconcile_evidence,
)
from payment_reconciliation.reconciliation.tieout_adapter import _require_calendar_date_only
from payment_reconciliation.storage import (
    Database,
    read_outcomes,
    read_webhook_stats,
)

REPO_ROOT: Final = Path(__file__).resolve().parent.parent
RECON_SRC: Final = REPO_ROOT / "src" / "payment_reconciliation" / "reconciliation"
DAY: Final = date(2026, 5, 1)
NOON: Final = datetime(2026, 5, 1, 12, 0, 0, tzinfo=UTC)
STATEMENT_ID: Final = "stmt_" + "a" * 32


def _money(amount_minor: int, currency: str) -> Money:
    money = Money(amount_minor, "PEN")
    if currency != "PEN":
        # v0.1 domain policy locks Money to PEN; S7 and cross-currency reference
        # tests exercise the reconciliation engine's currency-partitioning rules.
        object.__setattr__(money, "currency", currency)
    return money


def _obs(
    idx: int,
    amount_minor: int,
    *,
    currency: str = "PEN",
    provider: Provider = Provider.YAPE,
    reference: str | None = None,
    observed_on: date = DAY,
    observed_at: datetime = NOON,
) -> NotificationObservation:
    event_id = new_source_event_id(f"evt-{idx:04d}")
    delivery_id = derive_delivery_id("device-test-1", event_id)
    return NotificationObservation(
        observation_id=derive_observation_id(delivery_id),
        delivery_id=delivery_id,
        provider=provider,
        parser_version="yape/v1",
        money=_money(amount_minor, currency),
        reference_sha256=None if reference is None else hash_reference(reference),
        source_timestamp=None,
        observed_on=observed_on,
        observed_at=observed_at,
        received_at=observed_at,
    )


def _txn(
    row: int,
    amount_minor: int,
    *,
    currency: str = "PEN",
    provider: Provider | None = Provider.YAPE,
    reference: str | None = None,
    booked_on: date = DAY,
    source_timestamp: datetime | None = None,
    statement_id: str = STATEMENT_ID,
) -> ScopedTransaction:
    return ScopedTransaction(
        transaction=FinancialTransaction(
            transaction_id=derive_transaction_id(statement_id, row),
            statement_id=statement_id,
            row_number=row,
            money=_money(amount_minor, currency),
            booked_on=booked_on,
            reference_sha256=None if reference is None else hash_reference(reference),
            source_timestamp=source_timestamp,
        ),
        provider=provider,
    )


# --- adapter boundary & contract invariants ----------------------------------


def test_only_tieout_adapter_imports_vendored_engine_in_reconciliation() -> None:
    pattern = re.compile(r"\b_tieout\b")
    importers = [
        path.name
        for path in sorted(RECON_SRC.glob("*.py"))
        if pattern.search(path.read_text(encoding="utf-8"))
        and re.search(r"^\s*(?:from|import)\s+.*_tieout\b", path.read_text(encoding="utf-8"), re.M)
    ]
    assert importers == ["tieout_adapter.py"]


def test_adapter_rejects_datetime_where_calendar_date_is_required() -> None:
    with pytest.raises(ReconciliationError, match="calendar_date_required"):
        _require_calendar_date_only(NOON)


def test_outcome_model_enforces_locked_reason_class_and_role_invariants() -> None:
    obs = _obs(1, 1000)
    txn = _txn(1, 1000).transaction

    with pytest.raises(ReconciliationError, match="matched_role_forbidden"):
        ReconciliationOutcome(
            outcome_id="out_" + "1" * 32,
            outcome_class=OutcomeClass.AGGREGATE_AMBIGUOUS,
            reason_code=ReasonCode.AGGREGATE_TOTALS_MATCH,
            explanation="test",
            role=MemberRole.MATCHED,
            observation_ids=(obs.observation_id,),
            transaction_ids=(txn.transaction_id,),
        )

    with pytest.raises(ReconciliationError, match="outcome_reason_mismatch"):
        ReconciliationOutcome(
            outcome_id="out_" + "2" * 32,
            outcome_class=OutcomeClass.UNAMBIGUOUS_MATCH,
            reason_code=ReasonCode.AGGREGATE_TOTALS_MATCH,
            explanation="test",
            role=MemberRole.MATCHED,
            observation_ids=(obs.observation_id,),
            transaction_ids=(txn.transaction_id,),
        )


# --- normative synthetic cohorts S1–S8 (docs/SPEC.md §8.3) -------------------


def test_cohort_s1_one_to_many_stays_aggregate_ambiguous() -> None:
    obs = [_obs(1, 2500)]
    txns = [_txn(1, 1000), _txn(2, 1500)]
    result = reconcile_evidence(obs, txns, executed_at=NOON)

    assert len(result.outcomes) == 1
    out = result.outcomes[0]
    assert out.outcome_class is OutcomeClass.AGGREGATE_AMBIGUOUS
    assert out.reason_code is ReasonCode.AGGREGATE_TOTALS_MATCH
    assert out.role is MemberRole.MEMBER
    assert set(out.observation_ids) == {obs[0].observation_id}
    assert set(out.transaction_ids) == {t.transaction.transaction_id for t in txns}
    assert result.llm_inferences == 0
    assert result.inference_cost_usd == "$0.00"


def test_cohort_s2_many_to_one_stays_aggregate_ambiguous() -> None:
    obs = [_obs(1, 1000), _obs(2, 1500)]
    txns = [_txn(1, 2500)]
    result = reconcile_evidence(obs, txns, executed_at=NOON)

    assert len(result.outcomes) == 1
    out = result.outcomes[0]
    assert out.outcome_class is OutcomeClass.AGGREGATE_AMBIGUOUS
    assert out.reason_code is ReasonCode.AGGREGATE_TOTALS_MATCH
    assert out.role is MemberRole.MEMBER
    assert set(out.observation_ids) == {o.observation_id for o in obs}
    assert set(out.transaction_ids) == {txns[0].transaction.transaction_id}


def test_cohort_s3_equal_2x2_stays_aggregate_ambiguous_never_paired() -> None:
    obs = [_obs(1, 1000), _obs(2, 1000)]
    txns = [_txn(1, 1000), _txn(2, 1000)]
    result = reconcile_evidence(obs, txns, executed_at=NOON)

    assert len(result.outcomes) == 1
    out = result.outcomes[0]
    assert out.outcome_class is OutcomeClass.AGGREGATE_AMBIGUOUS
    assert out.reason_code is ReasonCode.AGGREGATE_TOTALS_MATCH
    assert out.role is MemberRole.MEMBER
    assert len(out.observation_ids) == 2
    assert len(out.transaction_ids) == 2

    # Permuting inputs produces the exact same outcome.
    swapped = reconcile_evidence(list(reversed(obs)), list(reversed(txns)), executed_at=NOON)
    assert swapped.outcomes == result.outcomes


def test_cohort_s4_unique_shared_reference_settles_unambiguous_match() -> None:
    obs = [_obs(1, 1000, reference="OP-R1")]
    txns = [_txn(1, 1000, reference="OP-R1")]
    result = reconcile_evidence(obs, txns, executed_at=NOON)

    assert len(result.outcomes) == 1
    out = result.outcomes[0]
    assert out.outcome_class is OutcomeClass.UNAMBIGUOUS_MATCH
    assert out.reason_code is ReasonCode.MATCHED_REFERENCE
    assert out.role is MemberRole.MATCHED
    assert out.observation_ids == (obs[0].observation_id,)
    assert out.transaction_ids == (txns[0].transaction.transaction_id,)


def test_cohort_s5_shared_reference_divergent_amount_is_conflicting_reference() -> None:
    obs = [_obs(1, 1000, reference="OP-R2")]
    txns = [_txn(1, 1200, reference="OP-R2")]
    result = reconcile_evidence(obs, txns, executed_at=NOON)

    assert len(result.outcomes) == 1
    out = result.outcomes[0]
    assert out.outcome_class is OutcomeClass.CONTRADICTORY
    assert out.reason_code is ReasonCode.CONFLICTING_REFERENCE
    assert out.role is MemberRole.MEMBER
    assert out.observation_ids == (obs[0].observation_id,)
    assert out.transaction_ids == (txns[0].transaction.transaction_id,)


def test_cohort_s6_reference_free_singleton_never_settles() -> None:
    obs = [_obs(1, 1000)]
    txns = [_txn(1, 1000)]
    result = reconcile_evidence(obs, txns, executed_at=NOON)

    assert len(result.outcomes) == 1
    out = result.outcomes[0]
    assert out.outcome_class is OutcomeClass.AGGREGATE_AMBIGUOUS
    assert out.reason_code is ReasonCode.AGGREGATE_TOTALS_MATCH
    assert out.role is MemberRole.MEMBER


def test_cohort_s7_cross_currency_without_reference_is_unmatched_not_contradictory() -> None:
    obs = [_obs(1, 1000, currency="PEN")]
    txns = [_txn(1, 1000, currency="USD")]
    result = reconcile_evidence(obs, txns, executed_at=NOON)

    by_reason = {out.reason_code: out for out in result.outcomes}
    assert set(by_reason) == {ReasonCode.NO_CANDIDATE_IN_WINDOW, ReasonCode.NO_NOTIFICATION}
    assert by_reason[ReasonCode.NO_CANDIDATE_IN_WINDOW].outcome_class is OutcomeClass.UNMATCHED
    assert by_reason[ReasonCode.NO_CANDIDATE_IN_WINDOW].observation_ids == (obs[0].observation_id,)
    assert by_reason[ReasonCode.NO_NOTIFICATION].transaction_ids == (
        txns[0].transaction.transaction_id,
    )


def test_cohort_s8_competing_complete_member_sets_is_subset_exhausted() -> None:
    obs = [_obs(1, 1000), _obs(2, 2000), _obs(3, 3000), _obs(4, 4000)]
    txns = [_txn(1, 3000), _txn(2, 7000)]
    result = reconcile_evidence(obs, txns, executed_at=NOON)

    assert len(result.outcomes) == 1
    out = result.outcomes[0]
    assert out.outcome_class is OutcomeClass.UNMATCHED
    assert out.reason_code is ReasonCode.SUBSET_EXHAUSTED
    assert out.role is MemberRole.MEMBER
    assert len(out.observation_ids) == 4
    assert len(out.transaction_ids) == 2


# --- adversarial edge cases --------------------------------------------------


def test_shared_reference_cross_currency_is_conflicting_before_currency_partition() -> None:
    obs = [_obs(1, 1000, currency="PEN", reference="OP-XCURR")]
    txns = [_txn(1, 1000, currency="USD", reference="OP-XCURR")]
    result = reconcile_evidence(obs, txns, executed_at=NOON)

    assert len(result.outcomes) == 1
    out = result.outcomes[0]
    assert out.outcome_class is OutcomeClass.CONTRADICTORY
    assert out.reason_code is ReasonCode.CONFLICTING_REFERENCE
    assert out.role is MemberRole.MEMBER


def test_unknown_provider_scope_shared_reference_is_scope_unknown() -> None:
    obs = [_obs(1, 750, provider=Provider.YAPE, reference="OP-SYNTH-0007")]
    txns = [_txn(1, 750, provider=None, reference="OP-SYNTH-0007")]
    result = reconcile_evidence(obs, txns, executed_at=NOON)

    assert len(result.outcomes) == 1
    out = result.outcomes[0]
    assert out.outcome_class is OutcomeClass.UNMATCHED
    assert out.reason_code is ReasonCode.SCOPE_UNKNOWN
    assert out.role is MemberRole.MEMBER
    assert out.observation_ids == (obs[0].observation_id,)
    assert out.transaction_ids == (txns[0].transaction.transaction_id,)


def test_duplicate_shared_reference_does_not_settle_unambiguous() -> None:
    obs = [_obs(1, 1000, reference="OP-DUP"), _obs(2, 1000, reference="OP-DUP")]
    txns = [_txn(1, 1000, reference="OP-DUP"), _txn(2, 1000, reference="OP-DUP")]
    result = reconcile_evidence(obs, txns, executed_at=NOON)

    assert all(out.outcome_class is not OutcomeClass.UNAMBIGUOUS_MATCH for out in result.outcomes)
    assert len(result.outcomes) == 1
    assert result.outcomes[0].outcome_class is OutcomeClass.AGGREGATE_AMBIGUOUS


def test_duplicate_reference_across_midnight_is_never_settled_by_date_proximity() -> None:
    late = datetime(2026, 5, 1, 23, 55, tzinfo=UTC)
    early = datetime(2026, 5, 2, 0, 5, tzinfo=UTC)
    next_day = date(2026, 5, 2)
    minute = timedelta(minutes=1)
    obs = [
        _obs(1, 1000, reference="OP-DUP", observed_at=late),
        _obs(2, 1000, reference="OP-DUP", observed_on=next_day, observed_at=early),
    ]
    txns = [
        _txn(1, 1000, reference="OP-DUP", source_timestamp=late + minute),
        _txn(2, 1000, reference="OP-DUP", booked_on=next_day, source_timestamp=early + minute),
    ]
    result = reconcile_evidence(obs, txns, executed_at=NOON)

    assert [out.reason_code for out in result.outcomes] == [ReasonCode.AGGREGATE_TOTALS_MATCH]
    assert len(result.outcomes[0].observation_ids) == 2
    assert len(result.outcomes[0].transaction_ids) == 2


def test_reference_repeated_in_an_unknown_scope_outcome_never_settles() -> None:
    five_past = NOON + timedelta(minutes=5)
    obs = [
        _obs(1, 1000, reference="OP-SPLIT"),
        _obs(
            2, 2000, reference="OP-SPLIT", observed_on=date(2026, 5, 2), observed_at=five_past
        ),
    ]
    txns = [
        _txn(1, 3000, reference="OP-SPLIT", provider=None),
        _txn(2, 2000, reference="OP-SPLIT", source_timestamp=five_past),
    ]
    result = reconcile_evidence(obs, txns, executed_at=NOON)

    assert sorted(out.reason_code for out in result.outcomes) == [
        ReasonCode.AGGREGATE_TOTALS_MATCH,
        ReasonCode.SCOPE_UNKNOWN,
    ]


def test_reference_stays_repeated_when_the_bridging_observation_is_set_aside() -> None:
    """The unknown-scope observation links both rows; without it each half looks unique."""
    minutes = timedelta(minutes=1)
    obs = [
        _obs(1, 1000, reference="OP-TWICE"),
        _obs(2, 5000, reference="OP-BRIDGE", observed_at=NOON + 10 * minutes),
    ]
    txns = [
        _txn(1, 1000, reference="OP-TWICE", source_timestamp=NOON),
        _txn(2, 1000, reference="OP-TWICE", source_timestamp=NOON + 20 * minutes),
        _txn(3, 5000, reference="OP-BRIDGE", provider=None),
    ]
    result = reconcile_evidence(obs, txns, executed_at=NOON)

    assert sorted(out.reason_code for out in result.outcomes) == [
        ReasonCode.AGGREGATE_TOTALS_MATCH,
        ReasonCode.NO_NOTIFICATION,
        ReasonCode.SCOPE_UNKNOWN,
    ]


def test_equal_amounts_with_a_competing_grouping_are_unresolved() -> None:
    """20.00 may back the other 20.00 or the two 10.00 rows: nothing proves which."""
    amounts = (1000, 1000, 2000)
    obs = [_obs(i, amount) for i, amount in enumerate(amounts, start=1)]
    txns = [_txn(i, amount) for i, amount in enumerate(amounts, start=1)]
    result = reconcile_evidence(obs, txns, executed_at=NOON)

    assert [out.reason_code for out in result.outcomes] == [ReasonCode.SUBSET_EXHAUSTED]


type _Grouping = frozenset[tuple[tuple[tuple[int, ...], tuple[int, ...]], int]]


def _complete_groupings(left: tuple[int, ...], right: tuple[int, ...]) -> set[_Grouping]:
    """Every way to split both sides into balanced 1:1, 1:N and N:1 groups, by amount."""
    if not left and not right:
        return {frozenset()}
    if not left or not right:
        return set()
    found: set[_Grouping] = set()
    first, rest = left[0], left[1:]
    for size in range(1, len(right) + 1):
        for chosen in combinations(range(len(right)), size):
            group = tuple(right[i] for i in chosen)
            others = tuple(right[i] for i in range(len(right)) if i not in chosen)
            if sum(group) == first:
                found |= _with_group(((first,), group), _complete_groupings(rest, others))
    for size in range(1, len(rest) + 1):
        for chosen in combinations(range(len(rest)), size):
            group = (first, *(rest[i] for i in chosen))
            others = tuple(rest[i] for i in range(len(rest)) if i not in chosen)
            for j, amount in enumerate(right):
                if sum(group) == amount:
                    remaining = right[:j] + right[j + 1 :]
                    found |= _with_group((group, (amount,)), _complete_groupings(others, remaining))
    return found


def _with_group(
    group: tuple[tuple[int, ...], tuple[int, ...]], groupings: set[_Grouping]
) -> set[_Grouping]:
    result: set[_Grouping] = set()
    for grouping in groupings:
        counts = Counter(dict(grouping))
        counts[group] += 1
        result.add(frozenset(counts.items()))
    return result


_AMOUNTS: Final = st.lists(st.sampled_from([1, 2, 3, 4, 5, 6]), min_size=1, max_size=4)


@given(left=_AMOUNTS, right=_AMOUNTS)
@settings(max_examples=300, deadline=None)
def test_ambiguous_totals_always_mean_exactly_one_complete_grouping(
    left: list[int], right: list[int]
) -> None:
    obs = [_obs(i, amount * 100) for i, amount in enumerate(left, start=1)]
    txns = [_txn(i, amount * 100) for i, amount in enumerate(right, start=1)]
    result = reconcile_evidence(obs, txns, executed_at=NOON)
    reasons = {out.reason_code for out in result.outcomes}

    assert ReasonCode.MATCHED_REFERENCE not in reasons
    groupings = _complete_groupings(tuple(sorted(left)), tuple(sorted(right)))
    if ReasonCode.AGGREGATE_TOTALS_MATCH in reasons:
        assert len(groupings) == 1
    if sorted(left) == sorted(right) and len(groupings) == 1:
        assert reasons == {ReasonCode.AGGREGATE_TOTALS_MATCH}


def test_intraday_window_narrowing_and_midnight_boundary() -> None:
    window = timedelta(minutes=15)
    # 14 minutes apart -> admissible
    obs_ok = _obs(1, 2500, reference="OP-WIN-1", observed_at=NOON)
    txn_ok = _txn(1, 2500, reference="OP-WIN-1", source_timestamp=NOON + timedelta(minutes=14))
    assert is_time_compatible(obs_ok, txn_ok.transaction, window)
    res_ok = reconcile_evidence([obs_ok], [txn_ok], executed_at=NOON)
    assert res_ok.outcomes[0].outcome_class is OutcomeClass.UNAMBIGUOUS_MATCH

    # 16 minutes apart -> outside intraday window -> NO_CANDIDATE_IN_WINDOW
    obs_late = _obs(2, 2500, reference="OP-WIN-2", observed_at=NOON)
    txn_late = _txn(2, 2500, reference="OP-WIN-2", source_timestamp=NOON + timedelta(minutes=16))
    assert not is_time_compatible(obs_late, txn_late.transaction, window)
    res_late = reconcile_evidence([obs_late], [txn_late], executed_at=NOON)
    reasons = {out.reason_code for out in res_late.outcomes}
    assert reasons == {ReasonCode.NO_CANDIDATE_IN_WINDOW, ReasonCode.NO_NOTIFICATION}

    # Across UTC midnight within 10 minutes -> admissible
    late_night = datetime(2026, 5, 1, 23, 55, 0, tzinfo=UTC)
    early_next = datetime(2026, 5, 2, 0, 5, 0, tzinfo=UTC)
    obs_mid = _obs(
        3, 2500, reference="OP-MID", observed_on=date(2026, 5, 1), observed_at=late_night
    )
    txn_mid = _txn(
        3, 2500, reference="OP-MID", booked_on=date(2026, 5, 2), source_timestamp=early_next
    )
    assert is_time_compatible(obs_mid, txn_mid.transaction, window)
    res_mid = reconcile_evidence([obs_mid], [txn_mid], executed_at=early_next)
    assert res_mid.outcomes[0].outcome_class is OutcomeClass.UNAMBIGUOUS_MATCH


def test_date_only_fallback_preserves_local_observed_on() -> None:
    # Local calendar date is 2026-05-01 even though UTC instant rolled to 2026-05-02.
    obs = _obs(
        1,
        2500,
        reference="OP-LOCAL",
        observed_on=date(2026, 5, 1),
        observed_at=datetime(2026, 5, 2, 3, 15, 0, tzinfo=UTC),
    )
    txn = _txn(1, 2500, reference="OP-LOCAL", booked_on=date(2026, 5, 1), source_timestamp=None)
    result = reconcile_evidence([obs], [txn], executed_at=NOON)
    assert len(result.outcomes) == 1
    assert result.outcomes[0].outcome_class is OutcomeClass.UNAMBIGUOUS_MATCH


def test_partial_assignment_without_reference_is_subset_exhausted() -> None:
    obs = [_obs(1, 2500), _obs(2, 4000)]
    txns = [_txn(1, 2500)]
    result = reconcile_evidence(obs, txns, executed_at=NOON)

    assert len(result.outcomes) == 1
    assert result.outcomes[0].outcome_class is OutcomeClass.UNMATCHED
    assert result.outcomes[0].reason_code is ReasonCode.SUBSET_EXHAUSTED


def test_search_budget_exhaustion_produces_subset_exhausted() -> None:
    obs = [_obs(1, 10000)]
    txns = [_txn(i, i * 1000) for i in range(1, 7)]
    cfg = ReconciliationConfig(max_group_size=5, search_budget=1)
    result = reconcile_evidence(obs, txns, config=cfg, executed_at=NOON)

    assert len(result.outcomes) == 1
    assert result.outcomes[0].outcome_class is OutcomeClass.UNMATCHED
    assert result.outcomes[0].reason_code is ReasonCode.SUBSET_EXHAUSTED


# --- end-to-end flagship 5 scenarios through SQLite + Webhook + CSV ----------


def test_flagship_five_scenarios_end_to_end_with_sqlite_persistence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = Database(tmp_path / "flagship.sqlite3")
    db.initialize()
    token = "test-flagship-token-value"
    monkeypatch.setenv("PAYRECON_WEBHOOK_TOKEN", token)
    app = create_app(db)
    headers = {"Authorization": f"Bearer {token}"}

    def _payload(
        event_id: str,
        text: str,
        *,
        occurred_at: str = "2026-05-01T14:30:00Z",
        source: str = "com.bcp.innovacxion.yapeapp",
        source_name: str = "Yape",
    ) -> dict[str, object]:
        return {
            "schema_version": 1,
            "event_id": event_id,
            "device_id": "device-flagship-01",
            "device_code": "local-secret-code",
            "message_type": "notification",
            "occurred_at": occurred_at,
            "source": source,
            "source_name": source_name,
            "text": text,
            "title": source_name,
            "sender": None,
            "channel_id": None,
        }

    pago_a = _payload(
        "evt-pago-a",
        "Cliente A***a te envió un pago por S/ 25.00\nNro. de operación: OP-A-001",
    )
    pago_b = _payload(
        "evt-pago-b",
        "Cliente B***b te envió un pago por S/ 25.00\nNro. de operación: OP-B-002",
    )
    evento_c = _payload(
        "evt-evento-c",
        "Cliente C***c te envió un pago por S/ 40.00",
        occurred_at="2026-05-02T10:00:00Z",
    )
    amb_1 = _payload("evt-amb-1", "Cliente D***d te envió un pago por S/ 10.00")
    amb_2 = _payload("evt-amb-2", "Cliente E***e te envió un pago por S/ 10.00")
    unknown_fmt = _payload(
        "evt-unknown",
        "Notificacion desconocida por S/ 99.00",
        source="com.unknown.wallet",
        source_name="UnknownWallet",
    )
    pago_a_mutated = _payload(
        "evt-pago-a",
        "Cliente A***a te envió un pago por S/ 99.00\nNro. de operación: OP-A-001",
    )

    with TestClient(app) as client:
        # Scenario 1: 100 concurrent deliveries of Pago A -> 1 accepted, 99 replays.
        def _send_pago_a(_: int) -> int:
            response = client.post(
                "/webhooks/android-message487", json=pago_a, headers=headers
            )
            return int(response.status_code)

        with ThreadPoolExecutor(max_workers=8) as pool:
            statuses = list(pool.map(_send_pago_a, range(100)))
        assert statuses.count(202) == 1
        assert statuses.count(200) == 99

        # Scenarios 2, 3, 4, 5
        url = "/webhooks/android-message487"
        assert client.post(url, json=pago_b, headers=headers).status_code == 202
        assert client.post(url, json=evento_c, headers=headers).status_code == 202
        assert client.post(url, json=amb_1, headers=headers).status_code == 202
        assert client.post(url, json=amb_2, headers=headers).status_code == 202
        assert client.post(url, json=unknown_fmt, headers=headers).status_code == 202
        assert client.post(url, json=pago_a_mutated, headers=headers).status_code == 409

    # Import independent financial CSV
    csv_bytes = (
        "date,amount,currency,provider,reference,timestamp\n"
        "2026-05-01,25.00,PEN,yape,OP-A-001,2026-05-01T14:31:00Z\n"
        "2026-05-01,25.00,PEN,yape,OP-B-002,2026-05-01T14:32:00Z\n"
        "2026-05-01,10.00,PEN,yape,,\n"
        "2026-05-01,10.00,PEN,yape,,\n"
    ).encode("utf-8")
    import_result = import_statement(db, filename="flagship.csv", raw_bytes=csv_bytes)
    assert import_result.row_count == 4
    assert not import_result.replayed

    # Run reconciliation twice to verify deterministic replacement & ingestion preservation.
    first_run = reconcile_database(db, executed_at=NOON)
    second_run = reconcile_database(db, executed_at=NOON)
    assert first_run.outcomes == second_run.outcomes
    assert first_run.llm_inferences == 0
    assert first_run.inference_cost_usd == "$0.00"

    counts = first_run.counts_by_class()
    assert counts[OutcomeClass.UNAMBIGUOUS_MATCH] == 2  # Pago A + Pago B
    assert counts[OutcomeClass.AGGREGATE_AMBIGUOUS] == 1  # 2x2 S/ 10.00
    assert counts[OutcomeClass.UNMATCHED] == 1  # Evento C
    assert counts[OutcomeClass.CONTRADICTORY] == 0  # ingestion errors stay in origin='ingestion'

    uncorroborated = [o for o in first_run.outcomes if o.outcome_class is OutcomeClass.UNMATCHED]
    assert uncorroborated[0].reason_code is ReasonCode.NO_FINANCIAL_BACKING
    assert uncorroborated[0].display_label == "UNCORROBORATED"

    # Ingestion exceptions must survive reconciliation runs intact.
    ingestion_outcomes = read_outcomes(db, origin="ingestion")
    assert {o.reason_code for o in ingestion_outcomes} == {
        "UNKNOWN_PROVIDER_FORMAT",
        "EVENT_ID_CONFLICT",
    }
    recon_outcomes = read_outcomes(db, origin="reconciliation")
    assert len(recon_outcomes) == 4

    # Webhook stats remain exact.
    stats = read_webhook_stats(db)
    assert stats.accepted_count == 6
    assert stats.replay_count == 99
    assert stats.conflict_count == 1
    assert stats.admitted_count == 106
    assert stats.retry_count == 100


# --- Hypothesis property tests -----------------------------------------------


@given(
    obs_specs=st.lists(
        st.tuples(
            st.integers(min_value=100, max_value=5000),
            st.sampled_from(["PEN", "USD"]),
            st.one_of(st.none(), st.sampled_from(["R1", "R2", "R3"])),
        ),
        min_size=0,
        max_size=6,
    ),
    txn_specs=st.lists(
        st.tuples(
            st.integers(min_value=100, max_value=5000),
            st.sampled_from(["PEN", "USD"]),
            st.one_of(st.none(), st.sampled_from(["R1", "R2", "R3"])),
        ),
        min_size=0,
        max_size=6,
    ),
    seed=st.integers(min_value=0, max_value=10_000),
)
@settings(max_examples=80, deadline=None)
def test_reconciliation_order_invariance_and_accounting_conservation(
    obs_specs: list[tuple[int, str, str | None]],
    txn_specs: list[tuple[int, str, str | None]],
    seed: int,
) -> None:
    observations = [
        _obs(i + 1, amount, currency=currency, reference=ref)
        for i, (amount, currency, ref) in enumerate(obs_specs)
    ]
    transactions = [
        _txn(i + 1, amount, currency=currency, reference=ref)
        for i, (amount, currency, ref) in enumerate(txn_specs)
    ]

    result = reconcile_evidence(observations, transactions, executed_at=NOON)

    rng = random.Random(seed)
    shuffled_obs = list(observations)
    shuffled_txns = list(transactions)
    rng.shuffle(shuffled_obs)
    rng.shuffle(shuffled_txns)
    shuffled_result = reconcile_evidence(shuffled_obs, shuffled_txns, executed_at=NOON)

    # 1. Exact order invariance
    assert result.outcomes == shuffled_result.outcomes

    # 2. Accounting conservation: every observation & transaction appears in exactly one outcome
    seen_obs: list[str] = []
    seen_txns: list[str] = []
    for outcome in result.outcomes:
        seen_obs.extend(outcome.observation_ids)
        seen_txns.extend(outcome.transaction_ids)
        if outcome.role is MemberRole.MATCHED:
            assert outcome.outcome_class is OutcomeClass.UNAMBIGUOUS_MATCH
            assert len(outcome.observation_ids) == 1
            assert len(outcome.transaction_ids) == 1

    assert sorted(seen_obs) == sorted(o.observation_id for o in observations)
    assert sorted(seen_txns) == sorted(t.transaction.transaction_id for t in transactions)
