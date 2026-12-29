"""Live server-rendered dashboard and JSON snapshot over SQLite.

Reads directly from SQLite WAL snapshots and renders a clean, responsive HTML
interface styled selectively after Tabler's card, badge, and table primitives
with zero Node/React build and zero external CDN dependencies.

Privacy invariant: only identifiers, counts, integer minor-unit totals,
reason codes, and fixed explanations are exposed. Notification text, sender
names, device codes, clear-text references, and bearer tokens never appear.
"""

from __future__ import annotations

import html
from typing import Any

from .. import __version__
from ..storage import Database, StoredOutcome, read_observations_from_connection
from ..storage.database import (
    read_outcomes_from_connection,
    read_transactions_from_connection,
    read_webhook_stats_from_connection,
)


def format_pen_minor(amount_minor: int) -> str:
    """Format exact integer minor units as ``S/ X.YY`` without using ``float``."""
    sign = "-" if amount_minor < 0 else ""
    absolute = abs(amount_minor)
    major, minor = divmod(absolute, 100)
    return f"{sign}S/ {major:,}.{minor:02d}"


def _display_label(outcome: StoredOutcome) -> str:
    if outcome.origin == "ingestion":
        return "REJECTED" if outcome.reason_code != "EVENT_ID_CONFLICT" else "CONFLICT"
    if (
        outcome.outcome_class == "UNMATCHED"
        and outcome.observation_ids
        and not outcome.transaction_ids
    ):
        return "UNCORROBORATED"
    return outcome.outcome_class


