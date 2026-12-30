# Limitations and Non-Goals (v0.1)

This document states explicitly what v0.1 **does not do** and what has **not yet been verified**.

## Verification status

- **Synthetic fixtures only:** All parsers, statements, tests, benchmarks, and the flagship demo
  use synthetic/anonymized data.
- **No physical Android verification yet:** The `AndroidMessage487` webhook contract was derived
  from the audited v1.2.1 and v1.3.0 source code. A debug build of v1.3.0 has delivered synthetic
  notifications to this webhook from an Android 15 emulator. Physical validation with an
  Android device, real Yape notifications, and an official bank/wallet statement export is pending.

## Wallet and currency scope

- **Reported Yape and Plin messages are never confirmed one by one:** Unrelated public projects
  report the same Yape text: payer, amount and a 3-digit security code, with no operation number.
  Two of them report the BBVA text for Plin, which has no number either. `yape/v2` and
  `plin/bbva/v1` read both, but without a reference those payments can only be ambiguous or
  unmatched. We have not verified either message on a phone.
- **Android 15 and later can hide the text:** The system hides notification content from listener
  apps when it detects a code. The [collector guide](../examples/android-message487/README.md)
  lists what triggered it on an emulator.
- **Three message formats only:** Any other wording is rejected explicitly as
  `UNKNOWN_PROVIDER_FORMAT` until it is registered as a new parser version. Plin is sent by each
  bank's own app, and only the BBVA message is registered.
- **Workbook limits:** 4 MiB on disk, 16 MiB of declared uncompressed data, 256 ZIP entries, and 10,000 rows by 64 columns on the first worksheet. These are input limits, not a process memory guarantee. Import only trusted reports.
- **The Yape report format is unofficial:** Yape publishes no specification. `import-yape-report`
  follows the columns seen in public copies from 2024 and 2025, assumes Peruvian time, and rejects any
  other layout. The report has no operation number. A repeated amount in the same second blocks a different report,
  even if both payments were legitimate. Changed times or amounts can evade this check. Identical
  rows within one file remain distinct. CSV imports do not participate, so do not mix sources for
  the same payments. Legacy Yape CSVs named `yape-report.xlsx` cannot be distinguished from old
  reports and can block new reports. Back up the database before upgrading.
- **PEN only at domain boundary:** `Money` enforces `PEN` (integer minor units, strictly positive,
  no rounding) in v0.1. There is no currency conversion.

## Matching and reconciliation boundaries

- `review-candidates` uses a fixed 15-minute window even if reconciliation used a different one.
  It reads existing ambiguous groups across the database. Reconcile again to include new groups.
  Missing evidence can make a wrong candidate look unique. Verify the payment independently.
  Simulator precision counts suggested pairs, not payments recovered or decisions made by people.
  With no suggestions the simulator reports `n/a`.

- **No LLM, no fuzzy matching, no scoring tiebreaks:** Determinism is not certainty. When
  evidence is insufficient (e.g., two identical `S/ 10.00` payments on the same day without
  distinguishing references), the engine refuses to pair them (`AGGREGATE_AMBIGUOUS`) rather than
  guessing.
- **A reused reference can still mislead:** Uniqueness is judged on the evidence that arrived. If two
  payments of the same amount share a reference, one notification and the other payment's statement
  row can survive alone, or lose the reference that would reveal the repeat. Nothing visible
  separates that from one honest payment, and the engine confirms it.
  `tests/test_evidence_simulator.py` keeps this case explicit.
- **Simulated fault rates are assumptions:** `benchmarks/evidence_simulator.py` compares methods under
  chosen fault rates. It does not measure or predict the behaviour of any wallet, bank, or shop.
- **Late captures are not matched:** A notification captured more than 15 minutes away from a
  statement row that has a time is not confirmed, even when both carry the same reference.
- **Bearer auth is not financial proof:** Webhook authentication proves only that an authorized
  collector sent the HTTP request; it never proves that funds settled.
- **No invoice, sale, or order linking:** v0.1 does not link payments to invoices, sales, or
  orders; it does not ship ERP/SUNAT invoicing or automated sales matching.
- **Ordered date filters and homogeneous statement scope:** `reconcile` rejects `--date-from`
  later than `--date-to` before opening SQLite (equal dates remain valid), and a CSV statement
  must use one provider scope across all rows: either all blank/unknown or the same named
  provider. Mixing blank and named provider cells rejects the whole file.
- **Scoped runs keep boundary-crossing outcomes intact:** A `reconcile` filtered by provider or
  date range preserves any existing outcome that has both in-scope and out-of-scope members (for
  example a cross-midnight match). Its in-scope members are not recomputed; unrelated in-scope
  members are still recomputed. A kept match can therefore be out of date when new evidence
  contradicts it: the command reports how many results it did not re-check, and a run without
  filters re-checks all of them. The dashboard and the export do not repeat that notice.
- **Totals are partial by design:** The dashboard and export totals cover corroborated,
  uncorroborated, and ambiguous amounts. Contradictory and unresolved (`SUBSET_EXHAUSTED`) results
  are listed one by one with the observation-side amount, and are not added to any total.

## Stored data and authentication boundaries

- **Hashed references and stored metadata:** Payment references are stored as unsalted SHA-256
  after normalization and can be enumerated when references are short. `source_event_id`, CSV
  filenames, `transport_scope` (device digest prefix), amounts, currencies, timestamps, provider/
  parser versions, row counts, outcome records/explanations, and webhook counters are stored too.
- **Dashboard bearer auth:** Off loopback, `/`, `/api/summary`, and `/api/outcomes` require the
  shared webhook bearer token; loopback stays anonymous and `/health` is public. Access is decided
  once at startup from the bind host, never from `Host`, `X-Forwarded-*`, or peer address. Bearer
  over plain HTTP is not encrypted and a browser cannot send the header by itself, so loopback or
  a tunnel is the way to view the page. v0.1 has no user accounts, multi-user RBAC, or automated
  data purging.

## Operational scope

- **No demo overwrite:** `demo --db` creates a new SQLite file and refuses an existing path with
  exit code `2`; omit `--db` for an ephemeral database. Off loopback, `demo` also exits `2`
  without creating a database unless `PAYRECON_WEBHOOK_TOKEN` is set; `demo --no-serve` needs no
  token, and loopback `demo` generates an unprinted per-run token when that variable is unset.
- **Single local SQLite file:** Designed for single-node local or small-business operation in WAL
  mode, not multi-tenant SaaS or distributed horizontal scaling.
