"""Typer + Rich command-line interface for ``payment-reconciliation``.

Commands:
- ``demo``: execute all five flagship adversarial scenarios against a real
  SQLite + FastAPI backend and serve the live HTML dashboard.
- ``serve``: start the authenticated webhook and live HTML dashboard server.
- ``import-csv``: atomically and idempotently import an independent CSV statement.
- ``review-candidates``: list suggestions without confirming payments.
- ``import-yape-report``: import the payments received in the spreadsheet Yape emails.
- ``reconcile``: run deterministic reconciliation over SQLite evidence.
- ``export``: export reconciliation outcomes and counters as JSON or CSV.
"""

from __future__ import annotations

import csv
import io
import json
import os
import secrets
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path
from typing import Annotated, Any, Final

import typer
import uvicorn
from rich.console import Console
from rich.table import Table

from . import __version__
from .api import WEBHOOK_TOKEN_ENV, build_dashboard_snapshot, create_app
from .api.app import is_loopback_host
from .domain import Provider
from .ingestion import (
    YAPE_REPORT_FILENAME,
    CsvStatementError,
    WebhookIngestor,
    convert_yape_report,
    import_statement,
    validate_envelope,
)
from .ingestion.yape_report import MAX_REPORT_BYTES
from .reconciliation import ReconciliationConfig, reconcile_database
from .review_candidates import review_candidates
from .storage import Database

DEFAULT_DB: Final = Path("payment_reconciliation.sqlite3")

app = typer.Typer(
    name="payment-reconciliation",
    help="Deterministic, evidence-first payment notification ingestion and reconciliation.",
    no_args_is_help=True,
)
_console = Console()


def _demo_payload(
    event_id: str,
    text: str,
    *,
    occurred_at: str = "2026-05-01T14:30:00Z",
    source: str = "com.bcp.innovacxion.yapeapp",
    source_name: str = "Yape",
) -> dict[str, object]:
    return {
        "schema_version": 1,
        "event_id": event_id,
        "device_id": "synthetic-demo-device-01",
        "device_code": "synthetic-local-code",
        "message_type": "notification",
        "occurred_at": occurred_at,
        "source": source,
        "source_name": source_name,
        "text": text,
        "title": source_name,
        "sender": None,
        "channel_id": None,
    }


def run_flagship_demo(database: Database) -> dict[str, Any]:
    """Execute the five flagship adversarial scenarios against a real SQLite database."""
    database.initialize()
    ingestor = WebhookIngestor(database)

    pago_a = validate_envelope(
        _demo_payload(
            "demo-pago-a",
            "Cliente A***a te envió un pago por S/ 25.00\nNro. de operación: OP-DEMO-0001",
        )
    )
    pago_b = validate_envelope(
        _demo_payload(
            "demo-pago-b",
            "Cliente B***b te envió un pago por S/ 25.00\nNro. de operación: OP-DEMO-0002",
        )
    )
    evento_c = validate_envelope(
        _demo_payload(
            "demo-evento-c",
            "Cliente C***c te envió un pago por S/ 40.00",
            occurred_at="2026-05-02T10:15:00Z",
        )
    )
    amb_1 = validate_envelope(
        _demo_payload("demo-amb-1", "Cliente D***d te envió un pago por S/ 10.00")
    )
    amb_2 = validate_envelope(
        _demo_payload("demo-amb-2", "Cliente E***e te envió un pago por S/ 10.00")
    )
    unknown_fmt = validate_envelope(
        _demo_payload(
            "demo-unknown-fmt",
            "Transferencia desconocida por S/ 99.00",
            source="com.example.unknownwallet",
            source_name="UnknownWallet",
        )
    )
    pago_a_conflict = validate_envelope(
        _demo_payload(
            "demo-pago-a",
            "Cliente A***a te envió un pago por S/ 99.00\nNro. de operación: OP-DEMO-0001",
        )
    )

    # Scenario 1: 100 concurrent deliveries of Pago A -> 1 accepted, 99 no-op replays.
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda _: ingestor.ingest(pago_a), range(100)))

    # Scenarios 2, 3, 4, 5
    for payload in (pago_b, evento_c, amb_1, amb_2, unknown_fmt, pago_a_conflict):
        ingestor.ingest(payload)

    # Independent financial CSV statement (atomic & idempotent)
    csv_bytes = (
        "date,amount,currency,provider,reference,timestamp\n"
        "2026-05-01,25.00,PEN,yape,OP-DEMO-0001,2026-05-01T14:31:00Z\n"
        "2026-05-01,25.00,PEN,yape,OP-DEMO-0002,2026-05-01T14:32:00Z\n"
        "2026-05-01,10.00,PEN,yape,,\n"
        "2026-05-01,10.00,PEN,yape,,\n"
    ).encode("utf-8")
    import_statement(database, filename="demo-statement.csv", raw_bytes=csv_bytes)

    reconcile_database(database)
    return build_dashboard_snapshot(database)


