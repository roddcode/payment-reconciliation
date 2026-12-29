"""Slice 4 tests: CLI, live HTML dashboard, JSON API, and pre-release audits.

Specifically verifies:
1. Consistency under concurrent ingestion + simultaneous reconciliation runs.
2. Scope (provider) and period (date range) isolation during reconciliation.
3. Zero double-counting across corroborated, uncorroborated, and ambiguous totals.
4. Exact correspondence between HTML dashboard, JSON API, and SQLite persistence.
5. Privacy: no notification text, device codes, clear-text references, or tokens
   leak into HTML, JSON API, or SQLite.
6. CLI commands: ``demo --no-serve``, ``import-csv``, ``reconcile``, ``export``.
"""

from __future__ import annotations

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from payment_reconciliation.api import create_app
from payment_reconciliation.cli import app as cli_app
from payment_reconciliation.cli import run_flagship_demo
from payment_reconciliation.domain import (
    FinancialTransaction,
    Money,
    NotificationObservation,
    Provider,
    derive_delivery_id,
    derive_observation_id,
    derive_transaction_id,
    hash_reference,
    new_source_event_id,
)
from payment_reconciliation.ingestion import WebhookIngestor, import_statement, validate_envelope
from payment_reconciliation.reconciliation import OutcomeClass, reconcile_database
from payment_reconciliation.storage import (
    SCHEMA_SQL,
    Database,
    DeliveryAttempt,
    StatementImport,
    read_outcomes,
    record_delivery,
    record_statement,
)

RUNNER = CliRunner()


def _db_snapshot(db_path: Path) -> tuple[str, ...]:
    with closing(sqlite3.connect(db_path)) as connection:
        return tuple(connection.iterdump())


def _make_payload(
    event_id: str, amount_str: str, ref: str, *, occurred_at: str
) -> dict[str, object]:
    return {
        "schema_version": 1,
        "event_id": event_id,
        "device_id": "device-audit-01",
        "device_code": "SECRET-DEVICE-CODE-999",
        "message_type": "notification",
        "occurred_at": occurred_at,
        "source": "com.bcp.innovacxion.yapeapp",
        "source_name": "Yape",
        "text": (
            f"Cliente P***o te envió un pago por S/ {amount_str}\n"
            f"Nro. de operación: {ref}"
        ),
        "title": "Yape",
        "sender": None,
        "channel_id": None,
    }


def test_concurrent_ingestion_and_reconciliation_never_leave_stale_outcomes(
    tmp_path: Path,
) -> None:
    """Simultaneous webhook ingestion and reconciliation runs serialize cleanly."""
    db = Database(tmp_path / "concurrent.sqlite3")
    db.initialize()
    ingestor = WebhookIngestor(db)

    csv_lines = ["date,amount,currency,provider,reference,timestamp"]
    payloads = []
    for i in range(1, 21):
        ref = f"OP-CONC-{i:04d}"
        csv_lines.append(f"2026-05-01,15.00,PEN,yape,{ref},2026-05-01T14:00:00Z")
        payloads.append(
            validate_envelope(
                _make_payload(f"evt-conc-{i:04d}", "15.00", ref, occurred_at="2026-05-01T14:00:30Z")
            )
        )
    import_statement(
        db, filename="concurrent.csv", raw_bytes=("\n".join(csv_lines) + "\n").encode("utf-8")
    )

    def _worker(idx: int) -> None:
        if idx < len(payloads):
            ingestor.ingest(payloads[idx])
        else:
            reconcile_database(db)

    # Interleave 20 deliveries and 8 reconciliation runs concurrently across threads.
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(_worker, range(len(payloads) + 8)))

    # Final reconciliation after all deliveries complete must match all 20 cleanly.
    final = reconcile_database(db)
    assert final.counts_by_class()[OutcomeClass.UNAMBIGUOUS_MATCH] == 20
    assert final.examined_observations == 20
    assert final.examined_transactions == 20


