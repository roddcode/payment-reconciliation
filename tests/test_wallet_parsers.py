"""Unit and property tests for the versioned wallet parsers.

The rules under test are the ones documented in ``docs/SPEC.md`` §5.6: selection
needs an explicitly allowlisted emitter application (wire package plus validated
display hint) *and* a matching versioned text grammar. A display label alone, a
generic package, or the presence of an amount selects nothing. Plin is a payment
channel hosted by several banking applications, so it has no universal format:
the default registry supports it inside one bank only, the seam is proved with a
test-only synthetic bank registration, and unsupported emitters are rejected
explicitly and redacted.

Every payload here is synthetic.
"""

from __future__ import annotations

import inspect
import json
import re
from dataclasses import fields
from pathlib import Path
from typing import Final, cast

import pytest
from hypothesis import given
from hypothesis import strategies as st

from payment_reconciliation.domain import (
    DomainError,
    Money,
    Provider,
    hash_reference,
    parse_money,
)
from payment_reconciliation.parsers import (
    DEFAULT_REGISTRY,
    YAPE_FORMAT,
    YAPE_PACKAGE,
    YAPE_PARSER_VERSION,
    YAPE_SOURCE_NAME,
    FormatVersion,
    ParseRejection,
    ParseRejectionReason,
    ParseResult,
    ParsedNotification,
    ParserRegistry,
)

FIXTURES: Final = Path(__file__).resolve().parent.parent / "fixtures" / "notifications"
SPEC: Final = Path(__file__).resolve().parent.parent / "docs" / "SPEC.md"
SYNTHETIC_SECURITY_CODE: Final = "424242"
SYNTHETIC_REFERENCE: Final = "OP-SYNTH-0001"


def _fixture(*parts: str) -> str:
    return FIXTURES.joinpath(*parts).read_text(encoding="utf-8").removesuffix("\n")


def _parse(
    text: str,
    *,
    source: str = YAPE_PACKAGE,
    source_name: str = YAPE_SOURCE_NAME,
    registry: ParserRegistry = DEFAULT_REGISTRY,
) -> ParseResult:
    return registry.parse_notification(source=source, source_name=source_name, text=text)


def _parsed(result: ParseResult) -> ParsedNotification:
    assert isinstance(result, ParsedNotification)
    return result


def _rejected(result: ParseResult) -> ParseRejection:
    assert isinstance(result, ParseRejection)
    return result


# --- accepted synthetic shapes ------------------------------------------------


def test_yape_v1_amount_only_shape_is_a_parsed_observation_payload() -> None:
    parsed = _parsed(_parse(_fixture("yape", "v1", "amount-only.txt")))
    assert parsed.provider is Provider.YAPE
    assert parsed.parser_version == YAPE_PARSER_VERSION
    assert parsed.money == Money(750, "PEN")
    assert parsed.reference is None


def test_yape_v1_operation_reference_is_hashed_and_never_echoed() -> None:
    parsed = _parsed(_parse(_fixture("yape", "v1", "operation-reference.txt")))
    assert parsed.money == Money(2500, "PEN")
    assert parsed.reference == hash_reference(SYNTHETIC_REFERENCE)
    assert SYNTHETIC_REFERENCE not in repr(parsed)
    assert "Cliente" not in repr(parsed)
    assert "S/" not in repr(parsed)


def test_yape_v1_accepts_terminal_punctuation_without_changing_the_result() -> None:
    plain = _parsed(_parse(_fixture("yape", "v1", "operation-reference.txt")))
    terminated = _parsed(_parse(_fixture("yape", "v1", "terminal-punctuation.txt")))
    assert terminated == plain


@pytest.mark.parametrize(
    "fixture",
    ["amount-only.txt", "operation-reference.txt", "reference-blank.txt"],
)
def test_yape_v1_is_deterministic_across_replays(fixture: str) -> None:
    text = _fixture("yape", "v1", fixture)
    assert _parse(text) == _parse(text)


@pytest.mark.parametrize(
    "fixture",
    ["amount-only.txt", "reference-blank.txt", "security-code-only.txt"],
)
def test_yape_v1_without_a_reference_stores_no_digest(fixture: str) -> None:
    assert _parsed(_parse(_fixture("yape", "v1", fixture))).reference is None