def _print_snapshot(snapshot: dict[str, Any], *, console: Console) -> None:
    stats = snapshot["webhook_stats"]
    totals = snapshot["totals"]
    engine = snapshot["engine"]

    summary = Table(title=f"Payment Reconciliation v{__version__} — Summary")
    summary.add_column("Metric", style="bold")
    summary.add_column("Value", justify="right")
    summary.add_row(
        "Individually corroborated (UNAMBIGUOUS_MATCH)",
        totals["corroborated_formatted"],
    )
    summary.add_row(
        "Pending financial evidence (UNCORROBORATED)",
        totals["uncorroborated_formatted"],
    )
    summary.add_row("Aggregate ambiguous (unassigned)", totals["ambiguous_formatted"])
    summary.add_row("Admitted deliveries", str(stats["admitted_count"]))
    summary.add_row("Unique accepted effects", str(stats["accepted_count"]))
    summary.add_row("No-op retries (replays)", str(stats["replay_count"]))
    summary.add_row("Payload conflicts (409)", str(stats["conflict_count"]))
    summary.add_row("Ingestion exceptions", str(len(snapshot["ingestion_exceptions"])))
    summary.add_row("LLM inferences", str(engine["llm_inferences"]))
    summary.add_row("Inference cost", str(engine["inference_cost_usd"]))
    console.print(summary)

    outcomes_table = Table(title="Reconciliation Outcomes")
    outcomes_table.add_column("Status")
    outcomes_table.add_column("Reason")
    outcomes_table.add_column("Members", justify="right")
    outcomes_table.add_column("Amount", justify="right")
    for item in snapshot["reconciliation_outcomes"]:
        members = f"{len(item['observation_ids'])} obs / {len(item['transaction_ids'])} stmt"
        outcomes_table.add_row(
            str(item["display_label"]),
            str(item["reason_code"]),
            members,
            str(item["amount_formatted"]),
        )
    console.print(outcomes_table)