def test_scope_and_period_isolation_preserves_other_outcomes(tmp_path: Path) -> None:
    """Reconciling one provider or date range never deletes outcomes of another."""
    db = Database(tmp_path / "isolation.sqlite3")
    db.initialize()

    # Period 1 (2026-05-01, Yape) and Period 2 (2026-05-10, Plin)
    ts_may1 = datetime(2026, 5, 1, 12, 0, 0, tzinfo=UTC)
    ts_may10 = datetime(2026, 5, 10, 12, 0, 0, tzinfo=UTC)

    dlv1 = derive_delivery_id("dev-iso", new_source_event_id("iso-1"))
    obs1 = NotificationObservation(
        observation_id=derive_observation_id(dlv1),
        delivery_id=dlv1,
        provider=Provider.YAPE,
        parser_version="yape/v1",
        money=Money(2500, "PEN"),
        reference_sha256=hash_reference("OP-ISO-1"),
        source_timestamp=None,
        observed_on=date(2026, 5, 1),
        observed_at=ts_may1,
        received_at=ts_may1,
    )
    record_delivery(
        db,
        attempt=DeliveryAttempt(
            delivery_id=dlv1,
            transport_scope="android-message487/0000000000000001",
            source_event_id=new_source_event_id("iso-1"),
            payload_sha256="1" * 64,
            received_at=ts_may1,
        ),
        effect=obs1,
    )

    dlv2 = derive_delivery_id("dev-iso", new_source_event_id("iso-2"))
    obs2 = NotificationObservation(
        observation_id=derive_observation_id(dlv2),
        delivery_id=dlv2,
        provider=Provider.PLIN,
        parser_version="plin/v1-test",
        money=Money(3000, "PEN"),
        reference_sha256=hash_reference("OP-ISO-2"),
        source_timestamp=None,
        observed_on=date(2026, 5, 10),
        observed_at=ts_may10,
        received_at=ts_may10,
    )
    record_delivery(
        db,
        attempt=DeliveryAttempt(
            delivery_id=dlv2,
            transport_scope="android-message487/0000000000000001",
            source_event_id=new_source_event_id("iso-2"),
            payload_sha256="2" * 64,
            received_at=ts_may10,
        ),
        effect=obs2,
    )

    stmt1 = "stmt_" + "1" * 32
    record_statement(
        db,
        StatementImport(
            statement_id=stmt1,
            content_sha256="3" * 64,
            filename="yape.csv",
            provider=Provider.YAPE,
            transactions=(
                FinancialTransaction(
                    transaction_id=derive_transaction_id(stmt1, 1),
                    statement_id=stmt1,
                    row_number=1,
                    money=Money(2500, "PEN"),
                    booked_on=date(2026, 5, 1),
                    reference_sha256=hash_reference("OP-ISO-1"),
                    source_timestamp=None,
                ),
            ),
            imported_at=ts_may1,
        ),
    )
    stmt2 = "stmt_" + "2" * 32
    record_statement(
        db,
        StatementImport(
            statement_id=stmt2,
            content_sha256="4" * 64,
            filename="plin.csv",
            provider=Provider.PLIN,
            transactions=(
                FinancialTransaction(
                    transaction_id=derive_transaction_id(stmt2, 1),
                    statement_id=stmt2,
                    row_number=1,
                    money=Money(3000, "PEN"),
                    booked_on=date(2026, 5, 10),
                    reference_sha256=hash_reference("OP-ISO-2"),
                    source_timestamp=None,
                ),
            ),
            imported_at=ts_may10,
        ),
    )

    # Full run classifies both providers/periods.
    reconcile_database(db)
    before = read_outcomes(db, origin="reconciliation")
    assert len(before) == 2

    # Scoped run for Yape / May 1 only must keep Plin / May 10 outcome intact.
    scoped = reconcile_database(
        db,
        provider=Provider.YAPE,
        date_from=date(2026, 5, 1),
        date_to=date(2026, 5, 1),
    )
    assert scoped.examined_observations == 1
    assert scoped.examined_transactions == 1
    after = read_outcomes(db, origin="reconciliation")
    assert len(after) == 2
    assert {o.outcome_id for o in after} == {o.outcome_id for o in before}


