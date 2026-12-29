# Architecture (v0.1)

`payment-reconciliation` is built around one invariant: **a payment notification is not a payment**.
Notification observations and independent financial statement rows stay separated in storage and
are correlated deterministically without any LLM in the runtime.

## Component overview

```mermaid
flowchart LR
    Collector["AndroidMessage487 Webhook\n(POST /webhooks/android-message487)"] --> Ingestion["ingestion/\nEnvelope · Hash · Parsers"]
    CSV["Independent CSV Statement\n(import-csv)"] --> Ingestion
    Ingestion --> SQLite["storage/\nSQLite WAL · BEGIN IMMEDIATE"]
    SQLite --> Recon["reconciliation/\n6-Phase Classifier"]
    Recon --> Adapter["tieout_adapter.py\n(Date-only boundary)"]
    Adapter --> Tieout["_tieout/\nVendored tieout 0.1.0"]
    SQLite --> API["api/\nLive HTML Dashboard + JSON API"]
    SQLite --> CLI["cli.py\ndemo · serve · import-csv · reconcile · export"]
```

## Five distinct identities

The five domain identities never collapse into one another:

| Identity | Scope | Derivation |
| --- | --- | --- |
| `delivery_id` | One logical webhook delivery, stable across retries | `"dlv_" + sha256("v1\x1f" + device_digest + "\x1f" + source_event_id)[:32]` |
| `source_event_id` | Opaque event ID as observed on the device | Supplied by collector (`1..128` chars) |
| `observation_id` | One persisted parsed notification observation | `"obs_" + sha256(delivery_id)[:32]` |
| `transaction_id` | One financial movement from a statement CSV row | `"txn_" + sha256(statement_id + ":" + row_number)[:32]` |
| `obligation_id` | Optional commercial sale/invoice (independent dimension) | Caller-supplied (`1..64` chars) |

## Six-phase deterministic reconciliation

1. **Scope & time cohorts:** Observations and statement rows are grouped by provider scope and
   time compatibility (intraday window when both instants exist, otherwise exact calendar date
   `observed_on == booked_on`). Amounts and currencies never pre-filter cohorts. Shared references
   with an unknown statement provider scope are isolated as `SCOPE_UNKNOWN`.
2. **Reference conflicts (before currency partitioning):** A shared non-empty reference in a known
   scope carrying an incompatible amount or currency becomes `CONTRADICTORY` / `CONFLICTING_REFERENCE`.
3. **Currency partitioning:** Remaining cohort members are split strictly by ISO 4217 currency.
4. **1:1 reference settlement:** Unique mutual shared references with exact amount, currency, and
   admissible time settle as `UNAMBIGUOUS_MATCH` / `MATCHED_REFERENCE` (`role = MATCHED`).
5. **Group arithmetic via `_tieout`:** Remaining members are evaluated for 1:1, 1:N, and N:1
   exact minor-unit sums. A single complete balanced member set is `AGGREGATE_AMBIGUOUS` /
   `AGGREGATE_TOTALS_MATCH` (`role = MEMBER`, never individually paired). Competing complete sets,
   partial assignments, or budget exhaustion become `UNMATCHED` / `SUBSET_EXHAUSTED`.
6. **Unmatched:** Remaining observations become `NO_FINANCIAL_BACKING` or `NO_CANDIDATE_IN_WINDOW`;
   remaining statement rows become `NO_NOTIFICATION`.

## Command safety and statement scope

- **Exclusive demo database creation:** `demo --db` claims an explicit SQLite path with exclusive
  creation and refuses an existing path with exit code `2` without touching its schema, rows, or
  counters. Omitting `--db` keeps the fresh temporary database path.
- **Ordered date range before SQLite:** `reconcile` parses `--date-from` and `--date-to`, rejects
  `--date-from` later than `--date-to` with exit code `2`, and only then opens SQLite. Equal dates
  remain valid.
- **Homogeneous statement provider scope:** CSV import derives one provider scope across every
  data row. Blank cells and named providers are distinct scopes regardless of ordering, so mixing
  them rejects the whole file as `csv_bad_provider` without widening the statement scope.

## Concurrency, isolation, and privacy

- **Single-writer transactions:** Every write path (webhook delivery, CSV import, reconciliation
  run) executes inside one SQLite `BEGIN IMMEDIATE` transaction in WAL mode. Concurrent deliveries
  and concurrent reconciliation runs serialize cleanly without stale overwrites.
- **Scoped/period replacement:** Reconciling a specific `provider` or date range replaces only
  `origin = 'reconciliation'` outcomes whose members it reclassifies, leaving other scopes,
  periods, and `origin = 'ingestion'` exceptions intact. If an existing outcome has both in-scope
  and out-of-scope members (for example a cross-midnight match), the whole outcome is preserved,
  its in-scope members are skipped, and unrelated in-scope members are still reclassified.
  Variable-length outcome delete lists are deduplicated, sorted, and chunked with
  `itertools.batched` under SQLite's `SQLITE_LIMIT_VARIABLE_NUMBER`.
- **Stored data and minimization:** SQLite stores `source_event_id`, CSV filenames, `transport_scope`
  (device digest prefix), delivery/observation/transaction/statement identifiers, canonical and
  content SHA-256 digests, unsalted SHA-256 of normalized references (enumerable when short),
  amounts, currencies, provider/parser versions, timestamps, row counts, outcome records and
  explanations, and webhook counters. Raw notification text, sender names, device codes, clear-text
  references, Yape security codes, and bearer tokens are never stored in SQLite or emitted in logs,
  API responses, or the HTML dashboard.
- **Bind-host dashboard access:** Access is decided once at startup from the bind host. Loopback
  literals (`ipaddress.ip_address(host).is_loopback`) and `localhost` keep the dashboard anonymous;
  every other host requires the webhook bearer token on `/`, `/api/summary`, and `/api/outcomes`,
  while `/health` stays public. `Host`, `X-Forwarded-*`, and peer address are never consulted.
  Bearer over plain HTTP is not encrypted and browsers cannot attach the header themselves, so
  loopback or a tunnel is the way to view the page.
- **Per-run demo tokens:** `demo` has no fixed fallback token. On loopback without
  `PAYRECON_WEBHOOK_TOKEN`, it generates `secrets.token_urlsafe` per run and never prints or logs
  it. Off loopback it exits `2` before creating a database unless the env token is set (then
  dashboard auth is on); `demo --no-serve` needs no token.

For the full normative specification (schema DDL, wire contract, normative cohorts S1–S8), see
[`docs/SPEC.md`](SPEC.md).
