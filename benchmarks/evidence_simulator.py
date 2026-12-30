"""How often does a method confirm the wrong payment?

The simulator decides which payments really happened, then damages what a system
can see: lost and repeated notifications, retries, late capture, missing
statement rows and missing references. The damaged evidence goes through the real
webhook validation, SQLite storage, CSV import and reconciliation code, and every
confirmation is compared with the truth, which no method receives.

    uv run python benchmarks/evidence_simulator.py

Fault rates are assumptions chosen to stress the methods, not measurements of any
wallet. Read the results as a comparison, not as a prediction.
"""

from __future__ import annotations

import random
import tempfile
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import astuple, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from payment_reconciliation.domain import (
    FinancialTransaction,
    NotificationObservation,
    ObservationId,
    TransactionId,
    derive_delivery_id,
    derive_observation_id,
    new_source_event_id,
)
from payment_reconciliation.ingestion import WebhookIngestor, import_statement, validate_envelope
from payment_reconciliation.reconciliation import (
    OutcomeClass,
    ReconciliationConfig,
    reconcile_database,
)
from payment_reconciliation.reconciliation.engine import is_time_compatible
from payment_reconciliation.review_candidates import review_candidates
from payment_reconciliation.storage import Database, read_observations, read_transactions

DEVICE = "simulated-device"
FIRST_DAY = datetime(2026, 5, 1, tzinfo=UTC)

Pair = tuple[ObservationId, TransactionId]


@dataclass(frozen=True, slots=True)
class Payment:
    """One payment that really happened, and what the system gets to see of it."""

    amount_minor: int
    day: int
    minute: int
    reference: str | None = None
    notifications: int = 1  # 0: lost before the server; 2: posted again as a new event
    deliveries: int = 1  # attempts per notification; the extra ones are retries
    delay_minutes: int = 0  # captured late by the phone
    in_statement: bool = True
    reference_notified: bool = True
    reference_in_statement: bool = True
    time_in_statement: bool = True

    @property
    def paid_at(self) -> datetime:
        return FIRST_DAY + timedelta(days=self.day, minutes=self.minute)

    @property
    def findable(self) -> bool:
        return self.notifications > 0 and self.in_statement

    @property
    def reference_on_both_sides(self) -> bool:
        return (
            self.reference is not None and self.reference_notified and self.reference_in_statement
        )


@dataclass(frozen=True, slots=True)
class World:
    """The visible evidence, the engine's answer, and the hidden origin of each item."""

    observations: tuple[NotificationObservation, ...]
    transactions: tuple[FinancialTransaction, ...]
    engine_pairs: tuple[Pair, ...]
    outcome_ids: frozenset[str]
    observation_origin: dict[ObservationId, int]
    transaction_origin: dict[TransactionId, int]
    review_pairs: tuple[Pair, ...] = ()

    def review_score(self, payments: Sequence[Payment]) -> ReviewScore:
        """Count pairs, not distinct payments. The operator has made no decision."""
        wrong = without_money = 0
        for observation, transaction in self.review_pairs:
            origin = self.observation_origin[observation]
            if origin != self.transaction_origin[transaction]:
                wrong += 1
                without_money += int(not payments[origin].in_statement)
        return ReviewScore(len(self.review_pairs) - wrong, wrong, without_money)


@dataclass(frozen=True, slots=True)
class ReviewScore:
    right: int = 0
    wrong: int = 0
    without_money: int = 0

    @property
    def precision(self) -> str:
        total = self.right + self.wrong
        return f"{self.right / total:.2%}" if total else "n/a"

    def __add__(self, other: ReviewScore) -> ReviewScore:
        return ReviewScore(
            self.right + other.right,
            self.wrong + other.wrong,
            self.without_money + other.without_money,
        )


@dataclass(frozen=True, slots=True)
class Score:
    """``right``, ``missed`` and ``undecided`` add up to the findable payments."""

    right: int = 0
    wrong: int = 0  # confirmations that tie a notification to another payment's money
    without_money: int = 0  # wrong confirmations whose payment is not in the statement
    missed: int = 0  # not confirmed although both sides carried its reference
    undecided: int = 0  # not confirmed, and a reference was absent on some side

    def __add__(self, other: Score) -> Score:
        return Score(*(a + b for a, b in zip(astuple(self), astuple(other), strict=True)))


