"""Regression tests for the failure modes a finance team would never forgive.

Each test pins one way a reconciliation could be *silently* wrong, and checks that
the engine either gets it right or refuses loudly.

Vendored from tieout 0.1.0 (Apache-2.0), upstream commit
d0d9d9b2d3eeea2469f3db427fb41b38ea6a4067, ``tests/test_guarantees.py``. Local
changes: imports point at ``payment_reconciliation._tieout``; the connector-dependent
cases and their fixtures are excluded with the excluded connectors (generic CSV,
Stripe, CAMT.053), and with the ``validate_spec`` connector cross-check. Each kept
case exercises engine, money, records, spec, or report code only. See
``THIRD_PARTY_NOTICES.md``.
"""

from __future__ import annotations

import csv
import dataclasses
from datetime import date
from pathlib import Path

import pytest

from payment_reconciliation._tieout import (
    BreakReason,
    Record,
    Rule,
    RuleKind,
    Source,
    money,
    reconcile,
)
from payment_reconciliation._tieout.engine import verify_result
from payment_reconciliation._tieout.errors import InputError, InvariantError, MoneyError
from payment_reconciliation._tieout.money import (
    minor_unit_exponent,
    parse_amount,
    register_currency,
)
from payment_reconciliation._tieout.report import write_breaks_csv
from payment_reconciliation._tieout.spec import (
    AmountCondition,
    DateCondition,
    GroupSpec,
    ReferenceCondition,
    Spec,
)

DAY = date(2026, 11, 2)


def _rec(rid: str, source: str, amount: int, **kw: object) -> Record:
    kw.setdefault("value_date", DAY)
    return Record(id=rid, source=source, amount=amount, currency="USD", **kw)  # type: ignore[arg-type]


# --- 1. Exact money --------------------------------------------------------------


@pytest.mark.parametrize("code", ["USX", "XAU", "XDR", "XXX", "ABC"])
def test_unknown_or_unitless_currency_is_refused(code: str) -> None:
    with pytest.raises(MoneyError, match="unknown currency"):
        parse_amount("1.00", code)
    with pytest.raises(InputError, match="unknown currency"):
        Record(id="r", source="s", amount=1, currency=code, value_date=DAY)