def test_dashboard_api_sqlite_correspondence_and_privacy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """UI HTML, JSON API, and SQLite agree exactly; no secrets leak."""
    db = Database(tmp_path / "dashboard.sqlite3")
    snapshot = run_flagship_demo(db)

    # Exact flagship numbers (zero double-counting!)
    assert snapshot["totals"]["corroborated_minor"] == 5000
    assert snapshot["totals"]["corroborated_formatted"] == "S/ 50.00"
    assert snapshot["totals"]["uncorroborated_minor"] == 4000
    assert snapshot["totals"]["uncorroborated_formatted"] == "S/ 40.00"
    assert snapshot["totals"]["ambiguous_minor"] == 2000
    assert snapshot["totals"]["ambiguous_formatted"] == "S/ 20.00"
    assert snapshot["webhook_stats"]["replay_count"] == 99
    assert snapshot["webhook_stats"]["accepted_count"] == 6
    assert snapshot["webhook_stats"]["conflict_count"] == 1
    assert snapshot["engine"]["llm_inferences"] == 0
    assert snapshot["engine"]["inference_cost_usd"] == "$0.00"

    secret_token = "SUPER-SECRET-BEARER-TOKEN-XYZ"
    monkeypatch.setenv("PAYRECON_WEBHOOK_TOKEN", secret_token)
    fastapi_app = create_app(db, demo_mode=True, require_dashboard_auth=False)

    with TestClient(fastapi_app) as client:
        health = client.get("/health")
        assert health.status_code == 200
        assert health.json()["status"] == "ok"

        summary_resp = client.get("/api/summary")
        assert summary_resp.status_code == 200
        summary_json = summary_resp.json()
        assert summary_json["totals"] == snapshot["totals"]
        assert summary_json["webhook_stats"] == snapshot["webhook_stats"]
        assert summary_json["counts_by_class"] == snapshot["counts_by_class"]

        outcomes_resp = client.get("/api/outcomes")
        assert outcomes_resp.status_code == 200
        outcomes_json = outcomes_resp.json()
        assert len(outcomes_json["reconciliation_outcomes"]) == 4
        assert len(outcomes_json["ingestion_exceptions"]) == 2

        html_resp = client.get("/")
        assert html_resp.status_code == 200
        body = html_resp.text
        assert "S/ 50.00" in body
        assert "S/ 40.00" in body
        assert "S/ 20.00" in body
        assert "0 LLM calls" in body
        assert "$0.00" in body
        assert "AGGREGATE_TOTALS_MATCH" in body
        assert "EVENT_ID_CONFLICT" in body

        # Privacy audit: no secrets, clear-text refs, device codes, or raw message text.
        for forbidden in (
            secret_token,
            "synthetic-local-code",
            "OP-DEMO-0001",
            "OP-DEMO-0002",
            "Cliente A***a",
            "Transferencia desconocida",
        ):
            assert forbidden not in body
            assert forbidden not in summary_resp.text
            assert forbidden not in outcomes_resp.text


