"""Original regressions for the vendored engine and for the installed package.

The vendored modules are upstream tieout 0.1.0 code, so their behavioural
guarantees travel with the upstream suite in ``tests/vendored_tieout/``. This
file covers only what vendoring adds to this project:

* an installed ``payment_reconciliation`` that needs, declares, and imports no
  external ``tieout`` distribution, while still shipping its Apache-2.0 licence;
* the four contract cases the application's reconciliation layer will build on:
  an equal 2x2 cohort that stays ambiguous, a 1:1 match gated on an independent
  reference, both grouping directions, and the boundary where arithmetic is not
  yet evidence.

The fixtures here are synthetic: PEN amounts that never existed as money.
"""

from __future__ import annotations

import importlib
import importlib.metadata
import importlib.util
import re
from datetime import date
from pathlib import Path
from typing import Final

import pytest

from payment_reconciliation._tieout import (
    BreakReason,
    Record,
    Rule,
    RuleKind,
    Source,
    reconcile,
)
from payment_reconciliation._tieout.engine import ENGINE_VERSION
from payment_reconciliation._tieout.spec import DateCondition, GroupSpec, ReferenceCondition

DISTRIBUTION: Final = "payment-reconciliation"
VENDORED_PACKAGE: Final = "payment_reconciliation._tieout"
REPO_ROOT: Final = Path(__file__).resolve().parent.parent
SOURCE_ROOT: Final = REPO_ROOT / "src" / "payment_reconciliation"
DAY: Final = date(2026, 5, 1)
PEN: Final = "PEN"
REQUIRED: Final = 2500
TEN: Final = 1000
FIFTEEN: Final = 1500
_TOP_LEVEL_TIEOUT_IMPORT: Final = re.compile(r"^\s*(?:from|import)\s+tieout\b", re.MULTILINE)


def _record(
    record_id: str,
    source: str,
    amount: int,
    *,
    reference: str | None = None,
    value_date: date = DAY,
    currency: str = PEN,
) -> Record:
    attributes = {} if reference is None else {"reference": reference}
    return Record(
        id=record_id,
        source=source,
        amount=amount,
        currency=currency,
        value_date=value_date,
        attributes=attributes,
    )


def _sources(*groups: list[Record]) -> list[Source]:
    """One source per group, named after the records it holds."""
    return [Source.from_records(group[0].source, group) for group in groups]


# --- the vendor boundary ---------------------------------------------------------


def test_installed_package_needs_no_external_tieout() -> None:
    assert importlib.util.find_spec("tieout") is None, "an external tieout import path exists"
    with pytest.raises(importlib.metadata.PackageNotFoundError):
        importlib.metadata.distribution("tieout")

    declared = importlib.metadata.requires(DISTRIBUTION) or ()
    externals = [item for item in declared if re.match(r"^\s*tieout\s*[<>=!~;\[]", item)]
    assert externals == [], f"the distribution still declares {externals}"


