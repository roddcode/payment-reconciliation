"""Idempotent statement import tests.

The importer is a local operation with a deterministic result: one atomic
transaction per exact file, statement identity from the file bytes, row identity
from the 1-based data row, no content deduplication (identical rows stay two
transactions), and all-or-nothing rejection of a file with any bad row. Every
fixture is synthetic; the assertions check the database through the public
importer and the storage readers, never through the parser's internals.
"""

from __future__ import annotations

import hashlib
import sqlite3
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Final, cast

import pytest

from payment_reconciliation.domain import Provider, hash_reference
from payment_reconciliation.ingestion import CsvStatementError, import_statement
from payment_reconciliation.storage import (
    Database,
    read_statements,
    read_transactions,
)

REPO_ROOT: Final = Path(__file__).resolve().parent.parent
STATEMENTS: Final = REPO_ROOT / "fixtures" / "statements" / "v1"
MAY_CSV: Final = STATEMENTS / "may-2026.csv"
DUPLICATE_CSV: Final = STATEMENTS / "duplicate-rows.csv"
BAD_AMOUNT_CSV: Final = STATEMENTS / "bad-amount.csv"
UNKNOWN_SCOPE_CSV: Final = STATEMENTS / "unknown-provider-scope.csv"

RECEIVED_AT: Final = datetime(2026, 5, 2, 12, 0, 0, tzinfo=UTC)


@pytest.fixture()
def database(tmp_path: Path) -> Database:
    instance = Database(tmp_path / "payrecon.sqlite3")
    instance.initialize()
    return instance


def _csv(rows: tuple[str, ...], header: str = "date,amount,currency") -> bytes:
    return ("\n".join((header, *rows)) + "\n").encode()


def _statement_id(raw: bytes) -> str:
    return "stmt_" + hashlib.sha256(raw).hexdigest()[:32]


def _count(database: Database, table: str) -> int:
    with database.connection() as connection:
        row = connection.execute(f"SELECT count(*) FROM {table}").fetchone()
    assert row is not None
    return cast("int", row[0])


def test_import_persists_every_statement_row(database: Database) -> None:
    raw = MAY_CSV.read_bytes()
    result = import_statement(database, filename="may-2026.csv", raw_bytes=raw)

    assert result.statement_id == _statement_id(raw)
    assert result.row_count == 3
    assert result.replayed is False
    assert _count(database, "statements") == 1
    assert _count(database, "transactions") == 3

    statements = read_statements(database)
    assert len(statements) == 1
    assert statements[0].statement_id == _statement_id(raw)
    assert statements[0].content_sha256 == hashlib.sha256(raw).hexdigest()
    assert statements[0].filename == "may-2026.csv"
    assert statements[0].provider is Provider.YAPE
    assert statements[0].row_count == 3
    assert statements[0].imported_at.tzinfo is not None

    transactions = read_transactions(database)
    assert [transaction.row_number for transaction in transactions] == [1, 2, 3]
    assert [transaction.money.amount_minor for transaction in transactions] == [2500, 1000, 4000]
    assert all(transaction.money.currency == "PEN" for transaction in transactions)
    assert [transaction.booked_on for transaction in transactions] == [
        date(2026, 5, 1),
        date(2026, 5, 1),
        date(2026, 5, 2),
    ]
    assert transactions[0].reference_sha256 == hash_reference("OP-SYNTH-0001")
    assert transactions[1].reference_sha256 == hash_reference("OP-SYNTH-0002")
    assert transactions[2].reference_sha256 is None
    assert transactions[0].source_timestamp == datetime(2026, 5, 1, 14, 32, 7, tzinfo=UTC)
    assert transactions[1].source_timestamp is None
    assert transactions[2].source_timestamp is None


def test_exact_file_replay_inserts_no_rows(database: Database) -> None:
    raw = MAY_CSV.read_bytes()
    first = import_statement(database, filename="may-2026.csv", raw_bytes=raw)
    replay = import_statement(database, filename="may-2026.csv", raw_bytes=raw)

    assert replay.statement_id == first.statement_id
    assert replay.row_count == first.row_count
    assert replay.replayed is True
    assert _count(database, "statements") == 1
    assert _count(database, "transactions") == 3
    assert [transaction.row_number for transaction in read_transactions(database)] == [1, 2, 3]
    with database.connection() as connection:
        transaction_ids = {
            cast("str", row[0])
            for row in connection.execute("SELECT transaction_id FROM transactions").fetchall()
        }
    assert len(transaction_ids) == 3


