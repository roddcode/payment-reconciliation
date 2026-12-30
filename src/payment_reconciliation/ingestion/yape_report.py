"""Convert the spreadsheet Yape emails into the documented statement CSV.

Yape publishes no specification. The column names, the movement types and the
``dd/mm/yyyy hh:mm:ss`` layout come from public copies of real reports, so any
other shape is rejected instead of being guessed. The report carries no operation
number: its rows never have a reference.

Only received payments are kept. Names, messages, and the file name (which contains
the owner's phone number) are dropped here and never reach storage. Because the
statement identity is the hash of the converted CSV, downloading the same period
twice adds nothing even though Excel writes different bytes.
"""

from __future__ import annotations

import csv
import io
import zlib
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from itertools import islice
from typing import Final
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZipFile

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from ..domain.errors import DomainError
from ..domain.money import parse_money
from .csv_statement import CsvStatementError

YAPE_REPORT_FILENAME: Final = "yape-report.xlsx"
MAX_REPORT_BYTES: Final = 4 * 1024**2
_MAX_EXPANDED: Final = 16 * 1024**2
_MAX_ENTRIES: Final = 256
_MAX_ROWS: Final = 10_000
_MAX_COLUMNS: Final = 64
_TYPE: Final = "Tipo de Transacción"
_AMOUNT: Final = "Monto"
_DATE: Final = "Fecha de operación"
_COLUMNS: Final = (_TYPE, "Origen", "Destino", _AMOUNT, "Mensaje", _DATE)
_RECEIVED: Final = "TE PAGÓ"
_OUTGOING: Final = frozenset({"PAGASTE", "GIRASTE"})
_HEADER_SEARCH_ROWS: Final = 20
# The report states no time zone. Yape operates in Peru, which has one all year.
_PERU: Final = timezone(timedelta(hours=-5))


@dataclass(frozen=True, slots=True)
class YapeReport:
    """The statement CSV and how many outgoing movements were left out."""

    csv_bytes: bytes
    skipped: int
    source_rows: tuple[int, ...] = ()


def convert_yape_report(raw_bytes: bytes) -> YapeReport:
    """Return the received payments as a statement CSV, or reject the whole report."""
    if len(raw_bytes) > MAX_REPORT_BYTES:
        raise CsvStatementError("yape_report_limit")
    try:
        with ZipFile(io.BytesIO(raw_bytes)) as archive:
            entries = archive.infolist()
            if len(entries) > _MAX_ENTRIES or sum(e.file_size for e in entries) > _MAX_EXPANDED:
                raise CsvStatementError("yape_report_limit")
        workbook = load_workbook(
            io.BytesIO(raw_bytes), read_only=True, data_only=True, keep_links=False
        )
        try:
            if not workbook.worksheets:
                raise CsvStatementError("yape_report_header")
            sheet = workbook.worksheets[0]
            if (sheet.max_row or 0) > _MAX_ROWS or (sheet.max_column or 0) > _MAX_COLUMNS:
                raise CsvStatementError("yape_report_limit")
            # Ignore understated worksheet dimensions: never silently truncate a report.
            sheet.reset_dimensions()
            return _convert_rows(_bounded(sheet.iter_rows(values_only=True)))
        finally:
            workbook.close()
    except CsvStatementError:
        raise
    except (
        BadZipFile,
        InvalidFileException,
        KeyError,
        OSError,
        ParseError,
        ValueError,
        EOFError,
        OverflowError,
        NotImplementedError,
        TypeError,
        IndexError,
        zlib.error,
    ):
        raise CsvStatementError("yape_report_unreadable") from None


def _bounded(rows: Iterator[tuple[object, ...]]) -> Iterator[tuple[object, ...]]:
    for number, row in enumerate(rows, 1):
        if number > _MAX_ROWS or len(row) > _MAX_COLUMNS:
            raise CsvStatementError("yape_report_limit")
        yield tuple(row) + (None,) * (_MAX_COLUMNS - len(row))


def _convert_rows(rows: Iterator[tuple[object, ...]]) -> YapeReport:
    header_index, columns = _find_header(rows)
    output = io.StringIO()
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(["date", "amount", "currency", "provider", "timestamp"])
    skipped = 0
    source_rows: list[int] = []
    for row_number, row in enumerate(rows, start=header_index + 2):
        if all(cell is None for cell in row):
            continue
        movement = row[columns[_TYPE]]
        if movement in _OUTGOING:
            skipped += 1
            continue
        if movement != _RECEIVED:
            raise CsvStatementError("yape_report_type", row_number)
        source_rows.append(row_number)
        amount = _amount(row[columns[_AMOUNT]], row_number)
        paid_at = _instant(row[columns[_DATE]], row_number)
        # Notifications are dated in UTC, so both sides must use the same calendar.
        writer.writerow(
            [f"{paid_at:%Y-%m-%d}", amount, "PEN", "yape", f"{paid_at:%Y-%m-%dT%H:%M:%SZ}"]
        )
    return YapeReport(
        csv_bytes=output.getvalue().encode("utf-8"), skipped=skipped, source_rows=tuple(source_rows)
    )


def _find_header(rows: Iterator[tuple[object, ...]]) -> tuple[int, dict[str, int]]:
    for index, row in enumerate(islice(rows, _HEADER_SEARCH_ROWS)):
        names = [cell.strip() if isinstance(cell, str) else cell for cell in row]
        if all(names.count(column) == 1 for column in _COLUMNS):
            return index, {column: names.index(column) for column in _COLUMNS}
    raise CsvStatementError("yape_report_header")


def _amount(value: object, row_number: int) -> str:
    """Use the same decimal grammar and integer bounds as CSV before opening SQLite."""
    try:
        minor = parse_money(str(value).strip()).amount_minor
    except DomainError:
        raise CsvStatementError("yape_report_amount", row_number) from None
    return f"{minor // 100}.{minor % 100:02d}"


def _instant(value: object, row_number: int) -> datetime:
    try:
        local = (
            value
            if isinstance(value, datetime)
            else datetime.strptime(str(value).strip(), "%d/%m/%Y %H:%M:%S")  # noqa: DTZ007
        )
        return local.replace(tzinfo=_PERU, microsecond=0).astimezone(UTC)
    except (ValueError, OverflowError):
        raise CsvStatementError("yape_report_date", row_number) from None


__all__ = ["MAX_REPORT_BYTES", "YAPE_REPORT_FILENAME", "YapeReport", "convert_yape_report"]
