# payment-reconciliation

**A payment notification is not a payment.**

`payment-reconciliation` is a deterministic, evidence-first Python engine for ingesting wallet
payment notifications, corroborating them against independent financial CSV statements, and
reporting explicit reconciliation outcomes with **SQLite WAL**, **zero LLMs in runtime (`$0.00`
inference cost)**, and **zero guessing under ambiguity**.

> [Leer en Español (README.es.md)](README.es.md) · [Public Specification](docs/SPEC.md) ·
> [Architecture](docs/ARCHITECTURE.md) · [Limitations](docs/LIMITATIONS.md)

## Why this exists

Most wallet-notification readers treat an Android notification as a confirmed sale. In real
operations, notifications are retried, duplicated, delayed, spoofed, mutated, or arrive with
identical amounts (`S/ 10.00` + `S/ 10.00`) and no distinguishing reference.

This project enforces four strict guarantees:

1. **Independent evidence layers:** A notification observation never confirms funds on its own;
   corroboration requires an independently imported statement CSV.
2. **Transactional idempotency on both channels:** Retried webhook deliveries serialize under
   SQLite `BEGIN IMMEDIATE` (100 concurrent identical deliveries → 1 observation + 99 no-op
   replays; mutated payload on same `event_id` → `409 Conflict`). Re-importing exact CSV bytes is
   a no-op.
3. **Four explicit outcomes (*determinism ≠ certainty*):**
   - `UNAMBIGUOUS_MATCH`: 1:1 exact match backed by a unique mutual shared reference.
   - `AGGREGATE_AMBIGUOUS`: totals balance as one member set (e.g. two `S/ 10.00` observations vs.
     two `S/ 10.00` CSV rows without references), never arbitrarily paired.
   - `UNMATCHED` (`UNCORROBORATED` / `UNMATCHED`): missing financial backing, missing notification,
     out-of-window, unknown provider scope, or competing subsets (`SUBSET_EXHAUSTED`).
   - `CONTRADICTORY` (`REJECTED` / `409 Conflict`): conflicting amount/currency on a shared
     reference, unknown provider format, malformed payload, or event-ID payload conflict.
4. **Minimized storage & strict money policy:** Exact integer minor units (`Decimal` at boundaries,
   never `float`), `0` LLM calls, and no notification text/sender/device code/security code/bearer
   token stored or logged. SQLite stores `source_event_id`, CSV filenames, `transport_scope` (device
   digest prefix), delivery/observation/transaction/statement IDs, canonical/content SHA-256 digests,
   unsalted SHA-256 of normalized references (enumerable when short), amounts, currencies,
   provider/parser versions, timestamps, row counts, outcome records/explanations, and webhook counters.

## Quick start (1-command demo)