def build_dashboard_snapshot(database: Database) -> dict[str, Any]:
    """Read a consistent snapshot of SQLite state for both JSON API and HTML UI."""
    with database.read_snapshot() as connection:
        stats = read_webhook_stats_from_connection(connection)
        observations = read_observations_from_connection(connection)
        transactions = read_transactions_from_connection(connection)
        outcomes = read_outcomes_from_connection(connection)

    obs_by_id = {obs.observation_id: obs for obs in observations}
    txn_by_id = {txn.transaction_id: txn for txn in transactions}

    reconciliation_items: list[dict[str, Any]] = []
    ingestion_items: list[dict[str, Any]] = []

    corroborated_minor = 0
    uncorroborated_minor = 0
    ambiguous_minor = 0
    unmatched_statement_minor = 0
    seen_corroborated_txns: set[str] = set()
    seen_uncorroborated_obs: set[str] = set()
    seen_ambiguous_obs: set[str] = set()

    counts_by_class: dict[str, int] = {
        "UNAMBIGUOUS_MATCH": 0,
        "AGGREGATE_AMBIGUOUS": 0,
        "UNMATCHED": 0,
        "CONTRADICTORY": 0,
    }

    for outcome in outcomes:
        if outcome.origin == "ingestion":
            ingestion_items.append(
                {
                    "outcome_id": outcome.outcome_id,
                    "origin": outcome.origin,
                    "outcome_class": outcome.outcome_class,
                    "display_label": _display_label(outcome),
                    "reason_code": outcome.reason_code,
                    "explanation": outcome.explanation,
                    "delivery_id": outcome.delivery_id,
                    "created_at": outcome.created_at.isoformat().replace("+00:00", "Z"),
                }
            )
            continue

        counts_by_class[outcome.outcome_class] = (
            counts_by_class.get(outcome.outcome_class, 0) + 1
        )

        # Compute exact minor-unit amount for display without double-counting.
        if outcome.outcome_class == "UNAMBIGUOUS_MATCH":
            amount_minor = sum(
                txn_by_id[tid].money.amount_minor
                for tid in outcome.transaction_ids
                if tid in txn_by_id
            )
            for tid in outcome.transaction_ids:
                if tid in txn_by_id and tid not in seen_corroborated_txns:
                    seen_corroborated_txns.add(tid)
                    corroborated_minor += txn_by_id[tid].money.amount_minor
        elif outcome.outcome_class == "AGGREGATE_AMBIGUOUS":
            amount_minor = sum(
                obs_by_id[oid].money.amount_minor
                for oid in outcome.observation_ids
                if oid in obs_by_id
            )
            for oid in outcome.observation_ids:
                if oid in obs_by_id and oid not in seen_ambiguous_obs:
                    seen_ambiguous_obs.add(oid)
                    ambiguous_minor += obs_by_id[oid].money.amount_minor
        elif outcome.observation_ids and not outcome.transaction_ids:
            amount_minor = sum(
                obs_by_id[oid].money.amount_minor
                for oid in outcome.observation_ids
                if oid in obs_by_id
            )
            for oid in outcome.observation_ids:
                if oid in obs_by_id and oid not in seen_uncorroborated_obs:
                    seen_uncorroborated_obs.add(oid)
                    uncorroborated_minor += obs_by_id[oid].money.amount_minor
        elif outcome.transaction_ids and not outcome.observation_ids:
            amount_minor = sum(
                txn_by_id[tid].money.amount_minor
                for tid in outcome.transaction_ids
                if tid in txn_by_id
            )
            unmatched_statement_minor += amount_minor
        else:
            amount_minor = sum(
                obs_by_id[oid].money.amount_minor
                for oid in outcome.observation_ids
                if oid in obs_by_id
            )

        reconciliation_items.append(
            {
                "outcome_id": outcome.outcome_id,
                "origin": outcome.origin,
                "outcome_class": outcome.outcome_class,
                "display_label": _display_label(outcome),
                "reason_code": outcome.reason_code,
                "explanation": outcome.explanation,
                "role": outcome.role,
                "observation_ids": list(outcome.observation_ids),
                "transaction_ids": list(outcome.transaction_ids),
                "amount_minor": amount_minor,
                "amount_formatted": format_pen_minor(amount_minor),
                "currency": "PEN",
                "created_at": outcome.created_at.isoformat().replace("+00:00", "Z"),
            }
        )

    return {
        "version": __version__,
        "engine": {
            "deterministic": True,
            "storage": "sqlite-wal",
            "llm_inferences": 0,
            "inference_cost_usd": "$0.00",
        },
        "webhook_stats": {
            "accepted_count": stats.accepted_count,
            "replay_count": stats.replay_count,
            "conflict_count": stats.conflict_count,
            "admitted_count": stats.admitted_count,
            "retry_count": stats.retry_count,
        },
        "evidence_counts": {
            "observations": len(observations),
            "transactions": len(transactions),
        },
        "totals": {
            "corroborated_minor": corroborated_minor,
            "corroborated_formatted": format_pen_minor(corroborated_minor),
            "uncorroborated_minor": uncorroborated_minor,
            "uncorroborated_formatted": format_pen_minor(uncorroborated_minor),
            "ambiguous_minor": ambiguous_minor,
            "ambiguous_formatted": format_pen_minor(ambiguous_minor),
            "unmatched_statement_minor": unmatched_statement_minor,
            "unmatched_statement_formatted": format_pen_minor(unmatched_statement_minor),
        },
        "counts_by_class": counts_by_class,
        "reconciliation_outcomes": reconciliation_items,
        "ingestion_exceptions": ingestion_items,
    }


def _badge_class(outcome_class: str, display_label: str) -> str:
    if outcome_class == "UNAMBIGUOUS_MATCH":
        return "badge-matched"
    if outcome_class == "AGGREGATE_AMBIGUOUS":
        return "badge-ambiguous"
    if outcome_class == "CONTRADICTORY":
        return "badge-contradictory"
    if display_label == "UNCORROBORATED":
        return "badge-uncorroborated"
    return "badge-unmatched"


def _badge_text(outcome_class: str, display_label: str) -> str:
    mapping = {
        "UNAMBIGUOUS_MATCH": "Matched",
        "AGGREGATE_AMBIGUOUS": "Ambiguous",
        "UNCORROBORATED": "Uncorroborated",
        "UNMATCHED": "Unmatched",
        "CONTRADICTORY": "Contradictory",
        "REJECTED": "Rejected",
        "CONFLICT": "409 Conflict",
    }
    return mapping.get(display_label, mapping.get(outcome_class, display_label))