def observe(payments: Sequence[Payment], *, order_seed: int) -> World:
    """Damage the evidence, run the real pipeline once, and keep the truth aside."""
    messages: list[dict[str, object]] = []
    observation_origin: dict[ObservationId, int] = {}
    for index, payment in enumerate(payments):
        for copy in range(payment.notifications):
            event_id = f"event-{index}-{copy}"
            delivery_id = derive_delivery_id(DEVICE, new_source_event_id(event_id))
            observation_origin[derive_observation_id(delivery_id)] = index
            messages.extend([_message(payment, event_id, copy)] * payment.deliveries)
    random.Random(order_seed).shuffle(messages)

    listed = [index for index, payment in enumerate(payments) if payment.in_statement]
    # Windows can keep the WAL files busy for a moment after the last connection.
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
        database = Database(Path(directory) / "simulated.sqlite3")
        database.initialize()
        ingestor = WebhookIngestor(database)
        for message in messages:
            ingestor.ingest(validate_envelope(message))
        if listed:
            import_statement(
                database=database,
                raw_bytes=_statement([payments[i] for i in listed]).encode("utf-8"),
                filename="simulated.csv",
            )
        result = reconcile_database(database)
        review_pairs = tuple(
            (obs.observation_id, txn.transaction_id) for obs, txn in review_candidates(database)
        )
        observations = read_observations(database)
        transactions = read_transactions(database)

    by_row = sorted(transactions, key=lambda item: item.row_number)
    return World(
        review_pairs=review_pairs,
        observations=observations,
        transactions=transactions,
        engine_pairs=tuple(
            (outcome.observation_ids[0], outcome.transaction_ids[0])
            for outcome in result.outcomes
            if outcome.outcome_class is OutcomeClass.UNAMBIGUOUS_MATCH
        ),
        outcome_ids=frozenset(outcome.outcome_id for outcome in result.outcomes),
        observation_origin=observation_origin,
        transaction_origin={
            row.transaction_id: index for row, index in zip(by_row, listed, strict=True)
        },
    )


def _message(payment: Payment, event_id: str, copy: int) -> dict[str, object]:
    captured = payment.paid_at + timedelta(minutes=payment.delay_minutes + copy)
    if payment.reference is not None and payment.reference_notified:
        text = f"Cliente S***o te envió un pago por S/ {_money(payment)}"
        text += f"\nNro. de operación: {payment.reference}"
    else:  # the message other projects report from real phones: no operation number
        text = f"Cliente Sim* te envió un pago por S/ {_money(payment)}."
        text += " El cód. de seguridad es: 000"
    return {
        "schema_version": 1,
        "event_id": event_id,
        "device_id": DEVICE,
        "device_code": "simulated",
        "message_type": "notification",
        "occurred_at": f"{captured:%Y-%m-%dT%H:%M:%SZ}",
        "source": "com.bcp.innovacxion.yapeapp",
        "source_name": "Yape",
        "text": text,
    }


def _statement(payments: Sequence[Payment]) -> str:
    lines = ["date,amount,currency,provider,reference,timestamp"]
    for payment in payments:
        reference = payment.reference if payment.reference_in_statement else None
        instant = f"{payment.paid_at:%Y-%m-%dT%H:%M:%SZ}" if payment.time_in_statement else ""
        lines.append(
            f"{payment.paid_at:%Y-%m-%d},{_money(payment)},PEN,yape,{reference or ''},{instant}"
        )
    return "\n".join(lines) + "\n"


def _money(payment: Payment) -> str:
    return f"{payment.amount_minor // 100}.{payment.amount_minor % 100:02d}"


def score(payments: Sequence[Payment], world: World, pairs: Sequence[Pair]) -> Score:
    """Compare confirmations with what really happened."""
    confirmed: set[int] = set()
    wrong = without_money = 0
    for observation_id, transaction_id in pairs:
        origin = world.observation_origin[observation_id]
        if origin == world.transaction_origin[transaction_id]:
            confirmed.add(origin)
        else:
            wrong += 1
            without_money += not payments[origin].in_statement
    open_payments = [
        payment
        for index, payment in enumerate(payments)
        if payment.findable and index not in confirmed
    ]
    missed = sum(payment.reference_on_both_sides for payment in open_payments)
    return Score(len(confirmed), wrong, without_money, missed, len(open_payments) - missed)


# --- methods to compare ------------------------------------------------------


def amount_and_date(
    observations: Sequence[NotificationObservation],
    transactions: Sequence[FinancialTransaction],
) -> list[Pair]:
    """Give each notification the closest unused row with its amount and date."""
    unused = {row.transaction_id: row for row in transactions}
    pairs: list[Pair] = []
    for item in sorted(observations, key=lambda value: (value.observed_at, value.observation_id)):
        candidates = [
            row
            for row in unused.values()
            if row.money == item.money and row.booked_on == item.observed_on
        ]
        if candidates:
            closest = min(candidates, key=lambda row: (_distance(item, row), row.row_number))
            pairs.append((item.observation_id, closest.transaction_id))
            del unused[closest.transaction_id]
    return pairs


def _distance(item: NotificationObservation, row: FinancialTransaction) -> timedelta:
    if row.source_timestamp is None:
        # Better than a row timed far away, worse than one timed close by.
        return timedelta(minutes=30)
    return abs(item.observed_at - row.source_timestamp)


