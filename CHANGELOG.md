# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [0.1.0] - Unreleased

First public release; not published yet.

### Added

- Deterministic payment reconciliation CLI (`payment-reconciliation`) with `demo`, `serve`, `import-csv`, `reconcile`, and `export` commands; `export` writes JSON or CSV to stdout or a file.
- Authenticated webhook `POST /webhooks/android-message487` for the AndroidMessage487 v1 text-notification contract: bearer token from `PAYRECON_WEBHOOK_TOKEN`, 64 KiB body limit, strict two-tier validation, and canonical-payload-hash idempotency (`202` accepted, `200` replay, `409` conflict, `400`/`401`/`413`/`422` rejections that write nothing).
- Synthetic `yape/v1` parser under an allowlisted emitter, display-hint, and grammar registry. Unregistered formats and Plin notifications are recorded as `UNKNOWN_PROVIDER_FORMAT` ingestion exceptions, never as money.
- Independent CSV statement import (`import-csv`) with UTF-8 input, strict row validation, homogeneous provider scope per file, file-bytes idempotency, and all-or-nothing atomic writes.
- Six-phase deterministic reconciliation over SQLite evidence with four outcome classes (`UNAMBIGUOUS_MATCH`, `AGGREGATE_AMBIGUOUS`, `UNMATCHED`, `CONTRADICTORY`) and the locked reason-code vocabulary. Currencies never mix, shared-reference conflicts are explicit, and ambiguous groups are never paired.
- Scoped reconciliation with `--provider`, `--date-from`, and `--date-to`; invalid date ranges exit with code `2` before opening SQLite, and outcomes crossing the scope boundary stay intact.
- Single local SQLite WAL database with `BEGIN IMMEDIATE` writes, counters in the same transaction as evidence, one deferred read snapshot for dashboard/API/export reads, and schema parity between `storage/schema.py` and `docs/SPEC.md` §7.
- Server-rendered HTML dashboard with project-owned CSS/JS and no Node build, plus JSON endpoints `/api/summary`, `/api/outcomes`, and `/health`. Dashboard access follows the bind host: loopback stays anonymous, other hosts require the bearer token on `/`, `/api/summary`, and `/api/outcomes`.
- `demo` runs five synthetic adversarial scenarios directly against the ingestion, storage, and reconciliation code with a real SQLite database, then serves the dashboard. On loopback it generates an unprinted per-run token when `PAYRECON_WEBHOOK_TOKEN` is unset; off loopback it requires the environment token; `demo --db` refuses an existing database without modifying it.
- Packaging: console script entry point, Apache-2.0 project license, vendored tieout 0.1.0 (Apache-2.0) with `THIRD_PARTY_NOTICES.md`, and built wheel/sdist containing the license and notice files.
- Public documentation: `README.md`, `README.es.md`, `docs/SPEC.md`, `docs/ARCHITECTURE.md`, `docs/LIMITATIONS.md`, `SECURITY.md`, and `AGENTS.md`; `CHANGELOG.md` is included in the source distribution.

### Known limitations

- Only the synthetic `yape/v1` grammar is registered. Real-device validation with AndroidMessage487 and live Yape notifications, and a verified Plin format, are pending.
- `PEN` is the only supported currency; there is no currency conversion, fuzzy matching, LLM use, or invoice/order linking.
- Designed for one local SQLite file and a single node, not multi-tenant or distributed operation.
- Security limits are documented in [`SECURITY.md`](SECURITY.md): the loopback dashboard is anonymous and lacks `Host` validation (DNS rebinding is possible), `/docs`, `/redoc`, and `/openapi.json` are public, plain HTTP does not encrypt the bearer token, `create_app` defaults to an anonymous dashboard, and v0.1 has no rate limiting, encryption at rest, or retention/delete tool. Unsalted SHA-256 of references is enumerable when references are short; `event_id` (`source_event_id`) and CSV filenames are stored verbatim.
