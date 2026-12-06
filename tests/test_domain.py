"""Unit and property tests for the domain slice.

The domain owns what the vendored engine deliberately does not: strict policy
around the one money implementation (canonical decimal text, PEN for v0.1, the
signed SQLite integer range), UTC instants and the separate observed calendar
date, the five typed identities and their single derivations, hash-only
references, and three independent evidence models with no confirmation flag.

Every fixture value here is synthetic.
"""

from __future__ import annotations

import decimal
import hashlib
import re
from dataclasses import fields
from datetime import date, datetime, timedelta, timezone
from typing import Final

import pytest
from hypothesis import given
from hypothesis import strategies as st

from payment_reconciliation.domain import (
    MAX_MINOR_UNITS,
    MIN_MINOR_UNITS,
    DeliveryId,
    DomainError,
    FinancialTransaction,
    Money,
    NotificationObservation,
    Obligation,
    ObservationId,
    Provider,
    TransactionId,
    checked_minor_units,
    derive_delivery_id,
    derive_observation_id,
    derive_transaction_id,
    derive_transport_scope,
    ensure_utc,
    format_utc,
    hash_reference,
    new_obligation_id,
    new_source_event_id,
    parse_money,
    parse_utc,
    reported_calendar_date,
)

UTC: Final = timezone.utc
DEVICE: Final = "device-synthetic-1"
EVENT: Final = "evt-synthetic-0001"
EVENT_ID: Final = new_source_event_id(EVENT)
DELIVERY_ID: Final = derive_delivery_id(DEVICE, EVENT_ID)
OBSERVATION_ID: Final = derive_observation_id(DELIVERY_ID)
STATEMENT: Final = "stmt_" + "a" * 32
OBSERVED_AT: Final = datetime(2026, 1, 15, 14, 32, 7, tzinfo=UTC)
RECEIVED_AT: Final = datetime(2026, 1, 15, 14, 32, 9, tzinfo=UTC)
OBSERVED_ON: Final = date(2026, 1, 15)
_FIXED_CODE: Final = re.compile(r"[a-z_]+")


# --- money -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "minor"),
    [
        ("25.00", 2500),
        ("0.01", 1),
        ("1234.5", 123450),
        ("00012.30", 1230),
        ("1", 100),
        ("92233720368547758.07", MAX_MINOR_UNITS),
    ],
)
def test_money_parses_exact_minor_units(text: str, minor: int) -> None:
    money = parse_money(text)
    assert money == Money(minor, "PEN")
    assert money.amount_minor == minor
    assert money.currency == "PEN"


@pytest.mark.parametrize(
    "text",
    [
        "",
        " ",
        " 25.00",
        "25.00 ",
        "+25.00",
        "-25.00",
        "25,00",
        "1,234.00",
        "25.000",
        "25.",
        ".50",
        "1e3",
        "NaN",
        "Infinity",
        "25..00",
        "25.0.0",
        "٥.٠٠",
    ],
)
def test_money_rejects_text_outside_the_canonical_decimal(text: str) -> None:
    with pytest.raises(DomainError) as excinfo:
        parse_money(text)
    # A rejection carries a fixed identifier, never the submitted value.
    assert _FIXED_CODE.fullmatch(str(excinfo.value)) is not None
    assert str(excinfo.value) == excinfo.value.code


@pytest.mark.parametrize("text", ["0", "0.00", "00.0"])
def test_money_requires_a_strictly_positive_amount(text: str) -> None:
    with pytest.raises(DomainError) as excinfo:
        parse_money(text)
    assert excinfo.value.code == "amount_positive_required"


def test_money_rejects_an_amount_above_the_sqlite_integer_range() -> None:
    with pytest.raises(DomainError) as excinfo:
        parse_money("92233720368547758.08")
    assert excinfo.value.code == "amount_out_of_range"