@app.command()
def demo(
    db: Annotated[
        Path | None,
        typer.Option(
            "--db",
            help=(
                "Optional new SQLite path; defaults to a fresh temporary database; "
                "an existing path is refused."
            ),
        ),
    ] = None,
    host: Annotated[
        str, typer.Option("--host", help="Bind host for the live dashboard.")
    ] = "127.0.0.1",
    port: Annotated[int, typer.Option("--port", help="Bind port for the live dashboard.")] = 8000,
    no_serve: Annotated[
        bool,
        typer.Option(
            "--no-serve",
            help="Run all 5 scenarios and exit without starting HTTP server.",
        ),
    ] = False,
) -> None:
    """Run the 5 flagship synthetic adversarial scenarios and serve the live dashboard."""
    loopback = is_loopback_host(host)
    if not no_serve and not loopback and not os.environ.get(WEBHOOK_TOKEN_ENV):
        _console.print(
            f"Refusing to serve demo off loopback: {WEBHOOK_TOKEN_ENV} "
            "must be set and non-empty.",
            markup=False,
            soft_wrap=True,
        )
        raise typer.Exit(code=2)
    if db is None:
        tmp_dir = Path(tempfile.mkdtemp(prefix="payrecon-demo-"))
        db_path = tmp_dir / "demo.sqlite3"
    else:
        db_path = db
        try:
            fd = os.open(db_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            _console.print(
                f"Refusing to overwrite existing database: {db_path}",
                markup=False,
                soft_wrap=True,
            )
            raise typer.Exit(code=2) from None
        os.close(fd)

    database = Database(db_path)
    snapshot = run_flagship_demo(database)
    _print_snapshot(snapshot, console=_console)

    if no_serve:
        return

    generated_token = False
    if not os.environ.get(WEBHOOK_TOKEN_ENV):
        # Loopback without an explicit token gets a fresh, unprinted per-run token.
        os.environ[WEBHOOK_TOKEN_ENV] = secrets.token_urlsafe(32)
        generated_token = True
    try:
        fastapi_app = create_app(
            database, demo_mode=True, require_dashboard_auth=not loopback
        )
        _console.print(f"\nLive dashboard: [bold]http://{host}:{port}/[/bold] (Ctrl+C to stop)")
        uvicorn.run(fastapi_app, host=host, port=port, log_level="warning")
    finally:
        if generated_token:
            os.environ.pop(WEBHOOK_TOKEN_ENV, None)


@app.command()
def serve(
    db: Annotated[Path, typer.Option("--db", help="SQLite database path.")] = DEFAULT_DB,
    host: Annotated[str, typer.Option("--host", help="Bind host.")] = "127.0.0.1",
    port: Annotated[int, typer.Option("--port", help="Bind port.")] = 8000,
) -> None:
    """Start the authenticated webhook and live HTML dashboard server."""
    if not os.environ.get(WEBHOOK_TOKEN_ENV):
        _console.print(
            f"[red]Refusing to start:[/red] {WEBHOOK_TOKEN_ENV} must be set and non-empty."
        )
        raise typer.Exit(code=2)
    database = Database(db)
    fastapi_app = create_app(
        database, demo_mode=False, require_dashboard_auth=not is_loopback_host(host)
    )
    _console.print(f"Serving dashboard & webhook on [bold]http://{host}:{port}/[/bold]")
    uvicorn.run(fastapi_app, host=host, port=port, log_level="info")


@app.command("import-csv")
def import_csv_cmd(
    csv_path: Annotated[Path, typer.Argument(help="Path to the financial statement CSV file.")],
    db: Annotated[Path, typer.Option("--db", help="SQLite database path.")] = DEFAULT_DB,
) -> None:
    """Atomically and idempotently import a homogeneous-provider statement CSV."""
    if not csv_path.is_file():
        _console.print(f"[red]File not found:[/red] {csv_path}")
        raise typer.Exit(code=2)
    _import_statement(db, filename=csv_path.name, raw_bytes=csv_path.read_bytes())


@app.command("import-yape-report")
def import_yape_report_cmd(
    report_path: Annotated[
        Path, typer.Argument(help="Path to the ReporteTransacciones .xlsx file from Yape.")
    ],
    db: Annotated[Path, typer.Option("--db", help="SQLite database path.")] = DEFAULT_DB,
) -> None:
    """Import received Yape payments (4 MiB max). Reject overlapping reports."""
    if not report_path.is_file():
        _console.print(f"[red]File not found:[/red] {report_path}")
        raise typer.Exit(code=2)
    try:
        with report_path.open("rb") as stream:
            report = convert_yape_report(stream.read(MAX_REPORT_BYTES + 1))
    except OSError:
        _console.print("[red]Import rejected:[/red] yape_report_unreadable")
        raise typer.Exit(code=1) from None
    except CsvStatementError as exc:
        _console.print(f"[red]Import rejected:[/red] {exc}")
        raise typer.Exit(code=1) from None
    _import_statement(
        db, filename=YAPE_REPORT_FILENAME, raw_bytes=report.csv_bytes,
        report_rows=report.source_rows,
    )
    _console.print(f"Skipped {report.skipped} payment(s) you sent or withdrew.")


def _import_statement(
    db: Path, *, filename: str, raw_bytes: bytes, report_rows: tuple[int, ...] | None = None
) -> None:
    database = Database(db)
    database.initialize()
    try:
        result = import_statement(
            database, filename=filename, raw_bytes=raw_bytes, report_rows=report_rows
        )
    except CsvStatementError as exc:
        _console.print(f"[red]Import rejected:[/red] {exc}")
        raise typer.Exit(code=1) from None
    status = "replayed (no-op)" if result.replayed else "imported"
    _console.print(
        f"Statement [bold]{result.statement_id}[/bold]: {result.row_count} row(s) — {status}"
    )


def _existing_database(path: Path) -> Database:
    """Open a database that must exist: a mistyped path is not an empty result."""
    if not path.is_file():
        _console.print(f"Database not found: {path}", markup=False, soft_wrap=True)
        raise typer.Exit(code=2)
    database = Database(path)
    database.initialize()
    return database


@app.command()
def reconcile(
    db: Annotated[Path, typer.Option("--db", help="SQLite database path.")] = DEFAULT_DB,
    provider: Annotated[
        Provider | None,
        typer.Option("--provider", help="Optional provider scope filter (yape or plin)."),
    ] = None,
    date_from: Annotated[
        str | None,
        typer.Option(
            "--date-from",
            help="Optional inclusive start date (YYYY-MM-DD), not after --date-to.",
        ),
    ] = None,
    date_to: Annotated[
        str | None,
        typer.Option(
            "--date-to",
            help="Optional inclusive end date (YYYY-MM-DD), not before --date-from.",
        ),
    ] = None,
    window_minutes: Annotated[
        int,
        typer.Option("--window-minutes", min=0, help="Intraday candidate window in minutes."),
    ] = 15,
) -> None:
    """Run deterministic reconciliation on the SQLite database."""
    try:
        start_date = date.fromisoformat(date_from) if date_from else None
        end_date = date.fromisoformat(date_to) if date_to else None
    except ValueError:
        _console.print("[red]Invalid date format:[/red] expected YYYY-MM-DD.")
        raise typer.Exit(code=2) from None
    if start_date is not None and end_date is not None and start_date > end_date:
        _console.print(
            "[red]Invalid date range:[/red] --date-from must be on or before --date-to."
        )
        raise typer.Exit(code=2)

    database = _existing_database(db)
    cfg = ReconciliationConfig(intraday_window=timedelta(minutes=window_minutes))
    result = reconcile_database(
        database,
        config=cfg,
        provider=provider,
        date_from=start_date,
        date_to=end_date,
    )
    snapshot = build_dashboard_snapshot(database)
    _print_snapshot(snapshot, console=_console)
    if result.unchecked_crossing_outcomes:
        _console.print(
            f"Not re-checked: {result.unchecked_crossing_outcomes} earlier result(s) cross this"
            " filter and were kept as they were."
            " Run reconcile without filters to include new evidence.",
            soft_wrap=True,
        )


@app.command("review-candidates")
def review_candidates_cmd(
    db: Annotated[Path, typer.Option("--db", help="SQLite database path.")] = DEFAULT_DB,
) -> None:
    """List unique 15-minute suggestions after reconcile, without confirming payments."""
    found = False
    for obs, txn in review_candidates(_existing_database(db)):
        found = True
        amount = obs.money.amount_minor
        assert txn.source_timestamp is not None
        typer.echo(
            f"Candidate for review (not confirmed): {obs.provider.value} "
            f"{obs.money.currency} {amount // 100}.{amount % 100:02d}\n"
            f"Notification: {obs.observed_at.isoformat()} {obs.observation_id}\n"
            f"Statement: {txn.source_timestamp.isoformat()} {txn.transaction_id}"
        )
    if not found:
        typer.echo("No candidates for review.")


@app.command()
def export(
    db: Annotated[Path, typer.Option("--db", help="SQLite database path.")] = DEFAULT_DB,
    fmt: Annotated[
        str,
        typer.Option("--format", help="Output format: json or csv."),
    ] = "json",
    output: Annotated[
        Path | None,
        typer.Option("--output", "-o", help="Optional output file path; defaults to stdout."),
    ] = None,
) -> None:
    """Export reconciliation outcomes and counters as JSON or CSV."""
    fmt_lower = fmt.lower()
    if fmt_lower not in ("json", "csv"):
        _console.print("[red]Unsupported format:[/red] use 'json' or 'csv'.")
        raise typer.Exit(code=2)

    database = _existing_database(db)
    snapshot = build_dashboard_snapshot(database)

    if fmt_lower == "json":
        rendered = json.dumps(snapshot, indent=2) + "\n"
    else:
        buf = io.StringIO()
        writer = csv.writer(buf, lineterminator="\n")
        writer.writerow(
            [
                "origin",
                "outcome_id",
                "outcome_class",
                "display_label",
                "reason_code",
                "amount_minor",
                "currency",
                "observation_count",
                "transaction_count",
                "created_at",
            ]
        )
        for item in snapshot["reconciliation_outcomes"]:
            writer.writerow(
                [
                    item["origin"],
                    item["outcome_id"],
                    item["outcome_class"],
                    item["display_label"],
                    item["reason_code"],
                    item["amount_minor"],
                    item["currency"],
                    len(item["observation_ids"]),
                    len(item["transaction_ids"]),
                    item["created_at"],
                ]
            )
        for exc in snapshot["ingestion_exceptions"]:
            writer.writerow(
                [
                    exc["origin"],
                    exc["outcome_id"],
                    exc["outcome_class"],
                    exc["display_label"],
                    exc["reason_code"],
                    0,
                    "PEN",
                    0,
                    0,
                    exc["created_at"],
                ]
            )
        rendered = buf.getvalue()

    if output is not None:
        output.write_text(rendered, encoding="utf-8")
        _console.print(f"Exported {fmt_lower.upper()} to [bold]{output}[/bold]")
    else:
        typer.echo(rendered, nl=False)


def main() -> None:
    """Console script entry point."""
    app()


if __name__ == "__main__":
    main()
