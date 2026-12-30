"""The engine against a world whose true payments are known.

``benchmarks/evidence_simulator.py`` decides what really happened, damages what
the system can see, and runs the real ingestion, storage and reconciliation code.
Hypothesis draws the damage, so a failure shrinks to the fewest payments.
"""

from __future__ import annotations

from dataclasses import replace

from hypothesis import given, settings
from hypothesis import strategies as st

from benchmarks.evidence_simulator import (
    SCENARIOS,
    Payment,
    Score,
    amount_and_date,
    draw_payments,
    observe,
    only_candidate,
    reference_then_amount_and_date,
    score,
)

# Few amounts, days and minutes on purpose: look-alike payments are the hard case.
PAYMENTS = st.lists(
    st.builds(
        Payment,
        amount_minor=st.sampled_from([1000, 1500, 2500]),
        day=st.integers(0, 2),
        minute=st.sampled_from([0, 5, 720, 1435]),
        notifications=st.integers(0, 2),
        deliveries=st.integers(1, 3),
        delay_minutes=st.sampled_from([0, 10, 600]),
        in_statement=st.booleans(),
        reference_notified=st.booleans(),
        reference_in_statement=st.booleans(),
        time_in_statement=st.booleans(),
    ),
    max_size=7,
)


def _with_references(payments: list[Payment]) -> list[Payment]:
    return [replace(item, reference=f"OP-SIM-{i:04d}") for i, item in enumerate(payments)]


@settings(max_examples=100, deadline=None)
@given(PAYMENTS, st.integers(0, 10_000))
def test_engine_never_confirms_the_wrong_payment(payments: list[Payment], order: int) -> None:
    truth = _with_references(payments)
    world = observe(truth, order_seed=order)

    result = score(truth, world, world.engine_pairs)

    assert (result.wrong, result.without_money) == (0, 0)


@settings(max_examples=100, deadline=None)
@given(
    st.lists(
        st.builds(
            Payment,
            amount_minor=st.just(1000),
            day=st.integers(0, 1),
            minute=st.sampled_from([0, 5, 1430, 1435]),
            reference=st.just("OP-REUSED"),
            notifications=st.integers(0, 1),
            delay_minutes=st.sampled_from([0, 10]),
        ),
        min_size=2,
        max_size=4,
    )
)
def test_a_reused_reference_never_misleads_while_the_statement_is_complete(
    payments: list[Payment],
) -> None:
    """Fails on the engine before 9d44dc4, which let the closest date settle a repeat."""
    world = observe(payments, order_seed=0)

    assert score(payments, world, world.engine_pairs).wrong == 0


@settings(max_examples=40, deadline=None)
@given(PAYMENTS, st.integers(0, 10_000))
def test_retries_and_arrival_order_never_change_the_result(
    payments: list[Payment], order: int
) -> None:
    truth = _with_references(payments)
    calm = [replace(item, deliveries=1) for item in truth]

    assert observe(truth, order_seed=order).outcome_ids == observe(calm, order_seed=0).outcome_ids


def test_every_clean_payment_with_a_reference_is_confirmed() -> None:
    truth = _with_references([Payment(1000, 0, 600), Payment(1000, 0, 601), Payment(2500, 1, 5)])
    world = observe(truth, order_seed=1)

    assert score(truth, world, world.engine_pairs) == Score(
        right=3, wrong=0, without_money=0, missed=0, undecided=0
    )


def test_identical_payments_without_a_reference_stay_undecided() -> None:
    truth = [Payment(1000, 0, 600), Payment(1000, 0, 601)]
    world = observe(truth, order_seed=1)

    assert score(truth, world, world.engine_pairs) == Score(
        right=0, wrong=0, without_money=0, missed=0, undecided=2
    )


def test_score_catches_methods_that_guess() -> None:
    """Negative control: only the second payment has money, only the first was notified."""
    truth = [
        Payment(1000, 0, 600, reference="OP-SIM-0001", in_statement=False),
        Payment(1000, 0, 601, reference="OP-SIM-0002", notifications=0),
    ]
    world = observe(truth, order_seed=1)

    for guess in (amount_and_date, reference_then_amount_and_date):
        result = score(truth, world, guess(world.observations, world.transactions))
        assert (result.wrong, result.without_money) == (1, 1)
    assert score(truth, world, world.engine_pairs).wrong == 0


def test_documented_limit_a_reused_reference_with_both_other_halves_lost() -> None:
    """No visible evidence separates this from one honest payment (LIMITATIONS.md)."""
    truth = [
        Payment(1000, 0, 600, reference="OP-REUSED", in_statement=False),
        Payment(1000, 0, 601, reference="OP-REUSED", notifications=0),
    ]
    world = observe(truth, order_seed=1)

    assert score(truth, world, world.engine_pairs).wrong == 1


def test_scenarios_are_reproducible_from_their_seed() -> None:
    for scenario in SCENARIOS:
        assert draw_payments(scenario, seed=7) == draw_payments(scenario, seed=7)
        assert draw_payments(scenario, seed=7) != draw_payments(scenario, seed=8)


def test_only_candidate_is_misled_when_both_other_halves_are_lost() -> None:
    """Why the engine does not confirm a payment for being the only one in sight."""
    truth = [
        Payment(1000, 0, 600, in_statement=False),
        Payment(1000, 0, 605, notifications=0),
    ]
    world = observe(truth, order_seed=1)

    guessed = score(truth, world, only_candidate(world.observations, world.transactions))
    assert (guessed.wrong, guessed.without_money) == (1, 1)
    assert score(truth, world, world.engine_pairs).wrong == 0


def test_review_queue_counts_suggestions_not_confirmations() -> None:
    payments = [Payment(2500, 0, 600)]
    world = observe(payments, order_seed=0)
    assert world.engine_pairs == ()
    assert len(world.review_pairs) == 1
    assert world.review_score(payments).right == 1
    assert world.review_score(payments).precision == "100.00%"


def test_review_queue_exposes_a_false_suggestion_with_no_statement_money() -> None:
    payments = [Payment(2500, 0, 600, in_statement=False), Payment(2500, 0, 601, notifications=0)]
    world = observe(payments, order_seed=0)
    assert world.engine_pairs == ()
    result = world.review_score(payments)
    assert (result.right, result.wrong, result.without_money) == (0, 1, 1)
    assert result.precision == "0.00%"


def test_review_queue_has_no_precision_without_suggestions() -> None:
    payments = [Payment(2500, 0, 600, reference="OP-12345")]
    world = observe(payments, order_seed=0)
    assert len(world.engine_pairs) == 1
    assert world.review_pairs == ()
    assert world.review_score(payments).precision == "n/a"