@pytest.mark.parametrize(
    ("amount", "currency", "code"),
    [
        (2500, "USD", "currency_unsupported"),
        (2500, "pen", "currency_not_canonical"),
        (2500, "PES", "currency_invalid"),
        (0, "PEN", "amount_positive_required"),
        (-1, "PEN", "amount_positive_required"),
        (MAX_MINOR_UNITS + 1, "PEN", "amount_out_of_range"),
    ],
)
def test_money_enforces_the_v01_currency_policy(
    amount: int, currency: str, code: str
) -> None:
    with pytest.raises(DomainError) as excinfo:
        Money(amount, currency)
    assert excinfo.value.code == code


def test_money_never_accepts_a_float_or_a_boolean() -> None:
    with pytest.raises(DomainError) as float_error:
        Money(25.0, "PEN")  # type: ignore[arg-type]
    assert float_error.value.code == "amount_not_integer"
    with pytest.raises(DomainError) as bool_error:
        Money(True, "PEN")
    assert bool_error.value.code == "amount_not_integer"


def test_signed_minor_units_cover_the_exact_sqlite_integer_range() -> None:
    assert checked_minor_units(MIN_MINOR_UNITS) == MIN_MINOR_UNITS
    assert checked_minor_units(MAX_MINOR_UNITS) == MAX_MINOR_UNITS
    for value in (MIN_MINOR_UNITS - 1, MAX_MINOR_UNITS + 1):
        with pytest.raises(DomainError) as excinfo:
            checked_minor_units(value)
        assert excinfo.value.code == "amount_out_of_range"


def test_parse_money_is_exact_under_a_low_precision_caller_context() -> None:
    default_context = decimal.getcontext()
    default_precision = default_context.prec
    with decimal.localcontext() as caller:
        caller.prec = 4
        caller.rounding = decimal.ROUND_DOWN
        caller.traps[decimal.Inexact] = True
        caller.traps[decimal.Rounded] = True

        assert parse_money("123.45").amount_minor == 12345
        assert parse_money("92233720368547758.07").amount_minor == MAX_MINOR_UNITS
        assert decimal.getcontext() is caller
        assert caller.prec == 4
        assert caller.rounding == decimal.ROUND_DOWN
        assert caller.traps[decimal.Inexact]
        assert caller.traps[decimal.Rounded]

        with pytest.raises(DomainError) as excinfo:
            parse_money("92233720368547758.08")
        assert excinfo.value.code == "amount_out_of_range"
        assert decimal.getcontext() is caller
        assert caller.prec == 4
        assert caller.traps[decimal.Inexact]

    assert decimal.getcontext() is default_context
    assert decimal.getcontext().prec == default_precision


def test_parse_money_never_rounds_an_out_of_range_or_fractional_value() -> None:
    with decimal.localcontext() as caller:
        caller.prec = 4
        with pytest.raises(DomainError) as out_of_range:
            parse_money("92233720368547758.09")
        assert out_of_range.value.code == "amount_out_of_range"
        with pytest.raises(DomainError) as fractional:
            parse_money("123.45000000000000000000000000001")
        assert fractional.value.code == "amount_format"
        assert decimal.getcontext() is caller
        assert caller.prec == 4


@given(st.integers(min_value=1, max_value=MAX_MINOR_UNITS))
def test_parse_money_round_trips_every_positive_minor_unit(minor: int) -> None:
    text = f"{minor // 100}.{minor % 100:02d}"
    assert parse_money(text).amount_minor == minor


@given(
    st.integers(min_value=0, max_value=10**12),
    st.integers(min_value=0, max_value=99),
    st.integers(min_value=0, max_value=9),
)
def test_parse_money_never_rounds_a_third_decimal(
    whole: int, cents: int, third: int
) -> None:
    with pytest.raises(DomainError):
        parse_money(f"{whole}.{cents:02d}{third}")


@given(st.floats(allow_nan=False, allow_infinity=False))
def test_money_never_accepts_a_float_property(value: float) -> None:
    with pytest.raises(DomainError):
        Money(value, "PEN")  # type: ignore[arg-type]


# --- timestamps and calendar dates --------------------------------------------


