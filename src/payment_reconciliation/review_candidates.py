"""Read-only suggestions for humans, never reconciliation decisions."""

from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta

from .domain.evidence import FinancialTransaction, NotificationObservation, Provider
from .domain.money import Money
from .storage.database import (
    Database,
    read_observations_from_connection,
    read_outcomes_from_connection,
    read_scoped_transactions_from_connection,
)

_WINDOW = timedelta(minutes=15)
type _Key = tuple[Provider, date, Money]


def _time(instant: datetime) -> timedelta:
    # Relative UTC times keep the window arithmetic safe at the date range limits.
    return instant - datetime(1970, 1, 1, tzinfo=UTC)


def _unique(times: list[timedelta], instant: datetime) -> bool:
    center = _time(instant)
    return bisect_right(times, center + _WINDOW) - bisect_left(times, center - _WINDOW) == 1


def review_candidates(
    database: Database,
) -> Iterator[tuple[NotificationObservation, FinancialTransaction]]:
    """Only suggest ambiguous singletons still unique in both directions."""
    with database.read_snapshot() as connection:
        observations = {o.observation_id: o for o in read_observations_from_connection(connection)}
        rows = {
            t.transaction_id: (t, scope)
            for t, scope in read_scoped_transactions_from_connection(connection)
        }
        outcomes = read_outcomes_from_connection(connection, origin="reconciliation")

    # Include new evidence since reconciliation, even if it carries a reference.
    notices: dict[_Key, list[timedelta]] = defaultdict(list)
    payments: dict[_Key, list[timedelta]] = defaultdict(list)
    unknown_scope: set[tuple[date, Money]] = set()
    missing_time: set[_Key] = set()
    for obs in observations.values():
        notices[obs.provider, obs.observed_on, obs.money].append(_time(obs.observed_at))
    for txn, scope in rows.values():
        if scope is None:
            unknown_scope.add((txn.booked_on, txn.money))
            continue
        key = (scope, txn.booked_on, txn.money)
        if txn.source_timestamp is None:
            missing_time.add(key)
        else:
            payments[key].append(_time(txn.source_timestamp))
    for index in (notices, payments):
        for times in index.values():
            times.sort()

    for result in outcomes:
        if (
            result.outcome_class != "AGGREGATE_AMBIGUOUS"
            or result.reason_code != "AGGREGATE_TOTALS_MATCH"
            or len(result.observation_ids) != 1
            or len(result.transaction_ids) != 1
        ):
            continue
        obs = observations[result.observation_ids[0]]
        txn, scope = rows[result.transaction_ids[0]]
        key = (obs.provider, obs.observed_on, obs.money)
        if (
            key == (scope, txn.booked_on, txn.money)
            and obs.reference_sha256 is None
            and txn.reference_sha256 is None
            and txn.source_timestamp is not None
            and abs(obs.observed_at - txn.source_timestamp) <= _WINDOW
            and key not in missing_time
            and (txn.booked_on, txn.money) not in unknown_scope
            and _unique(payments[key], obs.observed_at)
            and _unique(notices[key], txn.source_timestamp)
        ):
            yield obs, txn
