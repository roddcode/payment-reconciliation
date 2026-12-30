"""Idempotent CSV statement import for independent financial corroboration.

Statement identity is the exact file: ``statement_id`` derives from the SHA-256
of the received bytes and the full digest is stored once. Row identity is the
statement plus the 1-based data row, so re-importing the same bytes inserts no
rows while two identical rows in one file remain two financial transactions.
Content is never deduplicated. A file with any bad row is rejected whole: the
rows are parsed before the single write transaction opens, so nothing is
inserted and nothing needs to be rolled back.

The strict reader is adapted from tieout 0.1.0 (Apache-2.0),
``src/tieout/connectors/csv.py`` at commit
``d0d9d9b2d3eeea2469f3db427fb41b38ea6a4067``, functions ``check_header`` and
``iter_rows``. Local changes (Apache-2.0 section 4(b)): the generic
column-mapping connector is not vendored, so the reader is narrowed to this
project's fixed statement contract; header names are compared case-insensitively
after a BOM-tolerant decode; diagnostics report only a closed reason code and the
1-based data row, never a path, column name, or cell value; blank-row skipping,
external or content ids, signed amounts, exclusion lists, and row deduplication
are deliberately absent, because a statement row's identity is its file plus its
data row and identical rows are legitimate payments. See THIRD_PARTY_NOTICES.md.
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Final

from ..domain import (
    DomainError,
    FinancialTransaction,
    Provider,
    derive_transaction_id,
    hash_reference,
    parse_money,
    parse_utc,
)
from ..storage import (
    MAX_FILENAME_LENGTH,
    Database,
    StatementImport,
    StatementImportResult,
    record_statement,
)
from ..storage.database import StatementOverlap

_REQUIRED_COLUMNS: Final = ("date", "amount", "currency")
_OPTIONAL_COLUMNS: Final = ("provider", "reference", "timestamp")
_DATE: Final = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


class CsvStatementError(ValueError):
    """A statement file was rejected; ``code`` and ``row_number`` are the whole story."""

    def __init__(self, code: str, row_number: int | None = None) -> None:
        self.code = code
        self.row_number = row_number
        message = code if row_number is None else f"{code} row {row_number}"
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class _StatementRow:
    """One validated data row plus the provider scope it was declared under."""

    row_number: int
    provider: Provider | None
    transaction: FinancialTransaction


def import_statement(
    database: Database, *, filename: str, raw_bytes: bytes,
    report_rows: tuple[int, ...] | None = None,
) -> StatementImportResult:
    """Parse one statement file and write it atomically, or replay it exactly."""
    if (
        not isinstance(filename, str)
        or not 1 <= len(filename) <= MAX_FILENAME_LENGTH
        or "\x00" in filename
    ):
        raise CsvStatementError("filename_invalid")
    content_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    statement_id = "stmt_" + content_sha256[:32]
    rows = _parse_rows(raw_bytes, statement_id)
    statement = StatementImport(
        statement_id=statement_id,
        content_sha256=content_sha256,
        filename=filename,
        provider=_statement_provider(rows),
        transactions=tuple(row.transaction for row in rows),
        imported_at=datetime.now(UTC),
    )
    if report_rows is None:
        return record_statement(database, statement)
    if len(report_rows) != len(rows):
        raise CsvStatementError("yape_report_unreadable")
    try:
        return record_statement(database, statement, reject_overlap=True)
    except StatementOverlap as exc:
        raise CsvStatementError("yape_report_overlap", report_rows[exc.row_number - 1]) from None


def _parse_rows(raw_bytes: bytes, statement_id: str) -> tuple[_StatementRow, ...]:
    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise CsvStatementError("csv_encoding_invalid") from None

    reader = csv.reader(io.StringIO(text, newline=""), strict=True)
    try:
        header = next(reader)
    except StopIteration:
        raise CsvStatementError("csv_empty") from None
    except csv.Error:
        raise CsvStatementError("csv_malformed") from None
    if not header:
        raise CsvStatementError("csv_empty")

    columns = _header_columns(header)
    rows: list[_StatementRow] = []
    row_number = 0
    while True:
        # Adapted from tieout ``iter_rows``: one strict reader, an exact field
        # count per row, and an explicit error instead of a silently mangled row.
        try:
            row = next(reader)
        except StopIteration:
            return tuple(rows)
        except csv.Error:
            raise CsvStatementError("csv_malformed", max(reader.line_num, 1)) from None
        row_number += 1
        if len(row) != len(header):
            raise CsvStatementError("csv_bad_width", row_number)
        rows.append(_parse_row(row_number, row, columns, statement_id))


def _header_columns(header: list[str]) -> dict[str, int]:
    """Case-insensitive header mapping that refuses a column a reader would hide."""
    normalized: dict[str, int] = {}
    for index, cell in enumerate(header):
        name = cell.casefold()
        if name in normalized:
            raise CsvStatementError("csv_duplicate_header")
        normalized[name] = index
    if any(column not in normalized for column in _REQUIRED_COLUMNS):
        raise CsvStatementError("csv_missing_header")
    return {
        name: normalized[name]
        for name in (*_REQUIRED_COLUMNS, *_OPTIONAL_COLUMNS)
        if name in normalized
    }


def _parse_row(
    row_number: int,
    row: list[str],
    columns: dict[str, int],
    statement_id: str,
) -> _StatementRow:
    values = {name: row[index] for name, index in columns.items()}

    date_text = values["date"]
    if _DATE.fullmatch(date_text) is None:
        raise CsvStatementError("csv_bad_date", row_number)
    try:
        booked_on = date.fromisoformat(date_text)
    except ValueError:
        raise CsvStatementError("csv_bad_date", row_number) from None

    try:
        money = parse_money(values["amount"], values["currency"])
    except DomainError as error:
        if error.code.startswith("currency_"):
            raise CsvStatementError("csv_currency_invalid", row_number) from None
        raise CsvStatementError("csv_bad_amount", row_number) from None

    provider_text = values.get("provider", "")
    provider: Provider | None = None
    if provider_text:
        try:
            provider = Provider(provider_text)
        except ValueError:
            raise CsvStatementError("csv_bad_provider", row_number) from None

    source_timestamp: datetime | None = None
    timestamp_text = values.get("timestamp", "")
    if timestamp_text:
        try:
            source_timestamp = parse_utc(timestamp_text)
        except DomainError:
            raise CsvStatementError("csv_bad_timestamp", row_number) from None

    transaction = FinancialTransaction(
        transaction_id=derive_transaction_id(statement_id, row_number),
        statement_id=statement_id,
        row_number=row_number,
        money=money,
        booked_on=booked_on,
        reference_sha256=hash_reference(values.get("reference")),
        source_timestamp=source_timestamp,
    )
    return _StatementRow(row_number=row_number, provider=provider, transaction=transaction)


def _statement_provider(rows: tuple[_StatementRow, ...]) -> Provider | None:
    """One scope per statement; divergent or mixed providers are rejected."""
    if not rows:
        return None
    provider = rows[0].provider
    for row in rows[1:]:
        if row.provider != provider:
            raise CsvStatementError("csv_bad_provider", row.row_number)
    return provider


__all__ = ["CsvStatementError", "import_statement"]