def test_utc_instant_parses_and_formats_canonically() -> None:
    assert parse_utc("2026-01-15T14:32:07Z") == OBSERVED_AT
    assert parse_utc("2026-01-15T14:32:07.123456Z").microsecond == 123456
    assert format_utc(OBSERVED_AT) == "2026-01-15T14:32:07Z"
    assert format_utc(parse_utc("2026-01-15T14:32:07.000001Z")) == (
        "2026-01-15T14:32:07.000001Z"
    )


@pytest.mark.parametrize(
    "text",
    [
        "",
        "2026-01-15T14:32:07",
        "2026-01-15T14:32:07+00:00",
        "2026-01-15 14:32:07Z",
        "2026-01-15T14:32:07z",
        "2026-02-30T00:00:00Z",
        "2026-1-5T00:00:00Z",
        "2026-01-15T24:00:00Z",
        "2026-01-15T14:32:07.1234567Z",
    ],
)
def test_utc_instant_rejects_anything_but_the_documented_shape(text: str) -> None:
    with pytest.raises(DomainError) as excinfo:
        parse_utc(text)
    assert _FIXED_CODE.fullmatch(str(excinfo.value)) is not None


def test_aware_datetimes_are_normalized_and_naive_ones_are_rejected() -> None:
    shifted = datetime(2026, 1, 15, 0, 30, tzinfo=timezone(timedelta(hours=5)))
    assert ensure_utc(shifted) == datetime(2026, 1, 14, 19, 30, tzinfo=UTC)
    with pytest.raises(DomainError) as excinfo:
        ensure_utc(datetime(2026, 1, 15, 0, 30))  # noqa: DTZ001
    assert excinfo.value.code == "timestamp_not_aware"


def test_observed_on_is_the_reported_calendar_date_not_a_converted_instant() -> None:
    # A late reported instant keeps its own date; normalization is a separate step.
    assert reported_calendar_date("2026-01-15T23:59:59Z") == OBSERVED_ON
    shifted = datetime(2026, 1, 15, 0, 30, tzinfo=timezone(timedelta(hours=5)))
    assert ensure_utc(shifted).date() == date(2026, 1, 14)
    with pytest.raises(DomainError):
        reported_calendar_date("2026-02-30T00:00:00Z")


@given(
    st.datetimes(
        min_value=datetime(2000, 1, 1),  # noqa: DTZ001
        max_value=datetime(2100, 1, 1),  # noqa: DTZ001
        timezones=st.just(UTC),
    )
)
def test_utc_formatting_and_parsing_round_trip(moment: datetime) -> None:
    formatted = format_utc(moment)
    assert formatted.endswith("Z")
    assert parse_utc(formatted) == moment
    assert ensure_utc(moment).utcoffset() == timedelta(0)


# --- identities ---------------------------------------------------------------


def test_delivery_identity_follows_the_locked_v1_preimage() -> None:
    digest = hashlib.sha256(DEVICE.encode("utf-8")).hexdigest()
    preimage = b"v1\x1f" + digest.encode("ascii") + b"\x1f" + EVENT.encode("ascii")
    assert derive_transport_scope(DEVICE) == "android-message487/" + digest[:16]
    delivery_id = derive_delivery_id(DEVICE, EVENT_ID)
    assert delivery_id == "dlv_" + hashlib.sha256(preimage).hexdigest()[:32]
    assert derive_observation_id(delivery_id) == (
        "obs_" + hashlib.sha256(delivery_id.encode("utf-8")).hexdigest()[:32]
    )


def test_replay_reuses_its_identity_but_a_new_event_never_does() -> None:
    first = derive_delivery_id(DEVICE, EVENT_ID)
    assert derive_delivery_id(DEVICE, EVENT_ID) == first
    assert derive_observation_id(first) == derive_observation_id(first)
    assert derive_delivery_id(DEVICE, new_source_event_id(EVENT + "x")) != first
    assert derive_delivery_id(DEVICE + "x", EVENT_ID) != first


def test_two_events_with_identical_content_are_still_two_deliveries() -> None:
    first = derive_delivery_id(DEVICE, new_source_event_id("evt-a"))
    second = derive_delivery_id(DEVICE, new_source_event_id("evt-b"))
    assert first != second
    assert derive_observation_id(first) != derive_observation_id(second)


