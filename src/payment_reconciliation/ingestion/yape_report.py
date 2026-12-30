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
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Final
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from .csv_statement import CsvStatementError

YAPE_REPORT_FILENAME: Final = "yape-report.xlsx"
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


def convert_yape_report(raw_bytes: bytes) -> YapeReport:
    """Return the received payments as a statement CSV, or reject the whole report."""
    rows = _read_rows(raw_bytes)
    header_index, columns = _find_header(rows)
    output = io.StringIO()
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(["date", "amount", "currency", "provider", "timestamp"])
    skipped = 0
    for row_number, row in enumerate(rows[header_index + 1 :], start=header_index + 2):
        if all(cell is None for cell in row):
            continue
        movement = row[columns[_TYPE]]
        if movement in _OUTGOING:
            skipped += 1
            continue
        if movement != _RECEIVED:
            raise CsvStatementError("yape_report_type", row_number)
        amount = _amount(row[columns[_AMOUNT]], row_number)
        paid_at = _instant(row[columns[_DATE]], row_number)
        # Notifications are dated in UTC, so both sides must use the same calendar.
        writer.writerow(
            [f"{paid_at:%Y-%m-%d}", amount, "PEN", "yape", f"{paid_at:%Y-%m-%dT%H:%M:%SZ}"]
        )
    return YapeReport(csv_bytes=output.getvalue().encode("utf-8"), skipped=skipped)


def _read_rows(raw_bytes: bytes) -> list[tuple[object, ...]]:
    try:
        workbook = load_workbook(io.BytesIO(raw_bytes), data_only=True)
    except (BadZipFile, InvalidFileException, KeyError, OSError, ParseError, ValueError):
        raise CsvStatementError("yape_report_unreadable") from None
    return list(workbook.worksheets[0].iter_rows(values_only=True)) if workbook.worksheets else []


def _find_header(rows: list[tuple[object, ...]]) -> tuple[int, dict[str, int]]:
    for index, row in enumerate(rows[:_HEADER_SEARCH_ROWS]):
        names = [cell.strip() if isinstance(cell, str) else cell for cell in row]
        if all(names.count(column) == 1 for column in _COLUMNS):
            return index, {column: names.index(column) for column in _COLUMNS}
    raise CsvStatementError("yape_report_header")


def _amount(value: object, row_number: int) -> str:
    """Accept a text or numeric cell; ``str`` of a float is its shortest exact form."""
    try:
        if isinstance(value, bool) or not isinstance(value, int | float | str):
            raise InvalidOperation
        amount = Decimal(str(value).strip())
        if not amount.is_finite() or amount <= 0 or amount != amount.quantize(Decimal("0.01")):
            raise InvalidOperation
    except InvalidOperation:
        raise CsvStatementError("yape_report_amount", row_number) from None
    return f"{amount:.2f}"


def _instant(value: object, row_number: int) -> datetime:
    try:
        local = (
            value
            if isinstance(value, datetime)
            else datetime.strptime(str(value).strip(), "%d/%m/%Y %H:%M:%S")  # noqa: DTZ007
        )
    except ValueError:
        raise CsvStatementError("yape_report_date", row_number) from None
    return local.replace(tzinfo=_PERU, microsecond=0).astimezone(UTC)


__all__ = ["YAPE_REPORT_FILENAME", "YapeReport", "convert_yape_report"]