def test_identical_rows_inside_one_file_are_two_transactions(database: Database) -> None:
    result = import_statement(
        database, filename="duplicate-rows.csv", raw_bytes=DUPLICATE_CSV.read_bytes()
    )
    assert result.row_count == 2
    transactions = read_transactions(database)
    assert len(transactions) == 2
    assert {transaction.transaction_id for transaction in transactions} == {
        transactions[0].transaction_id,
        transactions[1].transaction_id,
    }
    assert transactions[0].transaction_id != transactions[1].transaction_id
    assert transactions[0].money == transactions[1].money


def test_identical_rows_in_a_different_file_are_two_statements(database: Database) -> None:
    first = DUPLICATE_CSV.read_bytes()
    # Same two rows, different header order: different file bytes, so a second
    # statement, and row content is still never deduplicated.
    reordered = _csv(
        ("PEN,2026-05-01,10.00,yape,", "PEN,2026-05-01,10.00,yape,"),
        header="currency,date,amount,provider,reference",
    )
    assert first.split(b"\n")[0] != reordered.split(b"\n")[0], "different column order"

    import_statement(database, filename="duplicate-rows.csv", raw_bytes=first)
    import_statement(database, filename="duplicate-rows-reordered.csv", raw_bytes=reordered)

    assert _count(database, "statements") == 2
    assert _count(database, "transactions") == 4
    assert len(read_statements(database)) == 2


def test_header_only_file_is_an_empty_statement(database: Database) -> None:
    raw = b"date,amount,currency\n"
    result = import_statement(database, filename="empty.csv", raw_bytes=raw)
    assert result.row_count == 0
    assert result.replayed is False
    assert read_statements(database)[0].row_count == 0
    assert _count(database, "transactions") == 0
    assert import_statement(database, filename="empty.csv", raw_bytes=raw).replayed is True


def test_a_bad_row_rejects_the_whole_file(database: Database) -> None:
    raw = BAD_AMOUNT_CSV.read_bytes()
    with pytest.raises(CsvStatementError) as error:
        import_statement(database, filename="bad-amount.csv", raw_bytes=raw)
    assert error.value.code == "csv_bad_amount"
    assert error.value.row_number == 2
    assert _count(database, "statements") == 0
    assert _count(database, "transactions") == 0

    with pytest.raises(CsvStatementError):
        import_statement(database, filename="bad-amount.csv", raw_bytes=raw)
    assert _count(database, "statements") == 0
    assert _count(database, "transactions") == 0


def test_header_is_case_insensitive_and_unknown_columns_are_ignored(
    database: Database,
) -> None:
    raw = _csv(
        ("2026-05-01,25.00,PEN,ignored",),
        header="Date,AMOUNT,Currency,Note",
    )
    result = import_statement(database, filename="synthetic.csv", raw_bytes=raw)
    assert result.row_count == 1
    statement = read_statements(database)[0]
    assert statement.provider is None
    transaction = read_transactions(database)[0]
    assert transaction.money.amount_minor == 2500
    assert transaction.reference_sha256 is None
    assert transaction.source_timestamp is None


def test_utf8_bom_is_accepted(database: Database) -> None:
    raw = b"\xef\xbb\xbf" + _csv(("2026-05-01,25.00,PEN",))
    result = import_statement(database, filename="bom.csv", raw_bytes=raw)
    assert result.row_count == 1
    assert read_transactions(database)[0].money.amount_minor == 2500


def test_duplicate_header_after_normalization_is_rejected(database: Database) -> None:
    raw = _csv(("2026-05-01,25.00,PEN",), header="date,Date,amount,currency")
    with pytest.raises(CsvStatementError) as error:
        import_statement(database, filename="duplicate-header.csv", raw_bytes=raw)
    assert error.value.code == "csv_duplicate_header"
    assert _count(database, "statements") == 0


def test_missing_required_header_is_rejected(database: Database) -> None:
    raw = _csv(("2026-05-01,25.00",), header="date,amount")
    with pytest.raises(CsvStatementError) as error:
        import_statement(database, filename="missing-header.csv", raw_bytes=raw)
    assert error.value.code == "csv_missing_header"
    assert _count(database, "statements") == 0


def test_malformed_csv_is_rejected(database: Database) -> None:
    raw = b'date,amount,currency\n2026-05-01,"25.00,PEN\n'
    with pytest.raises(CsvStatementError) as error:
        import_statement(database, filename="malformed.csv", raw_bytes=raw)
    assert error.value.code == "csv_malformed"
    assert _count(database, "statements") == 0


@pytest.mark.parametrize(
    "row",
    ["2026-05-01,25.00,PEN,extra", "2026-05-01,25.00"],
)
def test_row_width_must_match_the_header(database: Database, row: str) -> None:
    raw = _csv((row,))
    with pytest.raises(CsvStatementError) as error:
        import_statement(database, filename="width.csv", raw_bytes=raw)
    assert error.value.code == "csv_bad_width"
    assert error.value.row_number == 1
    assert _count(database, "transactions") == 0