def reference_then_amount_and_date(
    observations: Sequence[NotificationObservation],
    transactions: Sequence[FinancialTransaction],
) -> list[Pair]:
    """Use equal references and amounts first, then guess the rest by amount and date."""
    unused = {row.transaction_id: row for row in transactions}
    pairs: list[Pair] = []
    rest: list[NotificationObservation] = []
    for item in observations:
        same = [
            row
            for row in unused.values()
            if item.reference_sha256 is not None
            and row.reference_sha256 == item.reference_sha256
            and row.money == item.money
        ]
        if same:
            pairs.append((item.observation_id, same[0].transaction_id))
            del unused[same[0].transaction_id]
        else:
            rest.append(item)
    return pairs + amount_and_date(rest, list(unused.values()))


def only_candidate(
    observations: Sequence[NotificationObservation],
    transactions: Sequence[FinancialTransaction],
) -> list[Pair]:
    """Pair only when amount and time leave one possible partner on both sides."""
    window = ReconciliationConfig().intraday_window
    pairs = [
        (item.observation_id, row.transaction_id)
        for item in observations
        for row in transactions
        if row.money == item.money and is_time_compatible(item, row, window)
    ]
    items = Counter(item for item, _ in pairs)
    rows = Counter(row for _, row in pairs)
    return [(item, row) for item, row in pairs if items[item] == rows[row] == 1]


# --- scenarios ---------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Scenario:
    """Independent probabilities, applied to each payment."""

    name: str
    lost: float
    posted_twice: float
    retried: float
    late: float
    not_in_statement: float
    reference_absent: float  # on each side separately
    reference_reused: float = 0.0
    time_known: float = 0.5  # statement rows that carry a time and not only a date


SCENARIOS = (
    Scenario("mild", 0.01, 0.01, 0.10, 0.02, 0.01, 0.05),
    Scenario("rough", 0.10, 0.05, 0.30, 0.10, 0.10, 0.30),
    Scenario("rough, reused references", 0.10, 0.05, 0.30, 0.10, 0.10, 0.30, 0.05),
    Scenario("rough, no references", 0.10, 0.05, 0.30, 0.10, 0.10, 1.0, time_known=1.0),
)
PRICES_MINOR = (500, 800, 1000, 1200, 1500, 2000, 2500, 5000)
DAYS = 5
PAYMENTS_PER_DAY = 40
SEEDS = range(20)


def draw_payments(scenario: Scenario, *, seed: int) -> list[Payment]:
    """A small shop: few prices, many look-alike payments per day."""
    rng = random.Random(seed)
    payments: list[Payment] = []
    for index in range(DAYS * PAYMENTS_PER_DAY):
        reference = f"OP-SIM-{index:06d}"
        if payments and rng.random() < scenario.reference_reused:
            reference = payments[-1].reference or reference
        lost = rng.random() < scenario.lost
        twice = rng.random() < scenario.posted_twice
        payments.append(
            Payment(
                amount_minor=rng.choice(PRICES_MINOR),
                day=index // PAYMENTS_PER_DAY,
                minute=rng.randrange(8 * 60, 22 * 60),
                reference=reference,
                notifications=0 if lost else 2 if twice else 1,
                deliveries=rng.randint(2, 4) if rng.random() < scenario.retried else 1,
                delay_minutes=rng.randrange(60, 720) if rng.random() < scenario.late else 0,
                in_statement=rng.random() >= scenario.not_in_statement,
                reference_notified=rng.random() >= scenario.reference_absent,
                reference_in_statement=rng.random() >= scenario.reference_absent,
                time_in_statement=rng.random() < scenario.time_known,
            )
        )
    return payments


Method = Callable[
    [Sequence[NotificationObservation], Sequence[FinancialTransaction]], Sequence[Pair]
]
GUESSES: dict[str, Method] = {
    "amount + date": amount_and_date,
    "reference, then amount + date": reference_then_amount_and_date,
    "only candidate by amount + time": only_candidate,
}


def main() -> None:
    size = len(SEEDS) * DAYS * PAYMENTS_PER_DAY
    print(f"{size:,} simulated payments per scenario, seeds {SEEDS.start} to {SEEDS.stop - 1}")
    for scenario in SCENARIOS:
        totals = dict.fromkeys([*GUESSES, "payment-reconciliation"], Score())
        review = ReviewScore()
        for seed in SEEDS:
            payments = draw_payments(scenario, seed=seed)
            world = observe(payments, order_seed=seed)
            review += world.review_score(payments)
            for name, guess in GUESSES.items():
                pairs = guess(world.observations, world.transactions)
                totals[name] += score(payments, world, pairs)
            totals["payment-reconciliation"] += score(payments, world, world.engine_pairs)
        print(f"\n{scenario.name}")
        print(f"  {'method':<31}{'right':>7}{'wrong':>7}{'no money':>10}", end="")
        print(f"{'missed':>8}{'undecided':>11}")
        for name, total in totals.items():
            print(f"  {name:<31}{total.right:>7}{total.wrong:>7}{total.without_money:>10}", end="")
            print(f"{total.missed:>8}{total.undecided:>11}")

        print(
            f"  Review suggestions (not confirmations): {review.right + review.wrong:,} pairs, "
            f"{review.right:,} right, {review.wrong:,} wrong "
            f"({review.without_money:,} without money), precision {review.precision}"
        )


if __name__ == "__main__":
    main()