def test_identity_contains_no_raw_device_identifier() -> None:
    scope = derive_transport_scope(DEVICE)
    delivery_id = derive_delivery_id(DEVICE, EVENT_ID)
    assert DEVICE not in scope
    assert DEVICE not in delivery_id
    assert EVENT not in delivery_id


@pytest.mark.parametrize("device", ["", "d" * 129])
def test_identity_rejects_an_invalid_device_identifier(device: str) -> None:
    with pytest.raises(DomainError) as excinfo:
        derive_delivery_id(device, EVENT_ID)
    assert _FIXED_CODE.fullmatch(str(excinfo.value)) is not None


@pytest.mark.parametrize("event", ["", "a" * 129, "bad id", "evt/1", "évent"])
def test_identity_rejects_an_invalid_source_event_identifier(event: str) -> None:
    with pytest.raises(DomainError) as excinfo:
        new_source_event_id(event)
    assert excinfo.value.code == "source_event_id_invalid"


def test_transaction_identity_derives_from_statement_and_row() -> None:
    expected = "txn_" + hashlib.sha256(f"{STATEMENT}:3".encode("utf-8")).hexdigest()[:32]
    assert derive_transaction_id(STATEMENT, 3) == expected
    with pytest.raises(DomainError):
        derive_transaction_id(STATEMENT, 0)
    with pytest.raises(DomainError):
        derive_transaction_id("stmt_not-hex", 1)


def test_obligation_identity_is_opaque_and_bounded() -> None:
    assert new_obligation_id("obl-synthetic-1") == "obl-synthetic-1"
    for invalid in ("", "o" * 65):
        with pytest.raises(DomainError) as excinfo:
            new_obligation_id(invalid)
        assert excinfo.value.code == "obligation_id_invalid"


_EVENT_ALPHABET: Final = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.:-"


@given(
    st.text(alphabet=_EVENT_ALPHABET, min_size=1, max_size=128),
    st.text(min_size=1, max_size=128),
)
def test_delivery_identity_is_deterministic_for_each_device_scope(
    event: str, device: str
) -> None:
    event_id = new_source_event_id(event)
    delivery_id = derive_delivery_id(device, event_id)
    assert delivery_id == derive_delivery_id(device, event_id)
    assert delivery_id.startswith("dlv_")
    assert len(delivery_id) == 36
    scope = derive_transport_scope(device)
    assert scope.startswith("android-message487/")
    assert len(scope) == len("android-message487/") + 16


# --- references ---------------------------------------------------------------


@pytest.mark.parametrize("raw", [None, "", " ", "\t\n  "])
def test_blank_references_are_null_and_never_hashed(raw: str | None) -> None:
    assert hash_reference(raw) is None
    assert hash_reference(raw) != hashlib.sha256(b"").hexdigest()


def test_reference_normalization_is_shared_by_both_channels() -> None:
    assert hash_reference("  op-1  ") == hash_reference("OP-1")
    assert hash_reference("ab \t cd") == hash_reference("AB CD")
    assert hash_reference("OP-1") != hash_reference("OP-2")
    digest = hash_reference("OP-1")
    assert digest is not None
    assert re.fullmatch(r"[0-9a-f]{64}", digest) is not None


@given(
    st.text(alphabet="AbC019-", min_size=1, max_size=40),
    st.text(alphabet=" \t", min_size=0, max_size=4),
    st.text(alphabet=" \t", min_size=0, max_size=4),
)
def test_reference_hashing_ignores_padding_whitespace(
    token: str, leading: str, trailing: str
) -> None:
    assert hash_reference(leading + token + trailing) == hash_reference(token)


# --- evidence models ----------------------------------------------------------


def _observation(
    observed_at: datetime | None = None,
    *,
    observation_id: ObservationId | None = None,
    delivery_id: DeliveryId | None = None,
) -> NotificationObservation:
    delivery = delivery_id if delivery_id is not None else DELIVERY_ID
    identifier = (
        observation_id if observation_id is not None else derive_observation_id(delivery)
    )
    return NotificationObservation(
        observation_id=identifier,
        delivery_id=delivery,
        provider=Provider.YAPE,
        parser_version="yape/v1",
        money=Money(2500, "PEN"),
        observed_on=OBSERVED_ON,
        observed_at=observed_at or OBSERVED_AT,
        received_at=RECEIVED_AT,
        source_timestamp=None,
        reference_sha256=hash_reference("OP-SYNTH-0001"),
    )


