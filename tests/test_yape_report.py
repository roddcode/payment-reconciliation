"""``import-yape-report``: the spreadsheet Yape emails to the account owner.

The column names, movement types and date layout come from public copies of real
reports. Every row here is invented.
"""

from __future__ import annotations

import io
import zlib
from datetime import UTC, date, datetime
from pathlib import Path
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile

import pytest
from openpyxl import Workbook
from typer.testing import CliRunner

from payment_reconciliation.cli import app as cli_app
from payment_reconciliation.domain import Provider
from payment_reconciliation.ingestion import WebhookIngestor, validate_envelope
from payment_reconciliation.reconciliation import reconcile_database
from payment_reconciliation.storage import (
    Database,
    read_scoped_transactions,
    read_statements,
    read_transactions,
)

RUNNER = CliRunner()
# Excel date cells have no time zone.
NAIVE_CELL = datetime(2026, 5, 13, 9, 5, 1)  # noqa: DTZ001
HEADER: list[object] = [
    "Tipo de Transacción",
    "Origen",
    "Destino",
    "Monto",
    "Mensaje",
    "Fecha de operación",
]
ROWS: list[list[object]] = [
    ["TE PAGÓ", "Persona Uno", "Mi Tienda", 25.1, "gracias", "14/05/2026 20:32:07"],
    ["PAGASTE", "Mi Tienda", "Persona Dos", 9.5, None, "14/05/2026 11:00:00"],
    ["GIRASTE", "Mi Tienda", "Agente", 100, None, "14/05/2026 10:00:00"],
    ["TE PAGÓ", "Persona Tres", "Mi Tienda", "8.00", None, NAIVE_CELL],
]


def _report(tmp_path: Path, rows: list[list[object]], *, title: str = "Reporte") -> Path:
    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.append([title])
    sheet.append([])
    for row in rows:
        sheet.append(row)
    path = tmp_path / "ReporteTransacciones+51900000000.xlsx"
    buffer = io.BytesIO()
    workbook.save(buffer)
    path.write_bytes(buffer.getvalue())
    return path


def _import(path: Path, db: Path) -> tuple[int, str]:
    result = RUNNER.invoke(cli_app, ["import-yape-report", str(path), "--db", str(db)])
    return result.exit_code, " ".join(result.output.split())


def test_only_received_payments_are_imported_with_their_instant_in_utc(tmp_path: Path) -> None:
    db = tmp_path / "lab.sqlite3"
    code, output = _import(_report(tmp_path, [HEADER, *ROWS]), db)

    assert code == 0
    assert "2 row(s) — imported" in output
    assert "Skipped 2 payment(s) you sent or withdrew." in output
    stored = sorted(read_transactions(Database(db)), key=lambda item: item.row_number)
    assert [(item.money.amount_minor, item.source_timestamp) for item in stored] == [
        (2510, datetime(2026, 5, 15, 1, 32, 7, tzinfo=UTC)),
        (800, datetime(2026, 5, 13, 14, 5, 1, tzinfo=UTC)),
    ]
    # Notifications are dated in UTC, so the evening payment belongs to the next day.
    assert [item.booked_on for item in stored] == [date(2026, 5, 15), date(2026, 5, 13)]
    assert all(item.reference_sha256 is None for item in stored)
    assert {scope for _, scope in read_scoped_transactions(Database(db))} == {Provider.YAPE}


def test_people_messages_and_the_phone_number_are_never_stored(tmp_path: Path) -> None:
    db = tmp_path / "lab.sqlite3"
    _import(_report(tmp_path, [HEADER, *ROWS]), db)

    assert [item.filename for item in read_statements(Database(db))] == ["yape-report.xlsx"]
    with Database(db).connection() as connection:
        dump = "\n".join(connection.iterdump())
    for private in ("51900000000", "Persona", "Mi Tienda", "gracias"):
        assert private not in dump


def test_downloading_the_same_period_again_adds_nothing(tmp_path: Path) -> None:
    db = tmp_path / "lab.sqlite3"
    _import(_report(tmp_path, [HEADER, *ROWS]), db)
    code, output = _import(_report(tmp_path, [HEADER, *ROWS], title="Other file bytes"), db)

    assert code == 0
    assert "2 row(s) — replayed (no-op)" in output
    assert len(read_transactions(Database(db))) == 2


def test_an_unexpected_report_is_rejected_whole_without_creating_a_database(
    tmp_path: Path,
) -> None:
    unknown_type: list[list[object]] = [
        HEADER,
        ROWS[0],
        ["DEVOLUCIÓN", "a", "b", 1, None, "14/05/2026 11:00:00"],
    ]
    month_first: list[list[object]] = [
        HEADER,
        ["TE PAGÓ", "a", "b", 1, None, "05/14/2026 11:00:00"],
    ]
    sub_cent: list[list[object]] = [
        HEADER,
        ["TE PAGÓ", "a", "b", 1.005, None, "14/05/2026 11:00:00"],
    ]
    cases = {
        "yape_report_type row 5": _report(tmp_path, unknown_type).read_bytes(),
        "yape_report_header": _report(tmp_path, [HEADER[:-1], ROWS[0]]).read_bytes(),
        "yape_report_date row 4": _report(tmp_path, month_first).read_bytes(),
        "yape_report_amount row 4": _report(tmp_path, sub_cent).read_bytes(),
        "yape_report_unreadable": b"not a spreadsheet",
    }
    for index, (reason, raw_bytes) in enumerate(cases.items()):
        path = tmp_path / "report.xlsx"
        path.write_bytes(raw_bytes)
        db = tmp_path / f"case-{index}.sqlite3"
        code, output = _import(path, db)

        assert (code, output) == (1, f"Import rejected: {reason}")
        assert not db.exists()