def test_invalid_utf8_is_rejected(database: Database) -> None:
    raw = b"date,amount,currency\n2026-05-01,25.00,P\xffN\n"
    with pytest.raises(CsvStatementError) as error:
        import_statement(database, filename="encoding.csv", raw_bytes=raw)
    assert error.value.code == "csv_encoding_invalid"
    assert _count(database, "statements") == 0


@pytest.mark.parametrize("currency", ["USD", "pen", "EURO"])
def test_unsupported_or_non_canonical_currency_is_rejected(
    database: Database, currency: str
) -> None:
    raw = _csv((f"2026-05-01,25.00,{currency}",))
    with pytest.raises(CsvStatementError) as error:
        import_statement(database, filename="currency.csv", raw_bytes=raw)
    assert error.value.code == "csv_currency_invalid"
    assert _count(database, "statements") == 0


@pytest.mark.parametrize("booked_on", ["2026-02-30", "2026/05/01", "2026-5-1", ""])
def test_invalid_dates_are_rejected(database: Database, booked_on: str) -> None:
    raw = _csv((f"{booked_on},25.00,PEN",))
    with pytest.raises(CsvStatementError) as error:
        import_statement(database, filename="date.csv", raw_bytes=raw)
    assert error.value.code == "csv_bad_date"
    assert _count(database, "statements") == 0


@pytest.mark.parametrize(
    "amount",
    ["0.00", "-1.00", "1.001", '"1,000.00"', "1e3", "", " 25.00"],
)
def test_invalid_amounts_are_rejected(database: Database, amount: str) -> None:
    raw = _csv((f"2026-05-01,{amount},PEN",))
    with pytest.raises(CsvStatementError) as error:
        import_statement(database, filename="amount.csv", raw_bytes=raw)
    assert error.value.code == "csv_bad_amount"
    assert _count(database, "statements") == 0


def test_unknown_provider_is_rejected(database: Database) -> None:
    raw = _csv(
        ("2026-05-01,25.00,PEN,otro",),
        header="date,amount,currency,provider",
    )
    with pytest.raises(CsvStatementError) as error:
        import_statement(database, filename="provider.csv", raw_bytes=raw)
    assert error.value.code == "csv_bad_provider"
    assert _count(database, "statements") == 0


@pytest.mark.parametrize(
    ("rows", "row_number"),
    [
        (("2026-05-01,25.00,PEN,", "2026-05-02,10.00,PEN,yape"), 2),
        (("2026-05-01,25.00,PEN,yape", "2026-05-02,10.00,PEN,"), 2),
        (
            (
                "2026-05-01,25.00,PEN,",
                "2026-05-02,10.00,PEN,",
                "2026-05-03,10.00,PEN,yape",
            ),
            3,
        ),
    ],
)
def test_statement_cannot_mix_blank_and_named_provider_cells(
    database: Database, rows: tuple[str, ...], row_number: int
) -> None:
    raw = _csv(rows, header="date,amount,currency,provider")
    with pytest.raises(CsvStatementError) as error:
        import_statement(database, filename="mixed-blank-provider.csv", raw_bytes=raw)
    assert error.value.code == "csv_bad_provider"
    assert error.value.row_number == row_number
    assert _count(database, "statements") == 0
    assert _count(database, "transactions") == 0


def test_statement_with_blank_provider_on_every_row_stays_unknown_scope(
    database: Database,
) -> None:
    raw = _csv(
        ("2026-05-01,25.00,PEN,", "2026-05-02,10.00,PEN,"),
        header="date,amount,currency,provider",
    )
    result = import_statement(database, filename="all-blank-provider.csv", raw_bytes=raw)
    assert result.row_count == 2
    assert read_statements(database)[0].provider is None
    assert _count(database, "transactions") == 2


def test_a_statement_cannot_mix_provider_scopes(database: Database) -> None:
    raw = _csv(
        ("2026-05-01,25.00,PEN,yape", "2026-05-02,10.00,PEN,plin"),
        header="date,amount,currency,provider",
    )
    with pytest.raises(CsvStatementError) as error:
        import_statement(database, filename="mixed.csv", raw_bytes=raw)
    assert error.value.code == "csv_bad_provider"
    assert error.value.row_number == 2
    assert _count(database, "statements") == 0
    assert _count(database, "transactions") == 0