def test_yape_v1_security_code_is_discarded_and_never_becomes_a_reference() -> None:
    parsed = _parsed(_parse(_fixture("yape", "v1", "operation-reference.txt")))
    assert parsed.reference == hash_reference(SYNTHETIC_REFERENCE)
    assert parsed.reference != hash_reference(SYNTHETIC_SECURITY_CODE)
    assert SYNTHETIC_SECURITY_CODE not in repr(parsed)


def test_identical_security_codes_on_two_events_share_no_reference() -> None:
    first = _parsed(_parse(_fixture("yape", "v1", "security-code-collision-a.txt")))
    second = _parsed(_parse(_fixture("yape", "v1", "security-code-collision-b.txt")))
    assert first.reference is None
    assert second.reference is None
    assert first.money != second.money
    assert first.reference != hash_reference(SYNTHETIC_SECURITY_CODE)
    assert second.reference != hash_reference(SYNTHETIC_SECURITY_CODE)
    assert SYNTHETIC_SECURITY_CODE not in repr(first)
    assert SYNTHETIC_SECURITY_CODE not in repr(second)


def test_parse_result_carries_no_free_form_notification_content() -> None:
    _parsed(_parse(_fixture("yape", "v1", "operation-reference.txt")))
    assert {field.name for field in fields(ParsedNotification)} == {
        "provider",
        "parser_version",
        "money",
        "reference",
    }
    assert {field.name for field in fields(ParseRejection)} == {"reason"}


def test_spec_wire_example_text_is_replayable_by_yape_v1() -> None:
    blocks = re.findall(r"```json\n(.*?)\n```", SPEC.read_text(encoding="utf-8"), re.DOTALL)
    payloads = [json.loads(block) for block in blocks]
    payload = next(item for item in payloads if "schema_version" in item)
    parsed = _parsed(
        _parse(
            cast("str", payload["text"]),
            source=cast("str", payload["source"]),
            source_name=cast("str", payload["source_name"]),
        )
    )
    assert parsed.money == Money(2500, "PEN")
    assert parsed.reference == hash_reference(SYNTHETIC_REFERENCE)


# --- emitter selection --------------------------------------------------------


@pytest.mark.parametrize(
    ("source", "source_name"),
    [
        (YAPE_PACKAGE, "Plin"),
        ("com.example.other.wallet", YAPE_SOURCE_NAME),
        ("", YAPE_SOURCE_NAME),
        (YAPE_PACKAGE, ""),
        (YAPE_PACKAGE, "Yape Peru"),
        (" " + YAPE_PACKAGE, YAPE_SOURCE_NAME),
    ],
)
def test_parser_selection_requires_the_allowlisted_emitter(
    source: str, source_name: str
) -> None:
    rejection = _rejected(
        _parse(
            _fixture("yape", "v1", "operation-reference.txt"),
            source=source,
            source_name=source_name,
        )
    )
    assert rejection.reason is ParseRejectionReason.UNKNOWN_EMITTER
    assert YAPE_PACKAGE not in repr(rejection)


def test_display_hint_matches_after_trim_and_case_fold_only() -> None:
    parsed = _parse(_fixture("yape", "v1", "amount-only.txt"), source_name=" yape ")
    assert isinstance(parsed, ParsedNotification)


def test_parser_selection_has_no_title_sender_or_channel_route() -> None:
    parameters = inspect.signature(ParserRegistry.parse_notification).parameters
    assert set(parameters) == {"self", "source", "source_name", "text"}


def test_yape_v1_rejects_a_leading_amount_outside_the_payer_shape() -> None:
    rejection = _rejected(_parse("Saldo S/ 999.00 te envió un pago por S/ 25.00"))
    assert rejection.reason is ParseRejectionReason.UNKNOWN_FORMAT
    assert "999.00" not in repr(rejection)