def test_no_project_module_imports_a_top_level_tieout() -> None:
    offenders: list[str] = []
    for path in sorted(SOURCE_ROOT.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if _TOP_LEVEL_TIEOUT_IMPORT.search(text):
            offenders.append(str(path.relative_to(REPO_ROOT)))
    assert offenders == []


def test_vendored_license_ships_with_the_package() -> None:
    vendored = importlib.import_module(VENDORED_PACKAGE)
    assert vendored.__file__ is not None
    license_text = (Path(vendored.__file__).parent / "LICENSE").read_text(encoding="utf-8")
    assert "Apache License" in license_text
    assert "Version 2.0" in license_text


def test_engine_version_is_declared_not_probed_from_installed_metadata() -> None:
    engine = importlib.import_module(f"{VENDORED_PACKAGE}.engine")
    assert engine.__file__ is not None
    assert "importlib.metadata" not in Path(engine.__file__).read_text(encoding="utf-8")
    assert ENGINE_VERSION == "0.1.0"


# --- engine behaviour the application layer relies on -----------------------------


def test_equal_amount_2x2_without_a_reference_stays_ambiguous() -> None:
    """Two equal observations against two equal rows: never an arbitrary pairing."""
    observations = [
        _record("obs_1", "observation", REQUIRED),
        _record("obs_2", "observation", REQUIRED),
    ]
    transactions = [
        _record("txn_1", "transaction", REQUIRED),
        _record("txn_2", "transaction", REQUIRED),
    ]
    rule = Rule(id="same-day", left="observation", right="transaction", date=DateCondition())

    result = reconcile(_sources(observations, transactions), [rule])

    assert result.matches == ()
    breaks = {item.record_id: item for item in result.breaks}
    assert set(breaks) == {"obs_1", "obs_2", "txn_1", "txn_2"}
    assert {item.reason for item in breaks.values()} == {BreakReason.AMBIGUOUS}
    assert breaks["obs_1"].candidate_ids == ("txn_1", "txn_2")
    assert breaks["txn_1"].candidate_ids == ("obs_1", "obs_2")
    assert "equally good" in breaks["obs_1"].detail


def test_one_to_one_is_gated_on_the_independent_reference() -> None:
    """A shared reference settles 1:1; a different one matches nothing."""
    observations = [_record("obs_1", "observation", REQUIRED, reference="YP-8842")]
    agreeing = [_record("txn_1", "transaction", REQUIRED, reference="YP-8842")]
    diverging = [_record("txn_1", "transaction", REQUIRED, reference="YP-9999")]
    rule = Rule(
        id="reference",
        left="observation",
        right="transaction",
        references=(ReferenceCondition(left="reference", right="reference"),),
    )

    matched = reconcile(_sources(observations, agreeing), [rule])
    assert [(match.left_ids, match.right_ids) for match in matched.matches] == [
        (("obs_1",), ("txn_1",))
    ]
    assert matched.breaks == ()

    unmatched = reconcile(_sources(observations, diverging), [rule])
    assert unmatched.matches == ()
    assert {item.record_id: item.reason for item in unmatched.breaks} == {
        "obs_1": BreakReason.UNMATCHED,
        "txn_1": BreakReason.UNMATCHED,
    }


def test_group_directions_one_to_many_and_many_to_one() -> None:
    """25.00 against 10.00 + 15.00 matches in both directions, as a group only."""
    one_side = [_record("obs_1", "observation", REQUIRED)]
    many_side = [
        _record("txn_1", "transaction", TEN),
        _record("txn_2", "transaction", FIFTEEN),
    ]
    one_to_many = Rule(
        id="one-to-many",
        left="observation",
        right="transaction",
        kind=RuleKind.ONE_TO_MANY,
        date=DateCondition(),
        group=GroupSpec(max_size=2),
    )
    many_to_one = Rule(
        id="many-to-one",
        left="transaction",
        right="observation",
        kind=RuleKind.MANY_TO_ONE,
        date=DateCondition(),
        group=GroupSpec(max_size=2),
    )

    outward = reconcile(_sources(one_side, many_side), [one_to_many])
    assert [(match.left_ids, match.right_ids) for match in outward.matches] == [
        (("obs_1",), ("txn_1", "txn_2"))
    ]
    assert outward.breaks == ()

    inward = reconcile(_sources(many_side, one_side), [many_to_one])
    assert [(match.left_ids, match.right_ids) for match in inward.matches] == [
        (("txn_1", "txn_2"), ("obs_1",))
    ]
    assert inward.breaks == ()


def test_reference_free_one_to_one_is_arithmetic_not_confirmation() -> None:
    """The engine pairs a reference-free 1x1, so its match can never be evidence.

    ``docs/SPEC.md`` §8.1 rule 6 requires a unique mutual reference before an
    observation is settled, precisely because this pairing exists. The test pins
    the boundary: the engine reports the pairing and explains it by amount alone,
    with no reference line to mistake for corroboration.
    """
    observations = [_record("obs_1", "observation", REQUIRED)]
    transactions = [_record("txn_1", "transaction", REQUIRED)]
    rule = Rule(id="arithmetic", left="observation", right="transaction", date=DateCondition())

    result = reconcile(_sources(observations, transactions), [rule])

    assert len(result.matches) == 1
    explanation = result.matches[0].explanation
    assert any(line.startswith("amount:") for line in explanation)
    assert not any(line.startswith("reference:") for line in explanation)
    assert result.breaks == ()