def render_dashboard_html(snapshot: dict[str, Any], *, demo_mode: bool = False) -> str:
    """Render the responsive Tabler-styled HTML dashboard from a live snapshot."""
    totals = snapshot["totals"]
    stats = snapshot["webhook_stats"]
    engine = snapshot["engine"]
    outcomes: list[dict[str, Any]] = snapshot["reconciliation_outcomes"]
    exceptions: list[dict[str, Any]] = snapshot["ingestion_exceptions"]

    mode_badge = (
        '<span class="pill pill-demo">Synthetic demo</span>'
        if demo_mode
        else '<span class="pill pill-live">Live SQLite</span>'
    )

    outcome_rows: list[str] = []
    for item in outcomes:
        badge_cls = _badge_class(item["outcome_class"], item["display_label"])
        badge_lbl = html.escape(_badge_text(item["outcome_class"], item["display_label"]))
        obs_n = len(item["observation_ids"])
        txn_n = len(item["transaction_ids"])
        members_meta = f"{obs_n} obs &middot; {txn_n} stmt"
        outcome_rows.append(
            "<tr>"
            f'<td class="mono">{html.escape(item["outcome_id"][:14])}</td>'
            f'<td><span class="badge {badge_cls}">{badge_lbl}</span></td>'
            f'<td class="mono">{html.escape(item["reason_code"])}</td>'
            f'<td class="muted">{members_meta}</td>'
            f'<td class="explanation">{html.escape(item["explanation"])}</td>'
            f'<td class="amount">{html.escape(item["amount_formatted"])}</td>'
            "</tr>"
        )
    if not outcome_rows:
        outcome_rows.append(
            '<tr><td colspan="6" class="empty">No reconciliation outcomes recorded yet. '
            'Run <code>payment-reconciliation reconcile</code> or <code>demo</code>.</td></tr>'
        )

    exception_rows: list[str] = []
    for exc in exceptions:
        badge_lbl = html.escape(_badge_text(exc["outcome_class"], exc["display_label"]))
        delivery_ref = html.escape((exc["delivery_id"] or "—")[:16])
        exception_rows.append(
            "<tr>"
            f'<td class="mono">{delivery_ref}</td>'
            f'<td><span class="badge badge-contradictory">{badge_lbl}</span></td>'
            f'<td class="mono">{html.escape(exc["reason_code"])}</td>'
            f'<td class="explanation">{html.escape(exc["explanation"])}</td>'
            "</tr>"
        )
    if not exception_rows:
        exception_rows.append(
            '<tr><td colspan="4" class="empty">No ingestion exceptions recorded.</td></tr>'
        )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Payment Reconciliation — Evidence-first engine</title>
  <style>
    :root {{
      --tblr-bg: #f6f8fb;
      --tblr-surface: #ffffff;
      --tblr-border: #e6e7e9;
      --tblr-text: #182433;
      --tblr-muted: #626976;
      --tblr-green: #2fb344;
      --tblr-green-lt: #eaf7ec;
      --tblr-amber: #f59f00;
      --tblr-amber-lt: #fef5e5;
      --tblr-blue: #206bc4;
      --tblr-blue-lt: #e8f0fa;
      --tblr-red: #d63939;
      --tblr-red-lt: #fbeaea;
      --tblr-purple: #ae3ec9;
      --tblr-purple-lt: #f7ebfa;
      --radius: 8px;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "Inter", "Segoe UI", Roboto, sans-serif;
      background: var(--tblr-bg);
      color: var(--tblr-text);
      line-height: 1.5;
    }}
    .container {{
      max-width: 1120px;
      margin: 0 auto;
      padding: 24px 16px 48px;
    }}
    .header {{
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      margin-bottom: 24px;
    }}
    .title-group h1 {{
      margin: 0;
      font-size: 1.375rem;
      font-weight: 700;
      letter-spacing: -0.02em;
    }}
    .subtitle {{
      color: var(--tblr-muted);
      font-size: 0.875rem;
      margin-top: 2px;
    }}
    .header-meta {{
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 8px;
    }}
    .pill {{
      display: inline-flex;
      align-items: center;
      padding: 4px 10px;
      border-radius: 999px;
      font-size: 0.75rem;
      font-weight: 600;
      border: 1px solid var(--tblr-border);
      background: var(--tblr-surface);
    }}
    .pill-demo {{
      color: var(--tblr-blue); background: var(--tblr-blue-lt); border-color: #c5dcf5;
    }}
    .pill-live {{
      color: var(--tblr-green); background: var(--tblr-green-lt); border-color: #c1e8c7;
    }}
    .btn {{
      cursor: pointer;
      padding: 6px 12px;
      border-radius: 6px;
      border: 1px solid var(--tblr-border);
      background: var(--tblr-surface);
      color: var(--tblr-text);
      font-size: 0.8125rem;
      font-weight: 600;
    }}
    .btn:hover {{ background: #f1f3f5; }}
    .kpi-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
      gap: 16px;
      margin-bottom: 24px;
    }}
    .card {{
      background: var(--tblr-surface);
      border: 1px solid var(--tblr-border);
      border-radius: var(--radius);
      padding: 16px 20px;
    }}
    .kpi-label {{
      font-size: 0.75rem;
      font-weight: 600;
      text-transform: uppercase;
      letter-spacing: 0.04em;
      color: var(--tblr-muted);
    }}
    .kpi-value {{
      font-size: 1.625rem;
      font-weight: 700;
      font-variant-numeric: tabular-nums;
      margin-top: 6px;
    }}
    .kpi-note {{
      font-size: 0.75rem;
      color: var(--tblr-muted);
      margin-top: 4px;
    }}
    .kpi-green .kpi-value {{ color: var(--tblr-green); }}
    .kpi-amber .kpi-value {{ color: #b77400; }}
    .kpi-blue .kpi-value {{ color: var(--tblr-blue); }}
    .kpi-purple .kpi-value {{ color: var(--tblr-purple); }}
    .section-card {{
      background: var(--tblr-surface);
      border: 1px solid var(--tblr-border);
      border-radius: var(--radius);
      margin-bottom: 20px;
      overflow: hidden;
    }}
    .section-header {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      padding: 14px 20px;
      border-bottom: 1px solid var(--tblr-border);
    }}
    .section-header h2 {{
      margin: 0;
      font-size: 0.9375rem;
      font-weight: 700;
    }}
    .section-header span {{
      font-size: 0.75rem;
      color: var(--tblr-muted);
    }}
    .table-wrap {{ overflow-x: auto; }}
    table {{
      width: 100%;
      border-collapse: collapse;
      font-size: 0.875rem;
    }}
    th, td {{
      text-align: left;
      padding: 10px 16px;
      border-bottom: 1px solid var(--tblr-border);
      vertical-align: middle;
    }}
    th {{
      font-size: 0.75rem;
      font-weight: 600;
      text-transform: uppercase;
      letter-spacing: 0.04em;
      color: var(--tblr-muted);
      background: #fafbfc;
    }}
    tr:last-child td {{ border-bottom: none; }}
    .mono {{
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 0.8125rem;
      white-space: nowrap;
    }}
    .muted {{ color: var(--tblr-muted); white-space: nowrap; font-size: 0.8125rem; }}
    .explanation {{ color: var(--tblr-muted); font-size: 0.8125rem; max-width: 440px; }}
    .amount {{
      text-align: right;
      font-weight: 700;
      font-variant-numeric: tabular-nums;
      white-space: nowrap;
    }}
    .badge {{
      display: inline-block;
      padding: 2px 8px;
      border-radius: 4px;
      font-size: 0.75rem;
      font-weight: 600;
      white-space: nowrap;
    }}
    .badge-matched {{ color: #1b7e2c; background: var(--tblr-green-lt); }}
    .badge-uncorroborated {{ color: #9c6300; background: var(--tblr-amber-lt); }}
    .badge-ambiguous {{ color: #7e2299; background: var(--tblr-purple-lt); }}
    .badge-contradictory {{ color: #a82020; background: var(--tblr-red-lt); }}
    .badge-unmatched {{ color: var(--tblr-muted); background: #eef0f2; }}
    .empty {{ text-align: center; color: var(--tblr-muted); padding: 24px 16px; }}
    .footer {{
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      gap: 8px;
      padding-top: 8px;
      font-size: 0.8125rem;
      color: var(--tblr-muted);
    }}
    .footer strong {{ color: var(--tblr-text); }}
  </style>
</head>
<body>
  <div class="container">
    <header class="header">
      <div class="title-group">
        <h1>Payment Reconciliation</h1>
        <div class="subtitle">
          Evidence-first payment engine &mdash; a notification is never a confirmed payment
        </div>
      </div>
      <div class="header-meta">
        {mode_badge}
        <span class="pill">0 LLM calls &middot; {html.escape(engine["inference_cost_usd"])}</span>
        <button class="btn" type="button" onclick="window.location.reload()">Refresh</button>
      </div>
    </header>

    <section class="kpi-grid" aria-label="Reconciliation summary">
      <div class="card kpi-green">
        <div class="kpi-label">Individually corroborated</div>
        <div class="kpi-value">{html.escape(totals["corroborated_formatted"])}</div>
        <div class="kpi-note">
          {snapshot["counts_by_class"]["UNAMBIGUOUS_MATCH"]} unambiguous 1:1 match(es)
        </div>
      </div>
      <div class="card kpi-amber">
        <div class="kpi-label">Pending financial evidence</div>
        <div class="kpi-value">{html.escape(totals["uncorroborated_formatted"])}</div>
        <div class="kpi-note">Observations without statement backing</div>
      </div>
      <div class="card kpi-blue">
        <div class="kpi-label">No-op retries</div>
        <div class="kpi-value">{stats["replay_count"]}</div>
        <div class="kpi-note">
          {stats["admitted_count"]} admitted &middot; {stats["accepted_count"]} unique
          &middot; {stats["conflict_count"]} conflict(s)
        </div>
      </div>
      <div class="card kpi-purple">
        <div class="kpi-label">Aggregate ambiguous</div>
        <div class="kpi-value">{html.escape(totals["ambiguous_formatted"])}</div>
        <div class="kpi-note">
          {snapshot["counts_by_class"]["AGGREGATE_AMBIGUOUS"]} cohort(s)
          &middot; never individually assigned
        </div>
      </div>
    </section>

    <section class="section-card">
      <div class="section-header">
        <h2>Reconciliation outcomes</h2>
        <span>
          {len(outcomes)} outcome(s) &middot; {snapshot["evidence_counts"]["observations"]}
          observations &middot; {snapshot["evidence_counts"]["transactions"]} statement rows
        </span>
      </div>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Outcome</th>
              <th>Status</th>
              <th>Reason code</th>
              <th>Members</th>
              <th>Explanation</th>
              <th style="text-align:right">Amount</th>
            </tr>
          </thead>
          <tbody>
            {"".join(outcome_rows)}
          </tbody>
        </table>
      </div>
    </section>

    <section class="section-card">
      <div class="section-header">
        <h2>Ingestion exceptions</h2>
        <span>{len(exceptions)} recorded &middot; never counted as money</span>
      </div>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Delivery</th>
              <th>Status</th>
              <th>Reason code</th>
              <th>Explanation</th>
            </tr>
          </thead>
          <tbody>
            {"".join(exception_rows)}
          </tbody>
        </table>
      </div>
    </section>

    <footer class="footer">
      <div>
        Deterministic engine &middot; <strong>SQLite WAL</strong>
        &middot; v{html.escape(snapshot["version"])}
      </div>
      <div>
        <strong>{engine["llm_inferences"]} LLM calls</strong>
        &middot; Inference cost: <strong>{html.escape(engine["inference_cost_usd"])}</strong>
      </div>
    </footer>
  </div>
</body>
</html>
"""


__all__ = [
    "build_dashboard_snapshot",
    "format_pen_minor",
    "render_dashboard_html",
]