def test_iso_4217_exponents_and_registration(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(money, "_EXPONENTS", dict(money._EXPONENTS))  # keep the registry clean
    assert minor_unit_exponent("ZWG") == 2  # added in amendment 177 (2024)
    assert minor_unit_exponent("XCG") == 2  # Caribbean guilder (2025)
    assert minor_unit_exponent("HRK") == 2  # withdrawn, still in old statements
    register_currency("USC", 6)
    assert parse_amount("1.000001", "USC") == 1_000_001
    with pytest.raises(MoneyError, match="refusing"):
        register_currency("JPY", 2)


@pytest.mark.parametrize(
    ("text", "kwargs", "expected"),
    [
        ("1,234,567.89", {"thousands_separator": ","}, 123456789),
        ("12,34,567.00", {"thousands_separator": ","}, 123456700),  # Indian lakh grouping
        ("1.234.567,89", {"thousands_separator": ".", "decimal_separator": ","}, 123456789),
        ("1 234,50", {"thousands_separator": " ", "decimal_separator": ","}, 123450),
    ],
)
def test_well_formed_digit_grouping(text: str, kwargs: dict[str, str], expected: int) -> None:
    assert parse_amount(text, "USD", **kwargs) == expected


@pytest.mark.parametrize(
    ("text", "kwargs"),
    [
        ("1,23", {"thousands_separator": ","}),  # a decimal comma read with wrong settings
        ("1,2345", {"thousands_separator": ","}),
        ("12,345,67", {"thousands_separator": ","}),
        (",123", {"thousands_separator": ","}),
        ("1,,234", {"thousands_separator": ","}),
        ("1.234,5,6", {"thousands_separator": ".", "decimal_separator": ","}),
        ("1,234.5,6", {"thousands_separator": ","}),
        (chr(0x661) + chr(0x660) + "." + chr(0x660) * 2, {}),  # Arabic-Indic digits
        (chr(0xFF11) + chr(0xFF10) + ".00", {}),  # full-width digits
    ],
)
def test_ambiguous_or_foreign_amounts_fail(text: str, kwargs: dict[str, str]) -> None:
    with pytest.raises(MoneyError):
        parse_amount(text, "USD", **kwargs)


# --- 2. Conservation: invariants are checked on every run ------------------------


def test_verify_result_rejects_a_tampered_result() -> None:
    left = Source.from_records("l", [_rec("l1", "l", 100)])
    right = Source.from_records("r", [_rec("r1", "r", 101)])
    rule = Rule(id="r", left="l", right="r", amount=AmountCondition(tolerance=1))
    spec = Spec(rules=(rule,))
    result = reconcile([left, right], spec)
    verify_result(result, spec)  # a genuine result passes

    bad_diff = dataclasses.replace(
        result, matches=(dataclasses.replace(result.matches[0], difference=0),)
    )
    with pytest.raises(InvariantError, match="difference is wrong"):
        verify_result(bad_diff, spec)
    dropped = dataclasses.replace(result, matches=())
    with pytest.raises(InvariantError, match="neither matched nor reported"):
        verify_result(dropped, spec)
    strict = Spec(rules=(rule.model_copy(update={"amount": AmountCondition()}),))
    with pytest.raises(InvariantError, match="exceeds tolerance"):
        verify_result(result, strict)


# --- 3. Never guess: subset claims across targets --------------------------------


def test_unique_group_is_refused_when_an_unresolved_target_could_claim_a_member() -> None:
    invoices = [_rec(i, "inv", a) for i, a in [("a", 100), ("b", 200), ("c", 300), ("e", 50)]]
    invoices.append(_rec("f", "inv", 350))
    # T1 = 150 has one grouping, {a, e}. T2 = 400 is ambiguous: {a, c} or {e, f}.
    # Both of T2's groupings need a member of T1's, so matching T1 would be a guess.
    deposits = [_rec("T1", "bank", 150), _rec("T2", "bank", 400)]
    rule = Rule(
        id="m",
        left="inv",
        right="bank",
        kind=RuleKind.MANY_TO_ONE,
        date=DateCondition(),
        group=GroupSpec(max_size=2),
    )
    result = reconcile(
        [Source.from_records("inv", invoices), Source.from_records("bank", deposits)], [rule]
    )
    assert result.matches == ()
    breaks = {item.record_id: item for item in result.breaks}
    assert breaks["T1"].reason is BreakReason.AMBIGUOUS
    assert "T2 could also claim" in breaks["T1"].detail
    assert "T2" in breaks["T1"].candidate_ids
    assert breaks["b"].reason is BreakReason.UNMATCHED


def test_unique_group_still_matches_when_no_other_target_can_use_its_members() -> None:
    invoices = [_rec(i, "inv", a) for i, a in [("a", 100), ("b", 200), ("c", 250), ("d", 250)]]
    deposits = [_rec("D1", "bank", 300), _rec("D2", "bank", 500)]
    rule = Rule(
        id="m",
        left="inv",
        right="bank",
        kind=RuleKind.MANY_TO_ONE,
        date=DateCondition(),
        group=GroupSpec(max_size=3),
    )
    result = reconcile(
        [Source.from_records("inv", invoices), Source.from_records("bank", deposits)], [rule]
    )
    assert sorted((m.left_ids, m.right_ids) for m in result.matches) == [
        (("a", "b"), ("D1",)),
        (("c", "d"), ("D2",)),
    ]


# --- 4. Determinism: input order never changes the answer ------------------------


def test_duplicate_representative_does_not_depend_on_order() -> None:
    a = _rec("s:a", "s", 100, external_id="X")
    b = _rec("s:b", "s", 100, external_id="X")
    other = Source.from_records("o", [_rec("o:1", "o", 100)])
    rule = Rule(id="r", left="s", right="o")
    first = reconcile([Source.from_records("s", [a, b]), other], [rule])
    second = reconcile([Source.from_records("s", [b, a]), other], [rule])
    assert first.matches == second.matches
    assert first.matches[0].left_ids == ("s:a",)
    assert first.breaks == second.breaks


# --- 6. Dates and time zones -----------------------------------------------------


def test_value_date_rules_do_not_use_booking_dates() -> None:
    ledger = Source.from_records("ledger", [_rec("l1", "ledger", 500)])
    bank = Source.from_records("bank", [_rec("b1", "bank", 500, value_date=None, booking_date=DAY)])
    on_value = Rule(id="v", left="ledger", right="bank", date=DateCondition(max_days=1))
    result = reconcile([ledger, bank], [on_value])
    assert result.matches == ()
    breaks = {item.record_id: item for item in result.breaks}
    assert "has no value_date" in breaks["b1"].detail

    on_booking = Rule(
        id="b",
        left="ledger",
        right="bank",
        date=DateCondition(max_days=1, field="booking_date"),
    )
    ledger_booked = Source.from_records("ledger", [_rec("l1", "ledger", 500, booking_date=DAY)])
    assert len(reconcile([ledger_booked, bank], [on_booking]).matches) == 1


# --- 7. References ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("needle", "haystack", "expected"),
    [
        ("INV-0042", "Payment for inv 0042", True),
        ("INV-0042", "REF:INV0042/2026", True),
        ("0042", "Payment INV-0042", True),
        ("7712", "Payment #77712", False),
        ("INV0042", "Payment INV00421", False),
        ("INV0042", "PREINV0042", False),
    ],
)
def test_containment_respects_token_boundaries(needle: str, haystack: str, expected: bool) -> None:
    rule = Rule(
        id="r",
        left="l",
        right="r",
        references=(ReferenceCondition(left="ref", right="description", op="left_in_right"),),
    )
    left = Source.from_records("l", [_rec("l1", "l", 100, attributes={"ref": needle})])
    right = Source.from_records("r", [_rec("r1", "r", 100, description=haystack)])
    result = reconcile([left, right], [rule])
    assert bool(result.matches) is expected
    if expected:
        assert f"right.description {haystack!r}" in " ".join(result.matches[0].explanation)


# --- 9/10. Explanations, config validation, safe reports -------------------------


def test_breaks_csv_neutralises_spreadsheet_formulas(tmp_path: Path) -> None:
    left = Source.from_records(
        "l", [_rec("l1", "l", 100, external_id='=HYPERLINK("http://x","pay")')]
    )
    right = Source.from_records("r", [_rec("r1", "r", -5, location="line 7")])
    result = reconcile([left, right], [Rule(id="r", left="l", right="r")])
    out = tmp_path / "breaks.csv"
    write_breaks_csv(result, out)
    with out.open(encoding="utf-8", newline="") as handle:
        rows = {row["record_id"]: row for row in csv.DictReader(handle)}
    assert rows["l1"]["external_id"].startswith("'=HYPERLINK")
    assert rows["r1"]["amount"] == "-0.05"  # numbers are left as numbers
    assert rows["r1"]["location"] == "line 7"