@pytest.mark.parametrize(
    "text",
    [
        "No es cierto que A*** te envió un pago por S/ 25.00",
        "No es cierto que Cliente S***o te envió un pago por S/ 25.00",
        "A*** te envió un pago por S/ 25.00",
        "Cliente te envió un pago por S/ 25.00",
        "Cliente S***o y luego te envió un pago por S/ 25.00",
        "Muchas gracias Cliente S***o te envió un pago por S/ 25.00",
    ],
)
def test_yape_v1_rejects_free_form_prose_before_the_fixed_phrase(text: str) -> None:
    rejection = _rejected(_parse(text))
    assert rejection.reason is ParseRejectionReason.UNKNOWN_FORMAT
    assert text not in repr(rejection)
    assert "25.00" not in repr(rejection)


def test_yape_v1_accepts_only_the_documented_masked_payer_shape() -> None:
    accepted = _parsed(_parse("Ana P***z te envió un pago por S/ 1.00"))
    assert accepted.money == Money(100, "PEN")
    rejection = _rejected(_parse("Ana Perez te envió un pago por S/ 1.00"))
    assert rejection.reason is ParseRejectionReason.UNKNOWN_FORMAT


def test_a_display_name_alone_or_generic_plin_never_selects_a_parser() -> None:
    assert Provider.PLIN.value == "plin"
    for source, source_name in (
        ("com.example.banco.plin", "Plin"),
        ("plin", "Plin"),
        ("com.bcp.innovacxion.yapeapp", "Plin"),
    ):
        rejection = _rejected(
            _parse(
                _fixture("yape", "v1", "operation-reference.txt"),
                source=source,
                source_name=source_name,
            )
        )
        assert rejection.reason is ParseRejectionReason.UNKNOWN_EMITTER


def _parse_synthetic_bank_plin(text: str) -> ParseResult | None:
    """Test-only grammar for a bank that production does not register."""
    prefix = "Banco Sintetico Plin: recibiste S/ "
    if not text.startswith(prefix):
        return None
    try:
        money = parse_money(text.removeprefix(prefix))
    except DomainError:
        return ParseRejection(ParseRejectionReason.MALFORMED_AMOUNT)
    return ParsedNotification(
        provider=Provider.PLIN,
        parser_version="plin/banco-sintetico/v1",
        money=money,
        reference=None,
    )


def test_plin_format_is_registered_per_bank_application_not_globally() -> None:
    bank_format = FormatVersion(
        provider=Provider.PLIN,
        package="com.example.banco.sintetico",
        source_name="Banco Sintetico",
        parser_version="plin/banco-sintetico/v1",
        parse=_parse_synthetic_bank_plin,
    )
    registry = ParserRegistry((bank_format,))
    text = "Banco Sintetico Plin: recibiste S/ 12.50"
    parsed = _parsed(
        registry.parse_notification(
            source="com.example.banco.sintetico",
            source_name="Banco Sintetico",
            text=text,
        )
    )
    assert parsed.provider is Provider.PLIN
    assert parsed.parser_version == "plin/banco-sintetico/v1"
    assert parsed.money == Money(1250, "PEN")
    for source, source_name in (
        ("com.example.banco.sintetico", "Plin"),
        ("com.example.otro.banco", "Banco Sintetico"),
        ("plin", "Banco Sintetico"),
    ):
        rejection = _rejected(
            registry.parse_notification(
                source=source, source_name=source_name, text=text
            )
        )
        assert rejection.reason is ParseRejectionReason.UNKNOWN_EMITTER


def _parse_synthetic_yape_v2(text: str) -> ParseResult | None:
    prefix = "YAPE V2 "
    if not text.startswith(prefix):
        return None
    return ParsedNotification(
        provider=Provider.YAPE,
        parser_version="yape/v2",
        money=Money(100, "PEN"),
        reference=None,
    )


def test_versioned_registry_prefers_the_newest_matching_version_and_falls_back() -> None:
    v2 = FormatVersion(
        provider=Provider.YAPE,
        package=YAPE_PACKAGE,
        source_name=YAPE_SOURCE_NAME,
        parser_version="yape/v2",
        parse=_parse_synthetic_yape_v2,
    )
    registry = ParserRegistry((v2, YAPE_FORMAT))
    newer = _parsed(_parse("YAPE V2 synthetic", registry=registry))
    assert newer.parser_version == "yape/v2"
    older = _parsed(
        _parse(_fixture("yape", "v1", "amount-only.txt"), registry=registry)
    )
    assert older.parser_version == YAPE_PARSER_VERSION