def _transaction(
    *, transaction_id: TransactionId | None = None, row_number: int = 1
) -> FinancialTransaction:
    return FinancialTransaction(
        transaction_id=(
            transaction_id
            if transaction_id is not None
            else derive_transaction_id(STATEMENT, row_number)
        ),
        statement_id=STATEMENT,
        row_number=row_number,
        money=Money(2500, "PEN"),
        booked_on=OBSERVED_ON,
        reference_sha256=hash_reference("OP-SYNTH-0001"),
        source_timestamp=None,
    )


def _obligation() -> Obligation:
    return Obligation(
        obligation_id=new_obligation_id("obl-synthetic-1"),
        money=Money(2500, "PEN"),
        created_at=RECEIVED_AT,
        due_on=date(2026, 1, 31),
        reference_sha256=None,
    )


def test_evidence_identities_are_accepted_when_they_match_their_derivation() -> None:
    observation = _observation()
    transaction = _transaction()
    assert observation.observation_id == derive_observation_id(observation.delivery_id)
    assert transaction.transaction_id == derive_transaction_id(
        transaction.statement_id, transaction.row_number
    )


def test_observation_id_must_match_its_delivery_identity() -> None:
    other_delivery = derive_delivery_id(
        "other-device-synthetic", new_source_event_id("evt-other-device")
    )
    other_observation_id = derive_observation_id(other_delivery)
    with pytest.raises(DomainError) as excinfo:
        _observation(observation_id=other_observation_id, delivery_id=DELIVERY_ID)
    assert excinfo.value.code == "observation_id_mismatch"
    assert str(excinfo.value) == "observation_id_mismatch"
    assert other_observation_id.startswith("obs_")


def test_transaction_id_must_match_statement_and_row() -> None:
    other_row_id = derive_transaction_id(STATEMENT, 2)
    with pytest.raises(DomainError) as excinfo:
        _transaction(transaction_id=other_row_id, row_number=1)
    assert excinfo.value.code == "transaction_id_mismatch"
    assert str(excinfo.value) == "transaction_id_mismatch"
    assert other_row_id.startswith("txn_")


def test_evidence_models_store_the_schema_columns_and_no_confirmation_flag() -> None:
    forbidden = {
        "confirmed",
        "corroborated",
        "matched",
        "settled",
        "auto_confirmed",
        "amount_minor",
        "text",
        "payer",
        "security_code",
        "sender",
        "title",
        "channel_id",
        "device_code",
        "source",
        "source_name",
    }
    assert {field.name for field in fields(NotificationObservation)} == {
        "observation_id",
        "delivery_id",
        "provider",
        "parser_version",
        "money",
        "reference_sha256",
        "source_timestamp",
        "observed_on",
        "observed_at",
        "received_at",
    }
    assert {field.name for field in fields(FinancialTransaction)} == {
        "transaction_id",
        "statement_id",
        "row_number",
        "money",
        "booked_on",
        "reference_sha256",
        "source_timestamp",
    }
    assert {field.name for field in fields(Obligation)} == {
        "obligation_id",
        "money",
        "created_at",
        "due_on",
        "reference_sha256",
    }
    for model in (NotificationObservation, FinancialTransaction, Obligation):
        assert {field.name for field in fields(model)}.isdisjoint(forbidden)


def test_evidence_sources_never_link_to_or_derive_each_other() -> None:
    observation = _observation()
    transaction = _transaction()
    obligation = _obligation()
    assert observation.observation_id.startswith("obs_")
    assert _transaction().transaction_id.startswith("txn_")
    assert str(observation.delivery_id) != str(observation.observation_id)
    assert not hasattr(observation, "transaction_id")
    assert not hasattr(transaction, "observation_id")
    assert not hasattr(transaction, "delivery_id")
    assert not hasattr(obligation, "transaction_id")
    assert transaction.reference_sha256 == observation.reference_sha256