def test_blank_optional_values_are_absent(database: Database) -> None:
    raw = _csv(
        ("2026-05-01,25.00,PEN,,,",),
        header="date,amount,currency,provider,reference,timestamp",
    )
    import_statement(database, filename="blank.csv", raw_bytes=raw)
    assert read_statements(database)[0].provider is None
    transaction = read_transactions(database)[0]
    assert transaction.reference_sha256 is None
    assert transaction.source_timestamp is None
    with database.connection() as connection:
        row = connection.execute(
            "SELECT reference_sha256, source_timestamp FROM transactions"
        ).fetchone()
    assert row == (None, None)


def test_whitespace_only_reference_is_null(database: Database) -> None:
    raw = _csv(
        ("2026-05-01,25.00,PEN,,   ,",),
        header="date,amount,currency,provider,reference,timestamp",
    )
    import_statement(database, filename="blank-reference.csv", raw_bytes=raw)
    assert read_transactions(database)[0].reference_sha256 is None
    with database.connection() as connection:
        row = connection.execute("SELECT reference_sha256 FROM transactions").fetchone()
    assert row == (None,)


def test_reference_is_normalized_before_hashing(database: Database) -> None:
    raw = _csv(
        ("2026-05-01,25.00,PEN,  op-synth-0001  ",),
        header="date,amount,currency,reference",
    )
    import_statement(database, filename="reference.csv", raw_bytes=raw)
    assert read_transactions(database)[0].reference_sha256 == hash_reference("OP-SYNTH-0001")


def test_statement_instant_must_be_a_utc_iso_instant(database: Database) -> None:
    raw = _csv(
        ("2026-05-01,25.00,PEN,2026-05-01T14:32:07+00:00",),
        header="date,amount,currency,timestamp",
    )
    with pytest.raises(CsvStatementError) as error:
        import_statement(database, filename="timestamp.csv", raw_bytes=raw)
    assert error.value.code == "csv_bad_timestamp"
    assert _count(database, "statements") == 0

    raw = _csv(
        ("2026-05-01,25.00,PEN,2026-05-01T14:32:07.250000Z",),
        header="date,amount,currency,timestamp",
    )
    import_statement(database, filename="timestamp.csv", raw_bytes=raw)
    assert read_transactions(database)[0].source_timestamp == datetime(
        2026, 5, 1, 14, 32, 7, 250000, tzinfo=UTC
    )


def test_statement_write_failure_rolls_back_the_whole_file(database: Database) -> None:
    with database.connection() as connection:
        connection.execute(
            "CREATE TRIGGER fail_transaction BEFORE INSERT ON transactions"
            " BEGIN SELECT RAISE(ABORT, 'forced'); END"
        )
    raw = MAY_CSV.read_bytes()
    with pytest.raises(sqlite3.IntegrityError):
        import_statement(database, filename="may-2026.csv", raw_bytes=raw)
    assert _count(database, "statements") == 0
    assert _count(database, "transactions") == 0


@pytest.mark.parametrize("filename", ["", "x" * 256, "a\u0000b"])
def test_filename_must_be_present_and_bounded(database: Database, filename: str) -> None:
    with pytest.raises(CsvStatementError) as error:
        import_statement(database, filename=filename, raw_bytes=MAY_CSV.read_bytes())
    assert error.value.code == "filename_invalid"
    assert _count(database, "statements") == 0


def test_statement_without_provider_has_unknown_scope(database: Database) -> None:
    import_statement(
        database,
        filename="unknown-provider-scope.csv",
        raw_bytes=UNKNOWN_SCOPE_CSV.read_bytes(),
    )
    assert read_statements(database)[0].provider is None


def test_diagnostics_never_echo_cell_values(database: Database) -> None:
    raw = _csv(("2026-05-01,SECRET-AMOUNT,PEN",))
    with pytest.raises(CsvStatementError) as error:
        import_statement(database, filename="secret.csv", raw_bytes=raw)
    assert error.value.code == "csv_bad_amount"
    assert "SECRET" not in str(error.value)
    assert "PEN" not in str(error.value)


def test_imported_statement_rows_use_the_requested_database(database: Database) -> None:
    import_statement(database, filename="may-2026.csv", raw_bytes=MAY_CSV.read_bytes())
    with database.connection() as connection:
        amounts = [
            cast("int", row[0])
            for row in connection.execute(
                "SELECT amount_minor FROM transactions ORDER BY row_number"
            ).fetchall()
        ]
        integer_types = [
            cast("str", row[0])
            for row in connection.execute(
                "SELECT typeof(amount_minor) FROM transactions ORDER BY row_number"
            ).fetchall()
        ]
    assert amounts == [2500, 1000, 4000]
    assert integer_types == ["integer", "integer", "integer"]
