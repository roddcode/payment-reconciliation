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
    SQLite --> CLI["cli.py\ndemo · serve · import-csv · import-yape-report · reconcile · review-candidates · export"]
```

## Four distinct identities

The four domain identities never collapse into one another:

| Identity | Scope | Derivation |
| --- | --- | --- |
| `delivery_id` | One logical webhook delivery, stable across retries | `"dlv_" + sha256("v1\x1f" + device_digest + "\x1f" + source_event_id)[:32]` |
| `source_event_id` | Opaque event ID as observed on the device | Supplied by collector (`1..128` chars) |
| `observation_id` | One persisted parsed notification observation | `"obs_" + sha256(delivery_id)[:32]` |
| `transaction_id` | One financial movement from a statement CSV row | `"txn_" + sha256(statement_id + ":" + row_number)[:32]` |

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

`review_candidates.py` reads observations, scoped statement rows and stored outcomes in one
snapshot. Sorted timestamp indexes check both sides for competitors, including evidence received
since reconciliation. Only the `review-candidates` command displays these suggestions.

The simulator reads the same `review_candidates` generator as the CLI before closing each
synthetic database. Only the simulator sees the original payment IDs. It compares those IDs per
suggestion and pools counts across seeds before dividing correct suggestions by all suggestions.

## Command safety and statement scope

Initialization adds nullable `statements.source_kind` to pre-release databases in one transaction.
Old rows keep `NULL`; only legacy Yape statements with the fixed report filename are treated as
reports. New imports record `csv` or `yape_report`. After the replay check and before inserting,
`record_statement` compares incoming report amounts and UTC seconds to earlier reports under the
same `BEGIN IMMEDIATE`. It indexes only incoming keys in memory and scans earlier report rows.

The Yape reader caps input at 4 MiB on disk, 16 MiB of declared uncompressed data, 256 ZIP entries, and 10,000 rows by 64 columns on the first worksheet. It checks ZIP metadata before opening the workbook in read-only mode and checks streamed rows independently of declared dimensions.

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
  its in-scope members are skipped, and unrelated in-scope members are still reclassified. The run
  result counts those outcomes as unchecked and the CLI reports them.
  Variable-length outcome delete lists are deduplicated, sorted, and chunked with
  `itertools.batched` under SQLite's `SQLITE_LIMIT_VARIABLE_NUMBER`.
- **Security boundaries:** Access to the dashboard is decided once at startup from the bind host, and
  notification text never reaches storage. [`SECURITY.md`](../SECURITY.md) owns the threat model,
  the controls, and what is stored.

For the full normative specification (schema DDL, wire contract, normative cohorts S1–S8), see
[`docs/SPEC.md`](SPEC.md).
