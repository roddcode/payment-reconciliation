"""Reproducible synthetic benchmark for the deterministic reconciliation engine.

Zero external services, zero credentials, zero LLM inferences ($0.00 cost).
Run via::

    uv run python benchmarks/bench_reconciliation.py
"""

from __future__ import annotations

import json
import time
from datetime import UTC, date, datetime, timedelta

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
from payment_reconciliation.reconciliation import (
    OutcomeClass,
    ScopedTransaction,
    reconcile_evidence,
)

BASE_DAY = date(2026, 5, 1)
BASE_TIME = datetime(2026, 5, 1, 9, 0, 0, tzinfo=UTC)
STATEMENT_ID = "stmt_" + "b" * 32


def build_synthetic_workload(
    *,
    matched_pairs: int = 500,
    ambiguous_2x2_cohorts: int = 50,
    uncorroborated: int = 50,
) -> tuple[list[NotificationObservation], list[ScopedTransaction]]:
    observations: list[NotificationObservation] = []
    transactions: list[ScopedTransaction] = []
    obs_seq = 1
    txn_seq = 1

    # 1. Exact reference-backed 1:1 pairs spread across 30 days
    for i in range(matched_pairs):
        day = BASE_DAY + timedelta(days=i % 30)
        ts = datetime(day.year, day.month, day.day, 10, i % 60, 0, tzinfo=UTC)
        ref = hash_reference(f"OP-BENCH-{i:06d}")
        amount = 1000 + (i % 97) * 50
        delivery_id = derive_delivery_id("bench-device", new_source_event_id(f"evt-{obs_seq:06d}"))
        observations.append(
            NotificationObservation(
                observation_id=derive_observation_id(delivery_id),
                delivery_id=delivery_id,
                provider=Provider.YAPE,
                parser_version="yape/v1",
                money=Money(amount, "PEN"),
                reference_sha256=ref,
                source_timestamp=None,
                observed_on=day,
                observed_at=ts,
                received_at=ts,
            )
        )
        transactions.append(
            ScopedTransaction(
                transaction=FinancialTransaction(
                    transaction_id=derive_transaction_id(STATEMENT_ID, txn_seq),
                    statement_id=STATEMENT_ID,
                    row_number=txn_seq,
                    money=Money(amount, "PEN"),
                    booked_on=day,
                    reference_sha256=ref,
                    source_timestamp=ts + timedelta(seconds=30),
                ),
                provider=Provider.YAPE,
            )
        )
        obs_seq += 1
        txn_seq += 1

    # 2. Ambiguous 2x2 cohorts (reference-free, distinct days)
    for j in range(ambiguous_2x2_cohorts):
        day = BASE_DAY + timedelta(days=40 + j)
        ts = datetime(day.year, day.month, day.day, 12, 0, 0, tzinfo=UTC)
        for _ in range(2):
            delivery_id = derive_delivery_id(
                "bench-device", new_source_event_id(f"evt-{obs_seq:06d}")
            )
            observations.append(
                NotificationObservation(
                    observation_id=derive_observation_id(delivery_id),
                    delivery_id=delivery_id,
                    provider=Provider.YAPE,
                    parser_version="yape/v1",
                    money=Money(1000, "PEN"),
                    reference_sha256=None,
                    source_timestamp=None,
                    observed_on=day,
                    observed_at=ts,
                    received_at=ts,
                )
            )
            transactions.append(
                ScopedTransaction(
                    transaction=FinancialTransaction(
                        transaction_id=derive_transaction_id(STATEMENT_ID, txn_seq),
                        statement_id=STATEMENT_ID,
                        row_number=txn_seq,
                        money=Money(1000, "PEN"),
                        booked_on=day,
                        reference_sha256=None,
                        source_timestamp=None,
                    ),
                    provider=Provider.YAPE,
                )
            )
            obs_seq += 1
            txn_seq += 1

    # 3. Uncorroborated observations
    for k in range(uncorroborated):
        day = BASE_DAY + timedelta(days=120 + k)
        ts = datetime(day.year, day.month, day.day, 15, 0, 0, tzinfo=UTC)
        delivery_id = derive_delivery_id("bench-device", new_source_event_id(f"evt-{obs_seq:06d}"))
        observations.append(
            NotificationObservation(
                observation_id=derive_observation_id(delivery_id),
                delivery_id=delivery_id,
                provider=Provider.YAPE,
                parser_version="yape/v1",
                money=Money(4000, "PEN"),
                reference_sha256=None,
                source_timestamp=None,
                observed_on=day,
                observed_at=ts,
                received_at=ts,
            )
        )
        obs_seq += 1

    return observations, transactions


def main() -> None:
    observations, transactions = build_synthetic_workload()
    start = time.perf_counter()
    result = reconcile_evidence(observations, transactions, executed_at=BASE_TIME)
    elapsed_ms = (time.perf_counter() - start) * 1000.0
    counts = result.counts_by_class()
    report = {
        "observations": result.examined_observations,
        "transactions": result.examined_transactions,
        "outcomes": len(result.outcomes),
        "counts": {cls.value: counts[cls] for cls in OutcomeClass},
        "elapsed_ms": round(elapsed_ms, 2),
        "llm_inferences": result.llm_inferences,
        "inference_cost_usd": result.inference_cost_usd,
    }
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