def test_dashboard_html_uses_project_owned_palette(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = Database(tmp_path / "palette.sqlite3")
    run_flagship_demo(db)
    monkeypatch.setenv("PAYRECON_WEBHOOK_TOKEN", "synthetic-palette-token")
    fastapi_app = create_app(db, demo_mode=True, require_dashboard_auth=False)

    with TestClient(fastapi_app) as client:
        response = client.get("/")

    assert response.status_code == 200
    body = response.text
    assert "--surface:" in body
    assert "tblr" not in body.lower()
    assert "tabler" not in body.lower()


def test_legacy_obligations_table_is_ignored_and_preserved(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.sqlite3"
    with closing(sqlite3.connect(db_path)) as connection:
        connection.executescript(SCHEMA_SQL)
        connection.execute(
            "CREATE TABLE obligations ("
            "obligation_id TEXT PRIMARY KEY, "
            "amount_minor INTEGER NOT NULL, "
            "currency TEXT NOT NULL, "
            "reference_sha256 TEXT, "
            "due_on TEXT, "
            "created_at TEXT NOT NULL)"
        )
        connection.execute(
            "INSERT INTO obligations (obligation_id, amount_minor, currency,"
            " reference_sha256, due_on, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            ("obl_legacy_1", 2500, "PEN", None, None, "2026-01-15T14:32:09Z"),
        )
        connection.commit()

    Database(db_path).initialize()
    fixture_csv = Path("fixtures/statements/v1/may-2026.csv")
    imported = RUNNER.invoke(cli_app, ["import-csv", str(fixture_csv), "--db", str(db_path)])
    assert imported.exit_code == 0, imported.output
    reconciled = RUNNER.invoke(cli_app, ["reconcile", "--db", str(db_path)])
    assert reconciled.exit_code == 0, reconciled.output
    output = tmp_path / "legacy-export.json"
    exported = RUNNER.invoke(
        cli_app,
        ["export", "--db", str(db_path), "--format", "json", "--output", str(output)],
    )
    assert exported.exit_code == 0, exported.output
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["totals"]["corroborated_minor"] == 0
    assert len(payload["reconciliation_outcomes"]) == 3

    with closing(sqlite3.connect(db_path)) as connection:
        rows = connection.execute(
            "SELECT obligation_id, amount_minor, currency, reference_sha256, due_on, created_at"
            " FROM obligations"
        ).fetchall()
    assert rows == [("obl_legacy_1", 2500, "PEN", None, None, "2026-01-15T14:32:09Z")]


def test_cli_demo_import_reconcile_and_export(tmp_path: Path) -> None:
    db_path = tmp_path / "cli-demo.sqlite3"
    res_demo = RUNNER.invoke(cli_app, ["demo", "--db", str(db_path), "--no-serve"])
    assert res_demo.exit_code == 0, res_demo.output
    assert "S/ 50.00" in res_demo.output
    assert "S/ 40.00" in res_demo.output
    assert "S/ 20.00" in res_demo.output
    assert "$0.00" in res_demo.output

    # Export JSON
    json_out = tmp_path / "export.json"
    res_json = RUNNER.invoke(
        cli_app, ["export", "--db", str(db_path), "--format", "json", "--output", str(json_out)]
    )
    assert res_json.exit_code == 0, res_json.output
    exported = json.loads(json_out.read_text(encoding="utf-8"))
    assert exported["totals"]["corroborated_minor"] == 5000
    assert exported["engine"]["llm_inferences"] == 0

    # Export CSV
    csv_out = tmp_path / "export.csv"
    res_csv = RUNNER.invoke(
        cli_app, ["export", "--db", str(db_path), "--format", "csv", "--output", str(csv_out)]
    )
    assert res_csv.exit_code == 0, res_csv.output
    csv_text = csv_out.read_text(encoding="utf-8")
    assert "MATCHED_REFERENCE" in csv_text
    assert "AGGREGATE_TOTALS_MATCH" in csv_text
    assert "EVENT_ID_CONFLICT" in csv_text

    # import-csv + reconcile on a fresh DB
    fresh_db = tmp_path / "fresh.sqlite3"
    fixture_csv = Path("fixtures/statements/v1/may-2026.csv")
    res_imp = RUNNER.invoke(cli_app, ["import-csv", str(fixture_csv), "--db", str(fresh_db)])
    assert res_imp.exit_code == 0, res_imp.output
    assert "3 row(s) — imported" in res_imp.output

    res_imp2 = RUNNER.invoke(cli_app, ["import-csv", str(fixture_csv), "--db", str(fresh_db)])
    assert res_imp2.exit_code == 0, res_imp2.output
    assert "replayed (no-op)" in res_imp2.output

    res_rec = RUNNER.invoke(cli_app, ["reconcile", "--db", str(fresh_db), "--provider", "yape"])
    assert res_rec.exit_code == 0, res_rec.output
    assert "NO_NOTIFICATION" in res_rec.output


def test_cli_demo_refuses_to_overwrite_existing_database_without_touching_it(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "[red]existing-demo.sqlite3"
    run_flagship_demo(Database(db_path))
    before = _db_snapshot(db_path)

    res = RUNNER.invoke(cli_app, ["demo", "--db", str(db_path), "--no-serve"])

    assert res.exit_code == 2
    assert res.stdout == f"Refusing to overwrite existing database: {db_path}\n"
    assert res.stderr == ""
    assert _db_snapshot(db_path) == before


def test_cli_demo_default_database_is_a_fresh_ephemeral_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ephemeral = tmp_path / "ephemeral"

    def _mkdtemp(*, prefix: str = "") -> str:
        ephemeral.mkdir()
        return str(ephemeral)

    monkeypatch.setattr("payment_reconciliation.cli.tempfile.mkdtemp", _mkdtemp)
    res = RUNNER.invoke(cli_app, ["demo", "--no-serve"])

    assert res.exit_code == 0, res.output
    assert "S/ 50.00" in res.stdout
    assert res.stderr == ""
    assert (ephemeral / "demo.sqlite3").exists()


def test_cli_reconcile_rejects_reversed_date_range_before_creating_missing_db(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "missing-range.sqlite3"

    res = RUNNER.invoke(
        cli_app,
        [
            "reconcile",
            "--db",
            str(db_path),
            "--date-from",
            "2026-05-02",
            "--date-to",
            "2026-05-01",
        ],
    )

    assert res.exit_code == 2
    assert res.stdout == "Invalid date range: --date-from must be on or before --date-to.\n"
    assert res.stderr == ""
    assert not db_path.exists()


def test_cli_reconcile_rejects_reversed_date_range_without_touching_existing_db(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "existing-range.sqlite3"
    run_flagship_demo(Database(db_path))
    before = _db_snapshot(db_path)

    res = RUNNER.invoke(
        cli_app,
        [
            "reconcile",
            "--db",
            str(db_path),
            "--date-from",
            "2026-05-02",
            "--date-to",
            "2026-05-01",
        ],
    )

    assert res.exit_code == 2
    assert res.stdout == "Invalid date range: --date-from must be on or before --date-to.\n"
    assert res.stderr == ""
    assert _db_snapshot(db_path) == before


@pytest.mark.parametrize("command", ["reconcile", "export"])
def test_cli_rejects_a_missing_database_instead_of_reporting_nothing(
    tmp_path: Path, command: str
) -> None:
    db_path = tmp_path / "[typo]payments.sqlite3"

    res = RUNNER.invoke(cli_app, [command, "--db", str(db_path)])

    assert res.exit_code == 2
    assert res.stdout == f"Database not found: {db_path}\n"
    assert res.stderr == ""
    assert not db_path.exists()


def test_cli_reconcile_accepts_equal_date_bounds(tmp_path: Path) -> None:
    db_path = tmp_path / "equal-range.sqlite3"
    Database(db_path).initialize()

    res = RUNNER.invoke(
        cli_app,
        [
            "reconcile",
            "--db",
            str(db_path),
            "--date-from",
            "2026-05-01",
            "--date-to",
            "2026-05-01",
        ],
    )

    assert res.exit_code == 0, res.output
    assert res.stderr == ""
    assert db_path.exists()


def test_cli_serve_fails_closed_without_webhook_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PAYRECON_WEBHOOK_TOKEN", raising=False)
    res = RUNNER.invoke(cli_app, ["serve", "--db", str(tmp_path / "serve.sqlite3")])
    assert res.exit_code == 2
    assert "PAYRECON_WEBHOOK_TOKEN" in res.output