Requires Python 3.12+ and [`uv`](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/roddcode/payment-reconciliation.git
cd payment-reconciliation
uv sync --locked --python 3.12
uv run payment-reconciliation demo
```

This runs all **5 flagship synthetic adversarial scenarios** against a real SQLite WAL database
and opens the live HTML dashboard at `http://127.0.0.1:8000/`.

The demo binds to loopback (`127.0.0.1`) by default and the dashboard stays anonymous there. Off
loopback, `demo` refuses to start with exit code `2` before creating a database unless
`PAYRECON_WEBHOOK_TOKEN` is set; when set, `/`, `/api/summary`, and `/api/outcomes` require
`Authorization: Bearer <token>` while `/health` stays public. On loopback, `demo` generates a fresh
random webhook token per run and never prints or logs it.

| Scenario | Input | Guaranteed outcome |
| --- | --- | --- |
| 1. Massive concurrent replay | 100 concurrent deliveries of Pago A (`S/ 25.00`, `OP-DEMO-0001`) | 1 accepted, 99 no-op replays → `UNAMBIGUOUS_MATCH` |
| 2. Legitimate collision | Distinct Pago B (`S/ 25.00`, `OP-DEMO-0002`) | Preserved as 2nd `UNAMBIGUOUS_MATCH` (`S/ 50.00` corroborated) |
| 3. Uncorroborated observation | Evento C (`S/ 40.00`, absent from CSV) | `UNCORROBORATED` (`NO_FINANCIAL_BACKING`) |
| 4. Ambiguous 2×2 cohort | Two `S/ 10.00` obs vs. two `S/ 10.00` CSV rows (no ref) | `AGGREGATE_AMBIGUOUS` (`S/ 20.00`, never individually paired) |
| 5. Unknown format & conflict | Unknown wallet emitter + mutated retry on Pago A (`409`) | Persisted as `origin='ingestion'` exceptions, never counted as money |

To run the demo without starting the HTTP server (no token needed):

```bash
uv run payment-reconciliation demo --no-serve
```

`demo --db <path>` creates a new database and refuses an existing path with exit code `2`;
omit `--db` to use a fresh temporary database.

## CLI commands

```bash
# 1. Start authenticated webhook + live dashboard (fails closed if token is unset)
export PAYRECON_WEBHOOK_TOKEN="replace-with-a-strong-secret"
uv run payment-reconciliation serve --db payments.sqlite3 --host 127.0.0.1 --port 8000

# 2. Import an independent financial CSV statement (atomic & idempotent)
uv run payment-reconciliation import-csv fixtures/statements/v1/may-2026.csv --db payments.sqlite3

# 3. Run deterministic reconciliation (optionally scoped by provider or date range)
uv run payment-reconciliation reconcile --db payments.sqlite3 --provider yape --date-from 2026-05-01 --date-to 2026-05-31

# 4. Export outcomes & counters as JSON or CSV
uv run payment-reconciliation export --db payments.sqlite3 --format json --output outcomes.json
```

> **Scoped reconciliation:** `reconcile --provider` or `--date-from`/`--date-to` replaces only
> outcomes whose members fall inside the filter. If an existing outcome has members both inside
> and outside the filter (for example a cross-midnight match), the whole outcome is kept intact
> and its in-scope members are not recomputed; unrelated in-scope members are still recomputed.

> **Input validation:** `reconcile` rejects `--date-from` later than `--date-to` with exit code
> `2` before opening SQLite; equal dates are valid. `import-csv` requires one provider scope per
> statement: either every row is blank (unknown scope) or every row names the same provider.
> Mixing blank and named provider cells rejects the whole file.

> **Security reminder:** `PAYRECON_WEBHOOK_TOKEN` (`Authorization: Bearer <token>`) proves an
> **authorized sender**, never settled funds. See
> [`examples/android-message487/README.md`](examples/android-message487/README.md) for the
> collector integration guide.
>
> **Dashboard access:** Access is decided once at startup from the bind host. Loopback literals
> (`ipaddress.is_loopback`) and `localhost` leave the dashboard anonymous; any other host requires
> the same bearer token on `/`, `/api/summary`, and `/api/outcomes` (`/health` stays public).
> `Host`, `X-Forwarded-*`, and the peer address are never consulted. Bearer over plain HTTP is not
> encrypted and a browser cannot send the header by itself, so loopback or a tunnel is the way to
> view the page.

## Verification & reproducible benchmark

```bash
uv run ruff check .
uv run mypy src tests
uv run pytest
uv run python benchmarks/bench_reconciliation.py
```

### Benchmark methodology & environment

[`benchmarks/bench_reconciliation.py`](benchmarks/bench_reconciliation.py) generates a fixed
synthetic workload of **1,250 records** (**650 observations** + **600 statement transactions**:
500 reference-backed 1:1 pairs across 30 days, 50 reference-free 2×2 ambiguous cohorts, and 50
uncorroborated observations) and times `reconcile_evidence(...)` in-process with `time.perf_counter()`.

Observed local run (Windows 11, Python 3.12.13, `uv` locked environment):

- **Total records:** 1,250 (650 observations, 600 transactions)
- **Outcomes:** 600 (`500 UNAMBIGUOUS_MATCH`, `50 AGGREGATE_AMBIGUOUS`, `50 UNMATCHED`, `0 CONTRADICTORY`)
- **Elapsed time:** `98.91 ms`
- **LLM inferences:** `0` (`$0.00`)

## Status & attribution

- **v0.1 scope:** Synthetic `yape/v1` grammar only; no Plin format registered; **physical Android
  device validation with live Yape notifications is pending** (see
  [`docs/LIMITATIONS.md`](docs/LIMITATIONS.md)).
- **License:** Apache-2.0 ([`LICENSE`](LICENSE)).
- **Third-party provenance:** Exact versions, licenses, and local deltas of reused open-source
  components (including vendored `tieout 0.1.0`, Apache-2.0, at
  `src/payment_reconciliation/_tieout/`) are documented in
  [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).