def test_a_missing_report_is_a_usage_error(tmp_path: Path) -> None:
    code, output = _import(tmp_path / "missing.xlsx", tmp_path / "lab.sqlite3")

    assert code == 2
    assert "File not found:" in output


@pytest.mark.parametrize("amount", ["1.000", "1.230", "1e2", "1_000", "92233720368547758.08"])
def test_bad_report_amount_is_rejected_before_storage(tmp_path: Path, amount: str) -> None:
    db = tmp_path / "bad.sqlite3"
    row = [*ROWS[0]]
    row[3] = amount
    assert _import(_report(tmp_path, [HEADER, ROWS[0], row]), db) == (
        1,
        "Import rejected: yape_report_amount row 5",
    )
    assert not db.exists()


def test_overflow_in_peru_to_utc_conversion(tmp_path: Path) -> None:
    db = tmp_path / "bad.sqlite3"
    row = [*ROWS[0][:-1], "31/12/9999 20:00:00"]
    assert _import(_report(tmp_path, [HEADER, row]), db) == (
        1,
        "Import rejected: yape_report_date row 4",
    )
    assert not db.exists()


@pytest.mark.parametrize(
    ("target", "error"),
    [
        ("pathlib.Path.open", PermissionError()),
        ("payment_reconciliation.ingestion.yape_report.load_workbook", zlib.error()),
    ],
)
def test_unreadable_report_is_a_controlled_error(
    tmp_path: Path, target: str, error: Exception
) -> None:
    db = tmp_path / "bad.sqlite3"
    path = _report(tmp_path, [HEADER, ROWS[0]])
    with patch(target, side_effect=error):
        assert _import(path, db) == (1, "Import rejected: yape_report_unreadable")
    assert not db.exists()


def _paired_report(tmp_path: Path, instant: str = "2026-05-15T01:32:09Z") -> Database:
    db = tmp_path / "lab.sqlite3"
    code, _ = _import(_report(tmp_path, [HEADER, ROWS[0]]), db)
    assert code == 0
    database = Database(db)
    envelope = validate_envelope(
        {
            "schema_version": 1,
            "event_id": f"e-{instant[-3:-1]}",
            "device_id": "d",
            "device_code": "c",
            "message_type": "notification",
            "occurred_at": instant,
            "source": "com.bcp.innovacxion.yapeapp",
            "source_name": "Yape",
            "text": "Persona Uno te envió un pago por S/ 25.10. El cód. de seguridad es: 000",
        }
    )
    WebhookIngestor(database).ingest(envelope)

    return database


def test_report_and_notification_two_seconds_apart_do_not_prove_identity(tmp_path: Path) -> None:
    database = _paired_report(tmp_path)
    (outcome,) = reconcile_database(database).outcomes
    assert outcome.outcome_class.value == "AGGREGATE_AMBIGUOUS"
    assert outcome.reason_code.value == "AGGREGATE_TOTALS_MATCH"
    assert len(outcome.observation_ids) == len(outcome.transaction_ids) == 1


@pytest.mark.parametrize("seconds, eligible", [("07", True), ("08", False)])
def test_review_is_separate_and_includes_the_fifteen_minute_boundary(
    tmp_path: Path, seconds: str, eligible: bool
) -> None:
    db = tmp_path / "lab.sqlite3"
    database = _paired_report(tmp_path, f"2026-05-15T01:47:{seconds}Z")
    reconcile_database(database)
    export = ["export", "--db", str(db)]
    before = RUNNER.invoke(cli_app, export)
    assert before.exit_code == 0
    result = RUNNER.invoke(cli_app, ["review-candidates", "--db", str(db)])
    assert result.exit_code == 0 and result.stderr == ""
    if eligible:
        assert result.stdout.startswith("Candidate for review (not confirmed): yape PEN 25.10\n")
        assert "2026-05-15T01:32:07+00:00" in result.stdout
        assert "2026-05-15T01:47:07+00:00" in result.stdout
        assert "Persona" not in result.stdout
    else:
        assert result.stdout == "No candidates for review.\n"
    after = RUNNER.invoke(cli_app, export)
    assert after.exit_code == 0 and after.stdout == before.stdout


