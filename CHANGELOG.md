# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [0.1.0] - Unreleased

Release candidate checklist: [physical Android and statement validation](docs/SPEC.md#next-step)
is pending. The emulator exercises synthetic notifications, not a live Yape payment.

### Before upgrading

Stop writers and make a consistent SQLite backup before opening an older database. Initialization
adds a nullable origin column. Historical rows keep their original values. A legacy Yape CSV named
`yape-report.xlsx` can block a report. If you need to roll back, keep the upgraded database separate
and restore the backup with the previous build. Reconcile any activity since the backup first.

### Added

- Deterministic payment reconciliation CLI (`payment-reconciliation`) with `demo`, `serve`, `import-csv`, `import-yape-report`, `reconcile`, `review-candidates`, and `export` commands; `export` writes JSON or CSV to stdout or a file.
- Authenticated webhook `POST /webhooks/android-message487` for the AndroidMessage487 v1 text-notification contract: bearer token from `PAYRECON_WEBHOOK_TOKEN`, 64 KiB body limit, strict two-tier validation, and canonical-payload-hash idempotency (`202` accepted, `200` replay, `409` conflict, `400`/`401`/`413`/`422` rejections that write nothing). Accepts collector v1.2.1 and v1.3.0, whose `notification_key` is never treated as a payment identity.
- Versioned parsers under an allowlisted emitter, display-hint, and grammar registry: the synthetic `yape/v1`, and the `yape/v2` and `plin/bbva/v1` messages reported by other public projects, which carry no reference. Unregistered formats and Plin from other banks are recorded as `UNKNOWN_PROVIDER_FORMAT` ingestion exceptions, never as money.
- Independent CSV statement import (`import-csv`) with UTF-8 input, strict row validation, homogeneous provider scope per file, file-bytes idempotency, and all-or-nothing atomic writes.
- `review-candidates` lists ambiguous pairs for human review without changing confirmed totals.
- Distinct Yape reports with a shared amount and UTC second are rejected whole. Back up older databases before initialization adds `statements.source_kind`.
- Oversized Yape workbooks fail with `yape_report_limit` before storage.
- `import-yape-report`: imports the payments received in the spreadsheet Yape emails, without storing names, messages, or the phone number.
- Six-phase deterministic reconciliation over SQLite evidence with four outcome classes (`UNAMBIGUOUS_MATCH`, `AGGREGATE_AMBIGUOUS`, `UNMATCHED`, `CONTRADICTORY`) and the locked reason-code vocabulary. Currencies never mix, shared-reference conflicts are explicit, and ambiguous groups are never paired.
- Scoped reconciliation with `--provider`, `--date-from`, and `--date-to`; invalid date ranges exit with code `2` before opening SQLite, and outcomes crossing the scope boundary stay intact and are reported as not re-checked. `reconcile` and `export` reject a missing database with exit code `2`.
- Single local SQLite WAL database with `BEGIN IMMEDIATE` writes, counters in the same transaction as evidence, one deferred read snapshot for dashboard/API/export reads, and schema parity between `storage/schema.py` and `docs/SPEC.md` §7.
- Server-rendered HTML dashboard with project-owned CSS/JS and no Node build, plus JSON endpoints `/api/summary`, `/api/outcomes`, and `/health`. Dashboard access follows the bind host: loopback stays anonymous, other hosts require the bearer token on `/`, `/api/summary`, and `/api/outcomes`.
- `demo` runs five synthetic adversarial scenarios directly against the ingestion, storage, and reconciliation code with a real SQLite database, then serves the dashboard. On loopback it generates an unprinted per-run token when `PAYRECON_WEBHOOK_TOKEN` is unset; off loopback it requires the environment token; `demo --db` refuses an existing database without modifying it.
- `benchmarks/evidence_simulator.py`: a seeded simulator that knows the true payments, damages the visible evidence, and compares the engine with three baselines, and scores human-review suggestions separately.
- `examples/android-message487/emulator_lab.py`: follows synthetic notifications from an Android emulator through the real collector, webhook, database and reconciliation.
- Packaging: console script entry point, Apache-2.0 project license, vendored tieout 0.1.0 (Apache-2.0) with `THIRD_PARTY_NOTICES.md`, and built wheel/sdist containing the license and notice files.
- Public documentation: `README.md`, `README.es.md`, `docs/SPEC.md`, `docs/ARCHITECTURE.md`, `docs/LIMITATIONS.md`, `SECURITY.md`, and `AGENTS.md`; `CHANGELOG.md` is included in the source distribution.

### Known limitations

- The registered Yape and Plin (BBVA) messages follow reports from other projects. Validation with a real phone and real wallet notifications is pending.
- `PEN` is the only supported currency; there is no currency conversion, fuzzy matching, LLM use, or invoice/order linking.
- Designed for one local SQLite file and a single node, not multi-tenant or distributed operation.
- Security limits, including the anonymous loopback dashboard, are listed in [`SECURITY.md`](SECURITY.md).