def test_observation_normalizes_aware_timestamps_and_keeps_missing_ones_null() -> None:
    shifted = datetime(2026, 1, 15, 19, 32, 7, tzinfo=timezone(timedelta(hours=5)))
    observation = _observation(observed_at=shifted)
    assert observation.observed_at == OBSERVED_AT
    assert observation.source_timestamp is None
    assert observation.received_at.utcoffset() == timedelta(0)
    with pytest.raises(DomainError):
        _observation(observed_at=datetime(2026, 1, 15, 14, 32, 7))  # noqa: DTZ001


def test_models_reject_a_datetime_where_a_calendar_date_belongs() -> None:
    with pytest.raises(DomainError):
        NotificationObservation(
            observation_id=OBSERVATION_ID,
            delivery_id=derive_delivery_id(DEVICE, EVENT_ID),
            provider=Provider.YAPE,
            parser_version="yape/v1",
            money=Money(2500, "PEN"),
            observed_on=datetime(2026, 1, 15, 12, 0, tzinfo=UTC),
            observed_at=OBSERVED_AT,
            received_at=RECEIVED_AT,
        )


def test_models_reject_a_clear_text_or_malformed_reference() -> None:
    with pytest.raises(DomainError) as excinfo:
        NotificationObservation(
            observation_id=OBSERVATION_ID,
            delivery_id=derive_delivery_id(DEVICE, EVENT_ID),
            provider=Provider.YAPE,
            parser_version="yape/v1",
            money=Money(2500, "PEN"),
            observed_on=OBSERVED_ON,
            observed_at=OBSERVED_AT,
            received_at=RECEIVED_AT,
            reference_sha256="OP-SYNTH-0001",  # type: ignore[arg-type]
        )
    assert excinfo.value.code == "reference_digest_invalid"


def test_models_require_a_typed_provider_and_a_matching_identity_shape() -> None:
    with pytest.raises(DomainError) as provider_error:
        NotificationObservation(
            observation_id=OBSERVATION_ID,
            delivery_id=derive_delivery_id(DEVICE, EVENT_ID),
            provider="yape",  # type: ignore[arg-type]
            parser_version="yape/v1",
            money=Money(2500, "PEN"),
            observed_on=OBSERVED_ON,
            observed_at=OBSERVED_AT,
            received_at=RECEIVED_AT,
        )
    assert provider_error.value.code == "provider_invalid"
    with pytest.raises(DomainError) as id_error:
        NotificationObservation(
            observation_id=ObservationId(derive_delivery_id(DEVICE, EVENT_ID)),
            delivery_id=derive_delivery_id(DEVICE, EVENT_ID),
            provider=Provider.YAPE,
            parser_version="yape/v1",
            money=Money(2500, "PEN"),
            observed_on=OBSERVED_ON,
            observed_at=OBSERVED_AT,
            received_at=RECEIVED_AT,
        )
    assert id_error.value.code == "observation_id_invalid"


def test_financial_transaction_and_obligation_validate_their_own_bounds() -> None:
    transaction = _transaction()
    assert transaction.booked_on == OBSERVED_ON
    assert transaction.source_timestamp is None
    obligation = _obligation()
    assert obligation.due_on == date(2026, 1, 31)
    with pytest.raises(DomainError):
        FinancialTransaction(
            transaction_id=TransactionId("txn_" + "c" * 32),
            statement_id=STATEMENT,
            row_number=0,
            money=Money(2500, "PEN"),
            booked_on=OBSERVED_ON,
        )
    with pytest.raises(DomainError):
        Obligation(
            obligation_id=new_obligation_id("obl-synthetic-1"),
            money=Money(2500, "PEN"),
            created_at=datetime(2026, 1, 15, 14, 32, 9),  # noqa: DTZ001
        )


def test_domain_models_are_not_the_engine_record() -> None:
    import payment_reconciliation.domain as domain
    from payment_reconciliation._tieout import Record

    assert not hasattr(domain, "Record")
    assert not isinstance(_observation(), Record)