# --- formats reported by other projects ---------------------------------------

BBVA_PACKAGE: Final = "com.bbva.nxt_peru"


@pytest.mark.parametrize(("fixture", "minor"), [("spaced.txt", 10), ("compact.txt", 2500)])
def test_yape_v2_reads_the_reported_message_and_drops_the_security_code(
    fixture: str, minor: int
) -> None:
    parsed = _parsed(_parse(_fixture("yape", "v2", fixture)))

    assert parsed == ParsedNotification(Provider.YAPE, "yape/v2", Money(minor, "PEN"), None)


@pytest.mark.parametrize("payer", ["María de los Ángeles Qui*", "ANA PEREZ", "José O'Brien-Ruiz"])
def test_yape_v2_accepts_plausible_payer_names(payer: str) -> None:
    text = f"{payer} te envió un pago por S/ 1. El cód. de seguridad es: 000"

    assert _parsed(_parse(text)).money == Money(100, "PEN")


@pytest.mark.parametrize(
    "text",
    [
        "No es cierto que Persona Eje* te envió un pago por S/ 1. El cód. de seguridad es: 000",
        "Persona Eje* te envió un pago por S/ 1. El cód. de seguridad es: 0000",
        "Persona Eje* te envió un pago por S/ 1. El cód. de seguridad es: 000 Saldo S/ 9",
        "Persona 25 te envió un pago por S/ 1. El cód. de seguridad es: 000",
        "Yapeaste S/ 1 a Persona Eje*. El cód. de seguridad es: 000",
        "Sensitive notification content hidden",
    ],
)
def test_yape_v2_rejects_anything_beyond_the_reported_message(text: str) -> None:
    assert _rejected(_parse(text)).reason is ParseRejectionReason.UNKNOWN_FORMAT


@pytest.mark.parametrize("amount", ["1.000", "1,250.50", "0"])
def test_reported_formats_never_guess_an_amount(amount: str) -> None:
    yape = _parse(f"Persona Eje* te envió un pago por S/ {amount}. El cód. de seguridad es: 000")
    plin = _parse(
        f"PERSONA EJEMPLO te plineó S/{amount} .", source=BBVA_PACKAGE, source_name="BBVA"
    )

    assert _rejected(yape).reason is ParseRejectionReason.MALFORMED_AMOUNT
    assert _rejected(plin).reason is ParseRejectionReason.MALFORMED_AMOUNT


@pytest.mark.parametrize("source_name", ["BBVA", "BBVA Perú"])
def test_plin_bbva_v1_reads_the_reported_message(source_name: str) -> None:
    text = _fixture("plin", "bbva-v1", "received.txt")
    parsed = _parsed(_parse(text, source=BBVA_PACKAGE, source_name=source_name))

    assert parsed == ParsedNotification(Provider.PLIN, "plin/bbva/v1", Money(1680, "PEN"), None)


@pytest.mark.parametrize(
    ("source", "text"),
    [
        (YAPE_PACKAGE, "PERSONA EJEMPLO te plineó S/16.80 ."),
        (BBVA_PACKAGE, "Plineaste S/16.80 a PERSONA EJEMPLO ."),
        (BBVA_PACKAGE, "Hoy PERSONA EJEMPLO no te plineó S/16.80 ."),
        (BBVA_PACKAGE, "Persona Eje* te envió un pago por S/ 1. El cód. de seguridad es: 000"),
    ],
)
def test_plin_bbva_v1_stays_inside_its_emitter_and_message(source: str, text: str) -> None:
    source_name = YAPE_SOURCE_NAME if source == YAPE_PACKAGE else "BBVA"
    result = _parse(text, source=source, source_name=source_name)

    assert _rejected(result).reason is ParseRejectionReason.UNKNOWN_FORMAT


# --- explicit rejections ------------------------------------------------------


