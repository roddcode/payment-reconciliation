# Security

This document states what this project protects, which controls exist in code, and the
limits a deployment must account for. For setup and design see [`README.md`](README.md)
and [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md); the normative contract is
[`docs/SPEC.md`](docs/SPEC.md).

## Threat model

Protected assets:

- The integrity of delivered evidence and reconciliation outcomes in the local SQLite database.
- The webhook endpoint `POST /webhooks/android-message487`, which accepts authenticated payloads.
- The dashboard HTML and JSON endpoints, which expose stored outcomes, reasons, counts, and totals but not notification text, sender names, device codes, clear-text references, or bearer tokens.
- The shared bearer token in `PAYRECON_WEBHOOK_TOKEN`.

Actors considered:

- Unauthenticated HTTP clients that probe the webhook, dashboard, JSON API, or FastAPI documentation routes.
- An authenticated sender that sends conflicting, malformed, or oversized requests.
- Any local process or local browser page that can reach a loopback-bound dashboard.
- Anyone who can read the SQLite file or host memory. This version has no encryption at rest; host and file access controls are outside the application.

Bearer authentication proves an authorized sender, never that funds settled or that money exists.

## Controls in code

- **Constant-time bearer check** (`src/payment_reconciliation/api/app.py::_authorized`): requires `Authorization: Bearer <token>`, compares with `hmac.compare_digest`, and returns `401` with an empty body and no `WWW-Authenticate` header on a missing or mismatched token. The webhook checks this before reading the request body.
- **Fail closed without a token** (`api/app.py::create_app`): if `PAYRECON_WEBHOOK_TOKEN` is unset or empty, the app refuses to start with `RuntimeError`. The `serve` command exits `2` before opening the database when the variable is missing (`cli.py::serve`).
- **Body limit and strict webhook validation** (`ingestion/webhook.py`, `api/app.py::_read_body`): bodies over 65,536 bytes are rejected with `413`, checked from `Content-Length` when parseable and on streamed bytes. The payload allows only the 12 documented keys, enforces strict types and bounds, rejects NaN/Infinity, and requires a UTC `occurred_at`. Invalid JSON or non-object bodies return `400`; envelope errors return `422` with fixed identifiers only, never submitted keys, values, or notification text.
- **Delivery idempotency** (`storage/database.py::record_delivery`): each admitted delivery runs in one `BEGIN IMMEDIATE` transaction. A new identity is `202`; the same identity with the same canonical payload hash is `200` and moves only `replay_count`; the same identity with a different hash is `409` and records one exception without changing the existing row. Rejected requests write nothing and move no counters.
- **Bind-host dashboard rule** (`api/app.py::is_loopback_host`, `create_app`; `cli.py::serve`, `demo`): access is derived from the configured bind host. With the CLI, literal loopback IPs (`ipaddress.ip_address(host).is_loopback`) and exact `localhost` keep `/`, `/api/summary`, and `/api/outcomes` anonymous. Every other host requires the same bearer token on those routes; `/health` stays public. `Host`, `X-Forwarded-*`, and peer address are never consulted. Other spellings such as `LOCALHOST` are not treated as loopback and fail closed.
- **Per-run demo token** (`cli.py::demo`): on loopback, when `PAYRECON_WEBHOOK_TOKEN` is unset, `demo` generates a fresh `secrets.token_urlsafe(32)` token per run, never prints or logs it, and restores the environment afterwards. When the variable is set, that token is used. Off loopback, `demo` without `--no-serve` exits `2` before creating a database unless the variable is set.
- **Content minimization**: notification text, title, sender, channel ID, device code, security code, raw device ID, request bodies, and bearer tokens are not stored or logged. Responses and logs use fixed reason codes and bounded identifiers.
- **Packaging**: the wheel and sdist ship the project `LICENSE`, the vendored `_tieout/LICENSE`, and `THIRD_PARTY_NOTICES.md` (`pyproject.toml`, `tests/test_packaging.py`).

## Reference hashing is not anonymisation

References from notifications and CSV rows are normalized (trim, collapse whitespace,
uppercase) and stored as unsalted SHA-256 in `observations.reference_sha256` and
`transactions.reference_sha256` (`domain/references.py::hash_reference`, `storage/schema.py`).
An unsalted hash of a short or predictable reference is not anonymisation: anyone with the
database can hash candidate values or run an offline enumeration and compare them.

Plain example: if operation numbers follow a short format such as `OP-0001` through
`OP-9999`, someone holding the database can hash each candidate and match the stored digest.
The same unsalted digest also reveals when two rows or two databases share the same reference.
Do not treat these digests as anonymous or secret.

## Data stored verbatim

Two fields are stored exactly as received:

- `deliveries.source_event_id` stores the wire `event_id` unchanged (1..128 characters of `[A-Za-z0-9_.:-]`; `domain/ids.py`, `storage/database.py`).
- `statements.filename` stores the CSV filename supplied to `import-csv` unchanged (up to 255 characters; `ingestion/csv_statement.py`, `storage/database.py`). `import-yape-report` stores a fixed name instead, because Yape puts the owner's phone number in the file name.

A sender must keep personal data out of `event_id` and CSV filenames. Other stored fields
are listed in `docs/SPEC.md` §11; they include amounts, dates,
provider/parser versions, digests, identifiers, and outcome explanations.

## Known limits

- The loopback dashboard is anonymous to any local process on the machine and has no `Host` header validation, so DNS rebinding is possible: a browser page can be pointed at the loopback listener. Stop the server when you are not using it, and do not run it on a machine shared with people you do not trust.
- `create_app` requires the token on the dashboard by default. Code that serves the ASGI app directly and passes `require_dashboard_auth=False` publishes the dashboard to anyone who can reach it.
- `/docs`, `/redoc`, and `/openapi.json` are public FastAPI routes and expose route metadata. They are not protected by the dashboard token.
- Plain HTTP does not encrypt the bearer token or dashboard data in transit. Terminate TLS or use a local tunnel when crossing an untrusted network.
- There is no rate limiting, no encryption at rest, and no retention or delete tool in v0.1. The SQLite file is plaintext; deletion and retention are manual host operations.
- Dashboard auth and webhook auth share one static bearer token; there are no user accounts, roles, or per-client tokens.
- A valid bearer token proves an authorized sender, never settled funds. Corroboration requires an independently imported statement row.

## Reporting

Report vulnerabilities privately through GitHub Security Advisories for
`roddcode/payment-reconciliation`:
[GitHub Security Advisories](https://github.com/roddcode/payment-reconciliation/security/advisories/new).
Do not include secrets, real payment data, or personal data in a report.

## Supported versions

| Version | Supported |
| --- | --- |
| 0.1.x | yes |
| other versions | no |