@pytest.mark.parametrize("extra", ["notification", "statement"])
def test_new_competitor_suppresses_a_stored_singleton(tmp_path: Path, extra: str) -> None:
    db = tmp_path / "lab.sqlite3"
    database = _paired_report(tmp_path)
    reconcile_database(database)
    initial = RUNNER.invoke(cli_app, ["review-candidates", "--db", str(db)])
    assert initial.exit_code == 0 and "Candidate for review (not confirmed)" in initial.stdout
    if extra == "statement":
        row = [*ROWS[0][:-1], "14/05/2026 20:32:11"]
        assert _import(_report(tmp_path, [HEADER, row]), db)[0] == 0
    else:
        _paired_report(tmp_path, "2026-05-15T01:32:12Z")
    result = RUNNER.invoke(cli_app, ["review-candidates", "--db", str(db)])
    assert (result.exit_code, result.stdout, result.stderr) == (
        0,
        "No candidates for review.\n",
        "",
    )


@pytest.mark.parametrize("case", ["file", "expanded", "rows", "columns", "entries"])
def test_report_resource_limits_reject_before_storage(tmp_path: Path, case: str) -> None:
    path = _report(tmp_path, [HEADER, ROWS[0]])
    db = tmp_path / "bad.sqlite3"
    if case == "file":
        with path.open("ab") as stream:
            stream.truncate(4 * 1024**2 + 1)
    elif case in {"rows", "columns"}:
        workbook = Workbook()
        sheet = workbook.active
        assert sheet is not None
        sheet.append(HEADER)
        sheet.append(ROWS[0])
        sheet["A10001" if case == "rows" else "BM2"] = "unexpected"
        workbook.save(path)
    else:
        with ZipFile(path, "a", compression=ZIP_DEFLATED) as archive:
            if case == "expanded":
                archive.writestr("extra", bytes(16 * 1024**2))
            else:
                for i in range(257):
                    archive.writestr(f"extra-{i}", b"")
    assert _import(path, db) == (1, "Import rejected: yape_report_limit")
    assert not db.exists()


def test_overlapping_report_rejects_all_rows_and_preserves_replay(tmp_path: Path) -> None:
    db = tmp_path / "lab.sqlite3"
    original = [HEADER, ROWS[0], ROWS[0]]
    assert _import(_report(tmp_path, original), db)[0] == 0
    database = Database(db)
    before = read_statements(database), read_transactions(database)
    assert len(before[1]) == 2
    same = [*ROWS[0]]
    same[1:5] = ["Otro", "Tienda", "25.10", "changed"]
    second = _report(tmp_path, [HEADER, ROWS[-1], ROWS[1], same])
    result = RUNNER.invoke(cli_app, ["import-yape-report", str(second), "--db", str(db)])
    assert (result.exit_code, result.stdout, result.stderr) == (
        1,
        "Import rejected: yape_report_overlap row 6\n",
        "",
    )
    assert before == (read_statements(database), read_transactions(database))
    code, output = _import(_report(tmp_path, original, title="again"), db)
    assert code == 0 and "replayed (no-op)" in output
    assert before == (read_statements(database), read_transactions(database))


def test_csv_keeps_its_own_duplicate_policy_after_a_yape_report(tmp_path: Path) -> None:
    db = tmp_path / "lab.sqlite3"
    assert _import(_report(tmp_path, [HEADER, ROWS[0]]), db)[0] == 0
    path = tmp_path / "yape-report.xlsx"
    path.write_text(
        "date,amount,currency,provider,timestamp\n2026-05-15,25.1,PEN,yape,2026-05-15T01:32:07Z\n",
        encoding="utf-8",
    )
    result = RUNNER.invoke(cli_app, ["import-csv", str(path), "--db", str(db)])
    assert result.exit_code == 0 and "1 row(s)" in result.stdout and not result.stderr
    assert len(read_transactions(Database(db))) == 2


def test_csv_named_like_a_report_does_not_block_an_xlsx(tmp_path: Path) -> None:
    db = tmp_path / "lab.sqlite3"
    path = tmp_path / "yape-report.xlsx"
    path.write_text(
        "date,amount,currency,provider,timestamp\n2026-05-15,25.1,PEN,yape,2026-05-15T01:32:07Z\n",
        encoding="utf-8",
    )
    assert RUNNER.invoke(cli_app, ["import-csv", str(path), "--db", str(db)]).exit_code == 0
    assert _import(_report(tmp_path, [HEADER, ROWS[0], ROWS[-1]]), db)[0] == 0
    assert len(read_transactions(Database(db))) == 3


def test_legacy_report_survives_upgrade_and_still_blocks_overlap(tmp_path: Path) -> None:
    db = tmp_path / "lab.sqlite3"
    original = [HEADER, ROWS[0]]
    assert _import(_report(tmp_path, original), db)[0] == 0
    database = Database(db)
    before = read_statements(database), read_transactions(database)
    # Recreate the pre-release schema before the first upgraded CLI invocation.
    with database.transaction() as connection:
        connection.execute("ALTER TABLE statements DROP COLUMN source_kind")
    assert _import(_report(tmp_path, [HEADER, ROWS[-1], ROWS[0]]), db) == (
        1, "Import rejected: yape_report_overlap row 5"
    )
    assert _import(_report(tmp_path, original), db)[0] == 0
    assert (read_statements(database), read_transactions(database)) == before
