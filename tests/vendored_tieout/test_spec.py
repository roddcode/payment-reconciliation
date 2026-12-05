"""Tests for reconciliation spec parsing and validation.

Vendored from tieout 0.1.0 (Apache-2.0), upstream commit
d0d9d9b2d3eeea2469f3db427fb41b38ea6a4067, ``tests/test_spec.py``. Local
changes: imports point at ``payment_reconciliation._tieout``; the four
``load_spec`` (YAML file) tests are excluded because this project retains only
the structured ``Spec``/``Rule`` model and does not ship YAML loading. See
``THIRD_PARTY_NOTICES.md``.
"""

from __future__ import annotations

import pytest

from payment_reconciliation._tieout.errors import SpecError
from payment_reconciliation._tieout.spec import parse_spec


def test_parse_spec_and_ordering() -> None:
    spec = parse_spec(
        {
            "version": 1,
            "sources": {
                "bank": {"format": "camt"},
                "stripe": {"format": "stripe"},
            },
            "rules": [
                {"id": "b-rule", "left": "stripe", "right": "bank", "priority": 20},
                {"id": "a-rule", "left": "stripe", "right": "bank", "priority": 20},
                {"id": "top-rule", "left": "stripe", "right": "bank", "priority": 5},
            ],
        }
    )
    assert [rule.id for rule in spec.ordered_rules()] == ["top-rule", "a-rule", "b-rule"]
    assert spec.digest().startswith("sha256:")
    assert spec.digest() == parse_spec(spec.model_dump()).digest()


@pytest.mark.parametrize(
    "payload",
    [
        # Unknown key forbidden
        {
            "version": 1,
            "unknown_field": True,
            "rules": [{"id": "r1", "left": "a", "right": "b"}],
        },
        # left == right
        {"version": 1, "rules": [{"id": "r1", "left": "a", "right": "a"}]},
        # min_days > max_days
        {
            "version": 1,
            "rules": [
                {
                    "id": "r1",
                    "left": "a",
                    "right": "b",
                    "date": {"min_days": 5, "max_days": 1},
                }
            ],
        },
        # group on one_to_one
        {
            "version": 1,
            "rules": [
                {
                    "id": "r1",
                    "left": "a",
                    "right": "b",
                    "kind": "one_to_one",
                    "group": {"by": "payout_id"},
                }
            ],
        },
        # unkeyed grouping without date window
        {
            "version": 1,
            "rules": [
                {
                    "id": "r1",
                    "left": "a",
                    "right": "b",
                    "kind": "many_to_one",
                }
            ],
        },
        # undeclared source when sources section is populated
        {
            "version": 1,
            "sources": {"a": {"format": "csv"}},
            "rules": [{"id": "r1", "left": "a", "right": "b"}],
        },
        # duplicate rule id
        {
            "version": 1,
            "rules": [
                {"id": "r1", "left": "a", "right": "b"},
                {"id": "r1", "left": "a", "right": "b"},
            ],
        },
    ],
)
def test_parse_spec_validation_errors(payload: dict[str, object]) -> None:
    with pytest.raises(SpecError):
        parse_spec(payload)