@pytest.mark.parametrize(
    "fixture",
    ["pago-recibido.txt", "balance-notice.txt", "amount-only.txt", "security-code.txt"],
)
def test_amount_bearing_noise_is_an_explicit_redacted_rejection(fixture: str) -> None:
    text = _fixture("unknown", fixture)
    rejection = _rejected(_parse(text))
    assert rejection.reason is ParseRejectionReason.UNKNOWN_FORMAT
    assert text not in repr(rejection)
    assert text not in str(rejection)


@pytest.mark.parametrize("text", ["", "Yape", "Pago recibido", "S/ 25.00", "  "])
def test_empty_or_label_only_text_is_never_a_payment(text: str) -> None:
    rejection = _rejected(_parse(text))
    assert rejection.reason is ParseRejectionReason.UNKNOWN_FORMAT
    if text:
        assert text not in repr(rejection)


@pytest.mark.parametrize(
    "amount", ["25.000", "25.001", "0.00", "92233720368547758.08", "25..00"]
)
def test_yape_v1_rejects_malformed_money_without_echoing_it(amount: str) -> None:
    text = f"Cliente S***o te envió un pago por S/ {amount}"
    rejection = _rejected(_parse(text))
    assert rejection.reason is ParseRejectionReason.MALFORMED_AMOUNT
    assert amount not in repr(rejection)
    assert text not in repr(rejection)


def test_yape_v1_rejects_an_unexpected_extra_line_or_wrong_order() -> None:
    base = "Cliente S***o te envió un pago por S/ 25.00"
    for text in (
        base + "\nSubtotal: S/ 25.00",
        base + "\nCódigo de seguridad: 424242\nNro. de operación: OP-SYNTH-0001",
        base + "\n\n",
    ):
        assert _rejected(_parse(text)).reason is ParseRejectionReason.UNKNOWN_FORMAT


# --- properties ---------------------------------------------------------------

_REFERENCE_ALPHABET: Final = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-"
_PAYER_NAME: Final = st.from_regex(r"[A-Z][a-z]{2,15}", fullmatch=True)
_PAYER_MASK: Final = st.from_regex(r"[A-Z]\*{2,6}[a-z]?", fullmatch=True)
_MASKED_PAYER = st.tuples(_PAYER_NAME, _PAYER_MASK).map(
    lambda parts: f"{parts[0]} {parts[1]}"
)


@given(
    minor=st.integers(min_value=1, max_value=10**12),
    payer=_MASKED_PAYER,
    reference=st.text(
        alphabet=_REFERENCE_ALPHABET, min_size=4, max_size=40
    ).filter(lambda token: token[0].isalnum()),
)
def test_synthetic_yape_v1_round_trips_amounts_and_references(
    minor: int, payer: str, reference: str
) -> None:
    amount = f"{minor // 100}.{minor % 100:02d}"
    text = f"{payer} te envió un pago por S/ {amount}\nNro. de operación: {reference}"
    parsed = _parsed(_parse(text))
    assert parsed.money == Money(minor, "PEN")
    assert parsed.reference == hash_reference(reference)


@given(
    minor=st.integers(min_value=1, max_value=10**9),
    title=st.sampled_from(
        ["Pago recibido", "Saldo disponible", "Yape", "Te enviaron", "Plin"]
    ),
)
def test_an_amount_in_noise_is_not_a_received_payment(minor: int, title: str) -> None:
    text = f"{title}: S/ {minor // 100}.{minor % 100:02d}"
    assert _rejected(_parse(text)).reason is ParseRejectionReason.UNKNOWN_FORMAT


@given(
    whole=st.integers(min_value=0, max_value=10**9),
    cents=st.integers(min_value=0, max_value=99),
    third=st.integers(min_value=0, max_value=9),
)
def test_excess_precision_is_rejected_rather_than_rounded(
    whole: int, cents: int, third: int
) -> None:
    text = f"Cliente S***o te envió un pago por S/ {whole}.{cents:02d}{third}"
    assert _rejected(_parse(text)).reason is ParseRejectionReason.MALFORMED_AMOUNT


@given(st.text(max_size=200))
def test_arbitrary_text_never_raises_and_never_invents_a_nonpositive_amount(
    text: str,
) -> None:
    result = _parse(text)
    if isinstance(result, ParsedNotification):
        assert result.money.amount_minor > 0
    else:
        assert isinstance(result, ParseRejection)
