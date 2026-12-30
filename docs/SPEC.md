# Payment Reconciliation: public specification (v0.1)

A payment notification is not a payment. This project ingests wallet payment
notifications, corroborates them against an independent financial statement, and
reports one of four explicit reconciliation outcomes, deterministically and
without any LLM in the runtime. `docs/SPEC.md` is the public contract: it locks
the identifiers, the SQLite schema, the ingestion and idempotency semantics, the
webhook transport, and the reconciliation boundary, so the software can be
understood, run, verified, and maintained without any other document.

This document is normative for v0.1. The repository currently contains the
scaffold listed in [§12](#12-delivery-plan), the in-package Tieout matching
core at `src/payment_reconciliation/_tieout/` (tieout 0.1.0 source, Apache-2.0,
with no external dependency), the domain layer at
`src/payment_reconciliation/domain/`, the versioned parsers at
`src/payment_reconciliation/parsers/`, the SQLite storage layer at
`src/payment_reconciliation/storage/`, the ingestion pipeline at
`src/payment_reconciliation/ingestion/`, the authenticated webhook and live
dashboard app at `src/payment_reconciliation/api/`, the reconciliation adapter
and six-phase classifier at `src/payment_reconciliation/reconciliation/`, and
the Typer CLI at `src/payment_reconciliation/cli.py`. This document makes no
claim about live physical Android device compatibility, which remains pending.

Three notification grammars are implemented, all documented in
[§5.6](#56-versioned-parser-rules-v1): the synthetic `yape/v1` shape, and the
`yape/v2` and `plin/bbva/v1` messages that other public projects report. None has
been verified on a device by this project. Unsupported emitters are rejected
explicitly instead of being guessed from a display label or an amount.

## Quick path

```bash
uv sync --locked --python 3.12
uv run python -c "from importlib.util import find_spec; from payment_reconciliation._tieout import reconcile; assert callable(reconcile); assert find_spec('tieout') is None"
uv run ruff check .
uv run mypy src tests
uv run pytest
```

The matching engine is vendored source at
`src/payment_reconciliation/_tieout/` (tieout 0.1.0, Apache-2.0), so no external
`tieout` distribution is installed or importable; those five commands are also
the CI gates (`.github/workflows/ci.yml`). Part of this document is executable:
the wire example is parsed as JSON, the normative cohorts are parsed from their
table, and the schema block is applied to a throwaway SQLite database (see
[§13](#13-verification-and-attribution)).

## 1. Scope

| Area | v0.1 decision |
| --- | --- |
| Language | Python 3.12+, `uv` with a committed `uv.lock` |
| Runtime | `sqlite3` with direct SQL (no ORM), FastAPI, Pydantic v2, Typer + Rich |
| Dashboard | Server-rendered HTML/CSS/JS served by FastAPI (no Node/React build) |
| Matching | vendored tieout 0.1.0 source (Apache-2.0) at `payment_reconciliation._tieout`, behind an internal adapter |
| LLMs in runtime | none; inference count is reported as `0` and inference cost as `$0.00` |
| Storage | one local SQLite database, WAL mode |
| Identity | four distinct identifiers (see [§2](#2-identities)) |

Not in scope: custom Android/iOS apps, LLM or fuzzy-matching calls, ORMs,
multi-tenant SaaS, user accounts/RBAC, ERP/SUNAT invoicing, MCP, multi-agent
orchestration, a delete/retention feature, and a mandatory Docker Compose stack
(a single optional `Dockerfile` is allowed).

## 2. Identities

Four identifiers never collapse into one another. `delivery_id`,
`source_event_id`, `observation_id` and `transaction_id` are separate values,
and no channel derives one from another at read time.

| Identifier | Scope | Derivation | Uniqueness |
| --- | --- | --- | --- |
| `delivery_id` | one logical delivery of one source event, stable across retries | `"dlv_" + sha256(delivery_preimage)[:32]` (formula below) | primary key of `deliveries`; `UNIQUE (transport_scope, source_event_id)` |
| `source_event_id` | the event as observed on the device | the collector's original opaque `event_id`, `1..128` chars of `[A-Za-z0-9_.:-]`, stored unchanged | `UNIQUE (transport_scope, source_event_id)` |
| `observation_id` | one persisted parsed observation | `"obs_" + sha256(utf8(delivery_id))[:32]` | primary key of `observations`; `observations.delivery_id` is `UNIQUE` |
| `transaction_id` | one financial movement from one statement row | `"txn_" + sha256("<statement_id>:<row_number>")[:32]` | primary key of `transactions`; `UNIQUE (statement_id, row_number)` |

The delivery identity is derived **exactly once**, by this one formula, so the
wire contract, the adapter, and the database can never disagree:

```text
device_digest     = sha256(utf8(device_id)).hexdigest()                # 64 lowercase hex
transport_scope   = "android-message487/" + device_digest[:16]
delivery_preimage = utf8("v1" + 0x1F + device_digest + 0x1F + source_event_id)
delivery_id       = "dlv_" + sha256(delivery_preimage).hexdigest()[:32]
```

The tuple encoding is canonical and unambiguous: the separator `0x1F` cannot
occur inside a lowercase hex digest or inside the `source_event_id` charset, and
each field is either fixed-length or character-restricted. The `v1` tag prevents
a collision with any future scheme. The raw `device_id` never enters a stored
value.

Three notions stay distinct:

| Notion | Origin | Persisted |
| --- | --- | --- |
| transport scope | derived from us: collector namespace plus device digest prefix | yes, `deliveries.transport_scope` |
| provider namespace | wire `source` (an emitter application package) and `source_name` (an untrusted display hint), resolved by an explicitly allowlisted parser version | only the parser-derived `provider` value and `parser_version` |
| source event identity | wire `event_id`, opaque and device-scoped | yes, `deliveries.source_event_id`, unchanged |

`observations` stores no copy of the scope or the event identity:
`observations.delivery_id` is the single link and it is `UNIQUE`, so an
observation whose identity disagreed with its delivery is unrepresentable rather
than merely discouraged.

Two different devices may legitimately reuse the same `source_event_id`; the
pair `(transport_scope, source_event_id)` is what must be unique. Events with
different `source_event_id` values are always separate deliveries, even when
their text, amount, device and timestamp are identical.

`observation_id` is derived rather than random so that a retried delivery, a
replay, and a concurrent duplicate all resolve to the same row.

## 3. Evidence model

Two concerns are kept apart, and the pipeline is never linear
"notification → confirmed payment":

| Layer | Question it answers | Required in v0.1 |
| --- | --- | --- |
| Notification observation | What did a wallet report on a device? | yes |
| Financial corroboration | Does an independent statement/CSV show the money? | yes |

A parsed notification never becomes a confirmed financial transaction on its
own. Corroboration requires an independently imported statement row.

## 4. Money and time

| Rule | Decision |
| --- | --- |
| Parsing | `Decimal` at every parser/API boundary; `float` never touches money |
| Core representation | `amount_minor: int` together with `currency: str` (ISO 4217, uppercase) |
| Amount storage | the database stores a real integer: SQLite `typeof(amount_minor) = 'integer'` and `amount_minor > 0` are both enforced |
| Amount range | strictly positive; zero, negative, fractional, and more than two decimal places are rejected |
| Matching key | amounts and currencies compare exactly; a different currency is never a candidate, and currency difference alone is never a contradiction (only a shared reference carrying an incompatible amount or currency is) |
| References | a reference is hashed only after normalization; missing, empty, and whitespace-only references from **both** channels are stored as `NULL`, never as the hash of an empty string |
| Timestamps stored | `source_timestamp`, `observed_at`, `received_at`, all UTC ISO-8601 (`YYYY-MM-DDTHH:MM:SS[.ffffff]Z`) |
| Calendar dates stored | `booked_on` (statement row) and `observed_on` (observation), both `YYYY-MM-DD`, never derived from a converted instant |
| Missing timestamps | stored as `NULL`; never fabricated, inferred, or back-filled |
| Time's role in matching | narrows candidate cohorts only; never resolves ambiguity and never creates a contradiction |

Definitions:

- `source_timestamp`: the time the provider declares for the payment. Absent on
  transports that only report a device/collector clock.
- `observed_at`: the instant we store for an observation, taken from the
  collector's clock. For the Android transport this is the collector's
  `occurred_at`, which is a collector wall clock, **not** a provider timestamp.
- `observed_on`: the observation's **local calendar date**: the date component
  of the collector's wall-clock value exactly as reported, captured at ingestion
  before any UTC normalization. Late-evening local payments therefore keep their
  local date.
- `received_at`: the time our server accepted the delivery, from our own clock.

Calendar dates and instants are kept apart:

- `booked_on` is the statement's own calendar date (`YYYY-MM-DD`). It is never
  re-derived by converting an instant.
- The optional statement `timestamp` column is a real instant stored as
  `transactions.source_timestamp` (UTC). It is used only when the statement
  actually provides it.

Both sides reach `payment_reconciliation._tieout.Record` as explicit real dates:
`booked_on` for a statement row and `observed_on` for an observation. A
`datetime` is rejected before the engine call; instants stay app-owned and are
used only for narrowing.

Candidate narrowing therefore has two modes, and both only narrow:

| Mode | Condition | Effect |
| --- | --- | --- |
| Intraday | both `observed_at` and the statement row's `source_timestamp` exist | keep candidates whose instants are within the configured window (default 15 minutes) |
| Date-only fallback | the statement row has no `source_timestamp` | keep candidates whose `booked_on` equals `observed_on` |

Neither mode is evidence: a candidate that survives narrowing is still only a
candidate, and closeness in time never upgrades it (see
[§8.1](#81-locked-matching-rules)).

## 5. Webhook contract

Implemented endpoint: `POST /webhooks/android-message487`
(`payment_reconciliation.api.create_app`). This contract is locked by this
section, and the [AM487 transport
path](#10-androidmessage487-transport-path) documents the collector side.

### 5.1 Authentication and limits

| Concern | Decision |
| --- | --- |
| Auth | `Authorization: Bearer <token>`; the token comes from the `PAYRECON_WEBHOOK_TOKEN` environment variable |
| Comparison | constant-time (`hmac.compare_digest`); missing or mismatched credentials get `401` with an empty body |
| Fail closed | if `PAYRECON_WEBHOOK_TOKEN` is unset or empty, the app refuses to start instead of accepting unauthenticated writes |
| Documented meaning | bearer auth proves an **authorized sender**, never settled funds |
| Dashboard auth | decided once at startup from the configured bind host: literal loopback IPs (`ipaddress.ip_address(host).is_loopback`) and `localhost` keep `/`, `/api/summary`, `/api/outcomes` anonymous; every other host requires the same Bearer token; `/health` stays public; `Host`, `X-Forwarded-*`, and peer address are never consulted |
| Body limit | 64 KiB (65536 bytes) of request body; larger requests get `413` |
| Required keys | `schema_version`, `event_id`, `device_id`, `device_code`, `message_type`, `occurred_at`, `source`, `source_name`, `text` |
| Optional keys | `title`, `sender`, `channel_id`, `notification_key`; each may be absent or `null` |
| Unknown keys | rejected as an envelope error, reported through a fixed error identifier (never the submitted key name) |

### 5.2 Responses

| Status | When | Body | Telemetry |
| --- | --- | --- | --- |
| `202` | a new delivery identity was persisted: a parsed observation, or a recorded ingestion exception (unknown provider format / unusable content) | `{"status": "accepted", "event_id": "<source_event_id>"}` | `accepted_count` |
| `200` | replay: existing `delivery_id`, identical canonical payload hash | same accepted body as `202` | `replay_count` |
| `409` | existing `delivery_id`, different canonical payload hash | `{"status": "conflict", "delivery_id": "<delivery_id>"}` | `conflict_count` plus one recorded exception |
| `400` | body is not parseable JSON or not a JSON object | `{"status": "rejected", "reason": "invalid_json"}` | none |
| `401` | missing/invalid bearer token | empty | none |
| `413` | body exceeds the limit | empty | none |
| `422` | well-formed JSON that fails envelope validation | `{"status": "rejected", "reason": "invalid_envelope", "errors": ["<fixed identifiers>"]}` | none |

The `422` error vocabulary is closed and carries no request data:

| Identifier | Meaning |
| --- | --- |
| `missing_key` | a required key is absent |
| `unknown_key` | a key outside the documented set is present |
| `value_type` | a value has the wrong JSON type (including `schema_version` sent as a string or boolean) |
| `value_range` | a string or numeric value violates its documented bounds (including empty `text`) |
| `timestamp_format` | `occurred_at` is not a UTC ISO-8601 instant |

Field names are attacker-controlled input, so they are never echoed: the
response lists identifiers only, never a submitted key name, value, notification
text, Pydantic `input`/`ctx` structure, or FastAPI default validation payload.
`409` echoes only the bounded logical `delivery_id`.

A retried delivery is acknowledged with the *same* accepted shape, so the
collector stops retrying. `409` is terminal for the collector and is still
recorded: the same logical event identity carried different content, which is a
contradiction to surface in the CLI and dashboard, not to merge, and not to drop.
Every `400`, `401`, `413`, and `422` writes nothing: no row, no exception, and no
counter. A replay moves telemetry only. Telemetry is defined in
[§7.3](#73-webhook-bookkeeping).

### 5.3 Canonical payload hash

The idempotency key is the SHA-256 of the canonical JSON of the validated
payload: keys sorted, separators `(",", ":")`, UTF-8, no NaN/Infinity, and the
nine required keys plus `title`, `sender`, and `channel_id` present. An absent
optional key canonicalizes to `null`, so a collector that omits a nullable field
and one that sends it as `null` produce the same hash. `notification_key` joins
the canonical form only when it has a value, so a delivery stored before that key
was supported still recognizes its retries. Hash equality therefore survives
re-serialization by the client, and payload byte order is irrelevant. The raw
body is never stored.

### 5.4 Payload fields

| Field | Wire type | Presence | Handling |
| --- | --- | --- | --- |
| `schema_version` | JSON integer | required | the type is an envelope check; the value must be the integer `1`, `"1"`, `1.0`, and `true` are envelope rejections, and a different integer is a persisted semantic rejection |
| `event_id` | string, `1..128` of `[A-Za-z0-9_.:-]` | required | becomes `source_event_id`, unchanged |
| `device_id` | string, `1..128` | required | only ever stored as a digest inside the delivery identity and transport scope |
| `device_code` | string, `1..128` | required | never persisted, never logged |
| `message_type` | string, `1..32` | required | semantics tier requires the value `notification` |
| `occurred_at` | UTC ISO-8601 string | required | stored as `observed_at`, with its reported date component kept as `observed_on` |
| `source` | string, `1..128` | required | emitter application package name (not the payment channel); input to parser resolution only, never persisted |
| `source_name` | string, `1..64` | required | untrusted display hint, validated against the emitter allowlist after trim/case-fold; input to parser resolution only, never persisted |
| `text` | string, `1..2048` | required | parsed in memory, never persisted, never logged; empty text is an envelope rejection |
| `title` | string or `null` | optional | parsed in memory, never persisted, never logged |
| `sender` | string or `null` | optional | parsed in memory, never persisted, never logged |
| `channel_id` | string or `null` | optional | parsed in memory, never persisted, never logged |
| `notification_key` | string or `null` | optional | part of the canonical hash when present, never persisted, never logged; never used as an identity, because Android can reuse it |

Validation happens in two tiers, so a rejection is never ambiguous:

| Tier | Checks | Result |
| --- | --- | --- |
| Envelope (wire shape) | JSON object; no unknown keys; the nine required keys present; declared types and bounds honoured, including non-empty `text`; `occurred_at` parses as a UTC instant | `422`, nothing persisted, no counter moves |
| Semantics (content) | `schema_version` value is `1`, `message_type` is `notification`, `source`/`source_name` resolve to a known parser family, `text` matches a known parser version | authenticated delivery persisted with a `CONTRADICTORY` ingestion exception (`MALFORMED_PAYLOAD` / `UNKNOWN_PROVIDER_FORMAT`), acknowledged `202` |

Both tiers are strict: the payload model has no free-form extension point, and
an unknown provider is never coerced into a guess.

### 5.5 Privacy

| Data | Handling |
| --- | --- |
| `Authorization` header, token, `device_code` | never logged, never persisted |
| notification `text`, `title`, `sender`, `channel_id`, `notification_key` | parsed in memory, never persisted, never logged |
| `device_id` | persisted only as a digest inside the delivery identity and transport scope; never in clear text |
| wire `source`, `source_name` | not persisted; only the parser-derived `provider` and `parser_version` are stored |
| `source_event_id` | stored unchanged in `deliveries.source_event_id` |
| CSV statement filename | stored unchanged in `statements.filename` |
| payment reference / operation number | normalized (trim, collapse whitespace, uppercase) and persisted only as unsalted SHA-256 in `reference_sha256`; short references can be enumerated; never in clear text |
| request body | never persisted; only the canonical hash and field length counts are kept |
| rejected requests | nothing persisted; `422` reports fixed identifiers only |
| conflict exception | reason code, `delivery_id`, and a deterministic identifier; no payload echo, no body, no content |
| fixtures | synthetic or anonymized only |
| logs | redacted by allowlist: identifiers, status codes, counters, and reason codes only |

### 5.6 Versioned parser rules (v1)

Parser selection requires **all three**: the wire `source` package is an
explicitly allowlisted emitter application, the wire `source_name` matches that
emitter's documented display hint after trimming and case folding, and the
notification `text` matches that emitter's registered grammar version. A display
name on its own, a generic package, `title`, `sender`, `channel_id`, or the mere
presence of an amount selects nothing: `Pago recibido: S/ 25.00` is rejected as
an unknown provider format, not accepted as money.

The **payment channel** and the **emitter application** are different things.
`provider` is the payment namespace persisted with an observation (`yape` or
`plin`); the emitter is the application that produced the notification, named by
the wire package. The emitter is never the provider and is never persisted.
Plin is an interoperable payment channel embedded in several banking
applications, not one universal app with one format, so a Plin grammar is always
bank/emitter specific. Only the BBVA application is registered; ingestion records
Plin from any other bank as `UNKNOWN_PROVIDER_FORMAT`, never as money.

The grammars are this project's own, not copies of third-party parsers, and they
claim no real-device compatibility. The first one is synthetic:

| Field | Rule |
| --- | --- |
| Emitter package | `com.bcp.innovacxion.yapeapp` |
| Display hint | `Yape` (compared after trimming and case folding) |
| Provider / version | `yape` / `yape/v1` |
| Line 1 | `<masked payer> te envió un pago por S/ <amount>` |
| Masked payer | one ASCII name-like token `[A-Z][a-z]{2,15}`, one space, then a masked token `[A-Z]\*{2,6}[a-z]?` (e.g. `Cliente S***o`); never captured |
| Amount | ASCII digits, optional `.` with 1–2 decimals, one optional terminal `.`; strictly positive; `PEN` only; never rounded |
| Optional line 2 | `Nro. de operación: <reference>`; `<reference>` is 4–40 characters of `[A-Za-z0-9-]`, starting alphanumeric |
| Optional line 3 | `Código de seguridad: <4–8 ASCII digits>` |
| Line order and separators | exactly line 1, then optional line 2, then optional line 3; `\n` only |

Line 1 is fully anchored at the start of `text`. A denial sentence, extra prose
before the phrase, an amount before the phrase, or an unmasked payer is an
unknown format, never a received payment; only the documented masked payer shape
above is accepted.

A supported synthetic example, also stored under
`fixtures/notifications/yape/v1/`:

```text
Cliente S***o te envió un pago por S/ 25.00.
Nro. de operación: OP-SYNTH-0001
Código de seguridad: 424242
```

The payer text locates the fixed phrase and is never captured, stored, or
echoed. The security-code line is recognized only so it can be discarded: it is
never stored, logged, echoed, or used as a reference, so two synthetic payments
that share a security code still share no reference digest. The reference is
normalized identically on both channels: surrounding whitespace is trimmed,
internal whitespace runs collapse to one space, the result is uppercased, then
hashed; a missing, empty, or whitespace-only reference is `NULL` and is never
hashed. No other line, label, order, or amount shape is guessed at. A parser
returns a typed success or a typed rejection carrying a closed reason identifier
(`unknown_emitter`, `unknown_format`, `malformed_amount`) and no notification
content, and ingestion records such a rejection as `UNKNOWN_PROVIDER_FORMAT`.

The other two follow messages reported by unrelated public projects, listed in
[`THIRD_PARTY_NOTICES.md`](../THIRD_PARTY_NOTICES.md):

| Field | `yape/v2` | `plin/bbva/v1` |
| --- | --- | --- |
| Emitter package | `com.bcp.innovacxion.yapeapp` | `com.bbva.nxt_peru` |
| Display hint | `Yape` | `BBVA` or `BBVA Perú` (the installed label is unverified) |
| Text | `<payer> te envió un pago por S/ <amount>. El cód. de seguridad es: <3 digits>` | `<payer> te plineó S/<amount> .` |
| Payer | capitalized words with the particles `de`, `del`, `la`, `las`, `lo`, `los`, `y`, and an optional final `*`; never captured | the same |
| Amount | as in `yape/v1`; the space after `S/` is optional and a grouping comma is a malformed amount | the same |
| Reference | none in the message, always `NULL` | none in the message, always `NULL` |

The security code is required to recognize `yape/v2` and is then discarded. A
thousand possible values cannot identify a payment. Because neither message has a
reference, these observations can be ambiguous or unmatched but never
`UNAMBIGUOUS_MATCH`.

## 6. CSV statement import contract

Financial corroboration is mandatory in v0.1, so the importer is a local
operation with a deterministic result.

| Rule | Decision |
| --- | --- |
| Encoding | UTF-8, optional BOM; anything else is rejected |
| Header | required columns `date`, `amount`, `currency`; optional `provider`, `reference`, `timestamp` (case-insensitive); unknown columns are ignored |
| `date` | `YYYY-MM-DD` statement calendar date, stored as `booked_on`; never derived from an instant |
| `amount` | decimal string, `Decimal`-parsed, strictly positive with at most two decimal places, converted exactly to `amount_minor` |
| `currency` | ISO 4217 uppercase; v0.1 supports `PEN` and rejects other codes as unsupported rather than guessing |
| `provider` | optional parser namespace (`yape` / `plin`), stored on the statement; the only source of statement-side reference scope. Missing or blank means **unknown scope**. Every row must share one scope: all blank/unknown or the same named provider; mixing blank and named cells or different providers rejects the whole file as `csv_bad_provider` at the first divergent row |
| `reference` | optional opaque token; after trimming and collapsing whitespace an empty value is `NULL`, never the hash of an empty string; otherwise normalized uppercase and stored as `reference_sha256` only |
| `timestamp` | optional real statement instant, UTC ISO-8601, stored as `transactions.source_timestamp`; when present it enables intraday narrowing |
| Statement identity | `statement_id = "stmt_" + sha256(exact file bytes)[:32]`, with the full digest in `content_sha256 UNIQUE` |
| Row identity | `row_number` = 1-based data row index after the header; `transaction_id` derives from `(statement_id, row_number)` |
| Re-import of identical bytes | no-op: the existing `statement_id` is returned, zero rows are inserted, existing `transaction_id`s are unchanged |
| Identical rows inside one file | **two** transactions; row content is never deduplicated |
| Identical rows in a different file | **two** transactions under two statements; also never deduplicated |
| Any bad row | the whole file is rejected and nothing is inserted (all-or-nothing) |

Statement-side reference scope is inherited by its rows: a transaction's
reference scope is its statement's `provider`, and a statement with no
`provider` gives its rows unknown scope. Blank provider cells and named
providers are distinct scopes regardless of ordering, so mixing them is
rejected rather than widening the statement scope; a header-only file has no
rows and no provider scope. Reference equality is inadmissible in the unknown
scope case (`SCOPE_UNKNOWN` in [§8.2](#82-outcome-semantics)), so an unknown
scope can never produce a reference-based match.

Consequence to be honest about: a statement exported twice with different bytes
(different ordering, separators, or extra whitespace) imports twice. Idempotency
is per exact file plus the natural key `(statement_id, row_number)`, not per row
content, because content deduplication would silently drop legitimate identical
payments.

### 6.1 Yape report

`import-yape-report` converts the spreadsheet Yape emails into the CSV above and
imports it through the same path. The layout is unofficial, so anything else is
rejected whole.

| Rule | Decision |
| --- | --- |
| Workbook limits | 4 MiB on disk, 16 MiB of declared uncompressed data, 256 ZIP entries, and 10,000 rows by 64 columns on the first worksheet; excess returns `yape_report_limit` before storage |
| Header | one row among the first 20 with `Tipo de Transacción`, `Origen`, `Destino`, `Monto`, `Mensaje`, `Fecha de operación` |
| Movements | `TE PAGÓ` is imported; `PAGASTE` and `GIRASTE` are counted and skipped; any other value rejects the report |
| Amount | text or number, strictly positive, at most two decimals, never rounded |
| Date | `dd/mm/yyyy hh:mm:ss` text or a date cell, read as Peruvian time (UTC-5) and stored in UTC, the calendar that notifications use |
| Reference | none in the report, always `NULL` |
| Not stored | names, messages, and the original file name, which contains a phone number; the statement is recorded as `yape-report.xlsx` |
| Identity | the hash of the converted CSV; identical bytes replay before the overlap check, even across formats |
| Overlap | a different report sharing a PEN amount and UTC second with a previous report fails atomically with `yape_report_overlap row N` (first conflicting worksheet row, exit 1). Equal rows within one file remain distinct. CSV behavior is unchanged. |
| Provenance | new statements record `source_kind` (`csv` or `yape_report`). Initialization adds the nullable column to earlier databases. Only legacy Yape statements named `yape-report.xlsx` count as reports. Replays retain the original source. |
| Rejection | `yape_report_unreadable`, `yape_report_header`, `yape_report_type`, `yape_report_amount`, or `yape_report_date`, with the spreadsheet row for type, amount and date errors; no database is created |

### 6.2 Review suggestions

The simulator counts a suggestion as correct only if both members came from the same simulated
payment. Precision is correct suggestions divided by all suggestions, or `n/a` for an empty queue.
A wrong suggestion without money means the notification's payment was absent from the statement.

`review-candidates` reads stored `AGGREGATE_AMBIGUOUS` groups with reason `AGGREGATE_TOTALS_MATCH`
after reconciliation. It prints the amount, provider, UTC times and member IDs for a single notification
and a single timed row with no references, equal money, the same known provider and calendar date,
and timestamps at most 15 minutes apart. Each must have only one counterpart in that window across
current evidence. A same-day row of equal value with unknown provider or missing time in scope
prevents a suggestion. The command does not assign members or change outcomes, totals or exports.

## 7. SQLite schema

One database file. Every connection applies:

```sql
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;
PRAGMA busy_timeout = 5000;
PRAGMA synchronous = NORMAL;
```

`foreign_keys` is off by default in SQLite, so it is set on every connection,
not once. Timestamps are UTC ISO-8601 `TEXT`, calendar dates are `YYYY-MM-DD`
`TEXT`, money is an actual `INTEGER` in minor units (enforced with `typeof`, not
affinity alone), digests are 64 lowercase hex characters with no embedded NUL,
and currency is uppercase `TEXT`.

SQLite's `length()` and `GLOB` stop at the first NUL byte, so a 64-character hex
prefix followed by `char(0)` and arbitrary text would satisfy a length-and-charset
check alone. Every digest column therefore repeats
`instr(<column>, char(0)) = 0` next to its length and charset checks.

```sql
CREATE TABLE deliveries (
    delivery_id      TEXT PRIMARY KEY,
    transport_scope  TEXT NOT NULL,
    source_event_id  TEXT NOT NULL,
    payload_sha256   TEXT NOT NULL CHECK (
                         length(payload_sha256) = 64
                         AND payload_sha256 NOT GLOB '*[^0-9a-f]*'
                         AND instr(payload_sha256, char(0)) = 0),
    received_at      TEXT NOT NULL,
    UNIQUE (transport_scope, source_event_id)
);

CREATE TABLE observations (
    observation_id   TEXT PRIMARY KEY,
    delivery_id      TEXT NOT NULL UNIQUE REFERENCES deliveries (delivery_id) ON DELETE CASCADE,
    provider         TEXT NOT NULL CHECK (provider IN ('yape', 'plin')),
    parser_version   TEXT NOT NULL,
    amount_minor     INTEGER NOT NULL CHECK (
                         typeof(amount_minor) = 'integer' AND amount_minor > 0),
    currency         TEXT NOT NULL CHECK (length(currency) = 3 AND currency = upper(currency)),
    reference_sha256 TEXT CHECK (
                         reference_sha256 IS NULL OR (
                             length(reference_sha256) = 64
                             AND reference_sha256 NOT GLOB '*[^0-9a-f]*'
                             AND instr(reference_sha256, char(0)) = 0)),
    source_timestamp TEXT,
    observed_on      TEXT NOT NULL CHECK (length(observed_on) = 10),
    observed_at      TEXT NOT NULL,
    received_at      TEXT NOT NULL
);

CREATE INDEX idx_observations_cohort ON observations (observed_on, currency);

CREATE TABLE statements (
    statement_id   TEXT PRIMARY KEY,
    content_sha256 TEXT NOT NULL UNIQUE CHECK (
                       length(content_sha256) = 64
                       AND content_sha256 NOT GLOB '*[^0-9a-f]*'
                       AND instr(content_sha256, char(0)) = 0),
    filename       TEXT NOT NULL,
    provider       TEXT CHECK (provider IS NULL OR provider IN ('yape', 'plin')),
    row_count      INTEGER NOT NULL CHECK (row_count >= 0),
    imported_at    TEXT NOT NULL,
    source_kind    TEXT CHECK (source_kind IN ('csv', 'yape_report'))
);

CREATE TABLE transactions (
    transaction_id   TEXT PRIMARY KEY,
    statement_id     TEXT NOT NULL REFERENCES statements (statement_id) ON DELETE CASCADE,
    row_number       INTEGER NOT NULL CHECK (row_number >= 1),
    amount_minor     INTEGER NOT NULL CHECK (
                         typeof(amount_minor) = 'integer' AND amount_minor > 0),
    currency         TEXT NOT NULL CHECK (length(currency) = 3 AND currency = upper(currency)),
    booked_on        TEXT NOT NULL CHECK (length(booked_on) = 10),
    reference_sha256 TEXT CHECK (
                         reference_sha256 IS NULL OR (
                             length(reference_sha256) = 64
                             AND reference_sha256 NOT GLOB '*[^0-9a-f]*'
                             AND instr(reference_sha256, char(0)) = 0)),
    source_timestamp TEXT,
    UNIQUE (statement_id, row_number)
);

CREATE INDEX idx_transactions_cohort ON transactions (booked_on, currency);

CREATE TABLE outcomes (
    outcome_id    TEXT PRIMARY KEY,
    origin        TEXT NOT NULL CHECK (origin IN ('ingestion', 'reconciliation')),
    outcome_class TEXT NOT NULL CHECK (outcome_class IN (
                      'UNAMBIGUOUS_MATCH', 'AGGREGATE_AMBIGUOUS',
                      'UNMATCHED', 'CONTRADICTORY')),
    reason_code   TEXT NOT NULL,
    explanation   TEXT NOT NULL,
    delivery_id   TEXT REFERENCES deliveries (delivery_id) ON DELETE CASCADE,
    created_at    TEXT NOT NULL,
    UNIQUE (outcome_id, outcome_class),
    CHECK (
        (reason_code = 'MATCHED_REFERENCE'
            AND outcome_class = 'UNAMBIGUOUS_MATCH' AND origin = 'reconciliation')
        OR (reason_code = 'AGGREGATE_TOTALS_MATCH'
            AND outcome_class = 'AGGREGATE_AMBIGUOUS' AND origin = 'reconciliation')
        OR (reason_code IN ('NO_FINANCIAL_BACKING', 'NO_NOTIFICATION',
                            'NO_CANDIDATE_IN_WINDOW', 'SCOPE_UNKNOWN', 'SUBSET_EXHAUSTED')
            AND outcome_class = 'UNMATCHED' AND origin = 'reconciliation')
        OR (reason_code = 'CONFLICTING_REFERENCE'
            AND outcome_class = 'CONTRADICTORY' AND origin = 'reconciliation')
        OR (reason_code IN ('UNKNOWN_PROVIDER_FORMAT', 'MALFORMED_PAYLOAD', 'EVENT_ID_CONFLICT')
            AND outcome_class = 'CONTRADICTORY' AND origin = 'ingestion')
    )
);

CREATE INDEX idx_outcomes_delivery ON outcomes (delivery_id);

-- The composite foreign key plus the role check make a MATCHED member
-- impossible under any class other than UNAMBIGUOUS_MATCH, in either table.
CREATE TABLE outcome_observations (
    outcome_id     TEXT NOT NULL,
    observation_id TEXT NOT NULL REFERENCES observations (observation_id) ON DELETE CASCADE,
    outcome_class  TEXT NOT NULL,
    role           TEXT NOT NULL CHECK (role IN ('MATCHED', 'MEMBER')),
    PRIMARY KEY (outcome_id, observation_id),
    FOREIGN KEY (outcome_id, outcome_class)
        REFERENCES outcomes (outcome_id, outcome_class) ON DELETE CASCADE,
    CHECK (role <> 'MATCHED' OR outcome_class = 'UNAMBIGUOUS_MATCH')
);

CREATE TABLE outcome_transactions (
    outcome_id     TEXT NOT NULL,
    transaction_id TEXT NOT NULL REFERENCES transactions (transaction_id) ON DELETE CASCADE,
    outcome_class  TEXT NOT NULL,
    role           TEXT NOT NULL CHECK (role IN ('MATCHED', 'MEMBER')),
    PRIMARY KEY (outcome_id, transaction_id),
    FOREIGN KEY (outcome_id, outcome_class)
        REFERENCES outcomes (outcome_id, outcome_class) ON DELETE CASCADE,
    CHECK (role <> 'MATCHED' OR outcome_class = 'UNAMBIGUOUS_MATCH')
);

-- A member settles at most one outcome.
CREATE UNIQUE INDEX ux_outcome_observations_matched
    ON outcome_observations (observation_id) WHERE role = 'MATCHED';

CREATE UNIQUE INDEX ux_outcome_transactions_matched
    ON outcome_transactions (transaction_id) WHERE role = 'MATCHED';

-- UNAMBIGUOUS_MATCH is strictly one observation to one transaction, so an
-- outcome may carry at most one MATCHED member of each kind.
CREATE UNIQUE INDEX ux_outcome_single_matched_observation
    ON outcome_observations (outcome_id) WHERE role = 'MATCHED';

CREATE UNIQUE INDEX ux_outcome_single_matched_transaction
    ON outcome_transactions (outcome_id) WHERE role = 'MATCHED';

CREATE TABLE webhook_stats (
    singleton      INTEGER PRIMARY KEY CHECK (singleton = 1),
    accepted_count INTEGER NOT NULL DEFAULT 0 CHECK (accepted_count >= 0),
    replay_count   INTEGER NOT NULL DEFAULT 0 CHECK (replay_count >= 0),
    conflict_count INTEGER NOT NULL DEFAULT 0 CHECK (conflict_count >= 0)
);

INSERT INTO webhook_stats (singleton) VALUES (1);
```

An `observations` row exists only for a successfully parsed notification: its
amount, currency, and reference checks are unconditional. A notification that
authenticates but cannot be parsed produces no observation; it is recorded as an
ingestion-origin `CONTRADICTORY` outcome attached to its `delivery_id`, so it is
visible but never counts as money.

`origin` separates the two producers of an outcome, and the `outcomes` check
locks the reason-code vocabulary to its class and origin, so an arbitrary reason
code cannot be stored. `ingestion` writes only `CONTRADICTORY` exceptions and
never touches an existing delivery or observation. `reconciliation` writes the
four-way classification for the members it examined.

### 7.1 Transaction boundaries

Each write path has exactly one boundary and one retry discipline:

| Path | Boundary | Idempotency mechanism | Failure behaviour |
| --- | --- | --- | --- |
| Webhook `202` | one `BEGIN IMMEDIATE`: insert `deliveries`, then the parsed `observations` row or the ingestion exception, then `accepted_count += 1`, commit | `deliveries` primary key + `UNIQUE (transport_scope, source_event_id)` | any error rolls back evidence and counter together |
| Webhook `200` | one `BEGIN IMMEDIATE`: compare the existing `payload_sha256`, then `replay_count += 1`, commit | canonical hash equality | no observation, transaction, or delivery row is written or changed |
| Webhook `409` | one `BEGIN IMMEDIATE`: insert-or-ignore the deterministic exception outcome, then `conflict_count += 1`, commit | exception primary key derived from `(delivery_id, payload_sha256)` | the existing delivery and observation rows are never updated or deleted |
| CSV import | one `BEGIN IMMEDIATE` per file: insert `statements`, insert every `transactions` row, commit | `statement_id` primary key and `content_sha256 UNIQUE` | existing statement → no-op replay; bad row or count mismatch → rollback, nothing persisted |
| Reconciliation run | one `BEGIN IMMEDIATE` per run: delete and reinsert only `origin = 'reconciliation'` outcomes for the members it examined, plus their membership rows, commit | deterministic `outcome_id`; per-member and per-outcome `MATCHED` indexes | any error rolls the run back; a partially classified run is never visible; `origin = 'ingestion'` rows are untouched |
| Read paths (dashboard, export) | no explicit write transaction | WAL snapshot readers | readers never block writers |

`BEGIN IMMEDIATE` takes the write lock up front, so two concurrent deliveries of
the same identity serialize on the database lock instead of racing between a
read check and an insert: exactly one inserts and the other becomes a replay or
a conflict. Counters move in the same transaction as the row that justifies
them, so telemetry can never drift from evidence.

Transport-level rejections write nothing: `400` (unparseable JSON), `401` (bad
credentials), `413` (oversized body), and `422` (envelope validation failure) are
returned without rows, without ingestion exceptions, and without counter
changes. Only authenticated, envelope-valid deliveries produce rows, telemetry,
or ingestion exceptions, which keeps the database free of bodies and
unauthenticated noise.

### 7.2 Foreign keys, cascades, and replacement

The cascades describe deletion of rows, not of parents, and v0.1 ships no
delete feature; they only keep manual maintenance from leaving dangling
references.

| Cascade | True behaviour |
| --- | --- |
| `observations.delivery_id → deliveries` | deleting a delivery deletes its observation |
| `outcomes.delivery_id → deliveries` | deleting a delivery deletes the ingestion exceptions attached to it |
| `outcome_observations.(outcome_id, outcome_class) → outcomes` | composite foreign key: deleting an **outcome** deletes its membership rows, and a row whose `outcome_class` disagrees with its parent cannot exist |
| `outcome_transactions.(outcome_id, outcome_class) → outcomes` | same rule for statement members |
| `outcome_observations.observation_id → observations` | deleting an observation deletes the membership rows that point at it, and **does not** delete the parent outcome, which remains with fewer members |
| `outcome_transactions.transaction_id → transactions` | same rule for statement rows: membership disappears, the outcome row stays |
| `transactions.statement_id → statements` | deleting a statement deletes its transactions, whose membership rows then disappear by the cascade above |

A reconciliation-origin outcome left without members is replaced by the next run
that re-classifies those members; it is never re-attributed to a member that
still exists. Ingestion exceptions are not part of that replacement: the
materialized finance view a reconciliation run rebuilds is exactly the
`origin = 'reconciliation'` classification, while `origin = 'ingestion'`
exceptions (unknown provider format, unusable content, event-id conflict) stay
visible across runs until their delivery is deleted.

### 7.3 Webhook bookkeeping

One singleton row in `webhook_stats` holds the three counters. `singleton` is a
primary key constrained to `1`, so a second row cannot exist.

| Term | Definition |
| --- | --- |
| admitted attempt | a request that passed authentication, the size limit, and envelope validation; it is exactly one of accepted, replay, or conflict |
| accepted | a new delivery identity was persisted (observation or ingestion exception) → `accepted_count += 1` |
| replay | an existing delivery identity with an identical canonical hash → `replay_count += 1` |
| conflict | an existing delivery identity with a different canonical hash → `conflict_count += 1` |
| total admitted attempts | `accepted_count + replay_count + conflict_count`, derived and never stored separately |
| unique effects | `accepted_count` |
| retries | `replay_count + conflict_count`, i.e. repeats of an existing delivery identity |

| Response | Counter movement |
| --- | --- |
| `202` accepted | `accepted_count += 1` |
| `200` replay | `replay_count += 1` |
| `409` conflict | `conflict_count += 1` |
| `400`, `401`, `413`, `422` | none: malformed and unauthenticated requests are never counted |

A retry changes telemetry only: a replay writes no evidence row, and a conflict
writes at most one exception row for its distinct payload hash while leaving the
existing delivery, observation and financial rows untouched. Because the sender
is authenticated, repeated conflicting payloads are not treated as an
unauthenticated write-amplification risk in v0.1; each distinct conflicting hash
produces one idempotent exception record.

## 8. Reconciliation contract

Vendored tieout 0.1.0 source (`payment_reconciliation._tieout`, Apache-2.0)
supplies the matching math. We own everything around it.

| Layer | Owner | Rule |
| --- | --- | --- |
| Exact 1:1 and subset arithmetic over integer minor units | `payment_reconciliation._tieout` | vendored source, never re-implemented here |
| Intraday temporal correlation | this project | candidate cohort narrowing only |
| Evidence separation, idempotency, outcome classification, explanations | this project | never delegated to the engine |
| Contract types | this project | `_tieout` types never appear in domain models, API schemas, or CLI output |

The adapter (`src/payment_reconciliation/reconciliation/tieout_adapter.py`,
landing with the reconciliation slice) converts our models into
`_tieout.Record` / `_tieout.Source` / `_tieout.Rule` values, calls
`_tieout.reconcile`, and maps the result back into our outcome models. Nothing
else in the codebase imports `_tieout`.

### 8.1 Locked matching rules

Matching runs in separate phases. Amount and currency are **not** pre-filters on
the members of a group: a cohort is built first, and only then is it settled or
declared ambiguous.

| Phase | Inputs | Narrows? | Decides? |
| --- | --- | --- | --- |
| 1. Cohort | every observation and statement row joined by compatible dates (`observed_on` / `booked_on`, or the intraday window when both instants exist) inside the same transport/provider scope | yes | no |
| 2. Reference conflicts | non-empty normalized references present in a known provider scope | no | yes: a shared reference with divergent amount or currency is `CONFLICTING_REFERENCE` |
| 3. Currency partitions | the remaining cohort, split per currency | no | never across currencies |
| 4. 1:1 settlement | partitions with exactly one observation and one row, equal amounts, and a unique mutual non-empty reference | no | yes: `UNAMBIGUOUS_MATCH` |
| 5. Group arithmetic | partitions with several members on either side, using 1:1, 1:N, and N:1 sums | no | yes, at group level only: `AGGREGATE_AMBIGUOUS` or `SUBSET_EXHAUSTED` |
| 6. Unmatched | members no phase explained | no | no |

The locked rules:

1. **Narrowing only.** Transport scope and calendar dates (plus instants when
   both exist) build cohorts. Neither amount nor currency removes a member from
   a cohort, so a 25.00 observation and a 10.00 + 15.00 pair are studied in the
   same cohort.
2. **Explicit real date projection.** `_tieout.Record` takes a `datetime.date`.
   The adapter projects `booked_on` for a statement row and `observed_on` for an
   observation, and rejects a `datetime` before the engine call. Instants stay
   app-owned and are used only for narrowing.
3. **Reference admissibility.** A reference participates only when it is
   non-empty after normalization, is stored as a digest, and both sides have a
   known provider scope. An empty or whitespace-only reference is stored as
   `NULL` on both channels and never hashed, so it can never join two rows.
4. **Reference conflicts first.** A shared non-empty reference inside a known
   provider scope whose amount or currency diverges is
   `CONTRADICTORY`/`CONFLICTING_REFERENCE`. This is evaluated before currency
   partitioning, so a same-reference cross-currency pair is reported as a
   conflict instead of dissolving into two unrelated unmatched sides.
5. **Currencies never mix.** After reference handling, a cohort is partitioned by
   currency. No cross-currency amount is ever matched, and a cross-currency pair
   that merely happens to be near in time is **not** a contradiction. The only
   cross-currency exception is rule 4: the same non-empty reference in a known
   scope with an incompatible amount or currency is a reference conflict, not a
   currency mismatch.
6. **Settlement requires distinguishing evidence.** `UNAMBIGUOUS_MATCH` needs
   exactly one observation and one transaction in the same currency with equal
   amounts and a unique mutual non-empty reference. A reference-free 1×1 cohort
   never settles, even though the engine would pair the singleton; dates and
   amounts alone are not identity. Uniqueness is judged inside the time-connected
   cohort, counting evidence already held by a `SCOPE_UNKNOWN` outcome: a
   reference reused in another period does not block a match, a repeated one in
   the same cohort does.
7. **Groups stay unassigned, and the two kinds of doubt stay distinct.** A
   cohort whose members form a **single complete, balanced member set** (1:1,
   1:N, and N:1 sums, every member used exactly once, totals equal per currency)
   is `AGGREGATE_AMBIGUOUS` with `AGGREGATE_TOTALS_MATCH`. Inside that one set the
   only remaining freedom is **permutation** (which observation pairs with which
   row), and permutations are not evidence: no `MATCHED` role is written and no
   pairing is reported. The group check is arithmetic over the member multiset,
   so it never depends on the library returning an identity permutation, on the
   order a search visits candidates, or on any pairing the library happens to
   emit. When instead **several distinct complete member sets compete** (different
   members or different groupings each fit and none is proven), or only a partial
   assignment exists, the cohort is unresolved: `UNMATCHED` with
   `SUBSET_EXHAUSTED`. There is no best-effort pairing, no scoring tiebreak, and
   no guessing when a search limit is reached.
8. **Engine output is not financial evidence.** A `_tieout` match alone never
   confirms funds, its singleton and date-preference heuristics are never
   treated as distinguishing evidence, and any similarity, confidence, or score
   it returns is never routed into an outcome as proof. Only the structural rules
   above decide.
9. **Explicit contradictions only.** The contradiction set is closed: a shared
   reference with an incompatible amount or currency, an unknown provider format,
   a malformed or unsupported payload, and a recorded event-id conflict. Nothing
   else (including near-in-time rows and cross-currency rows without a shared
   reference) is ever labelled `CONTRADICTORY`.

### 8.2 Outcome semantics

Four semantic classes, two of them with a directional alias that the CLI and
dashboard may display:

| Class | Alias by direction | Meaning | Membership roles written |
| --- | --- | --- | --- |
| `UNAMBIGUOUS_MATCH` | none | exactly one observation and exactly one independent transaction, linked by a unique mutual shared reference with exact amount and currency in a known scope and admissible time | one observation `MATCHED`, one transaction `MATCHED` |
| `AGGREGATE_AMBIGUOUS` | none | the cohort forms a single complete, balanced member set (1:1 / 1:N / N:1 arithmetic), so only permutation inside that set is undetermined | every member `MEMBER`, nothing `MATCHED` |
| `UNMATCHED` | `UNCORROBORATED` when an observation has no backing; `UNMATCHED` when a statement row has no observation | one side exists without the other, no admissible candidate exists, or several complete member sets compete and none is proven | the affected members `MEMBER` |
| `CONTRADICTORY` | `REJECTED` for malformed or unknown payloads | an incompatible amount or currency behind a shared non-empty reference, or a recorded ingestion exception; a currency difference without a shared reference is never this class | members as listed per reason code |

Reason codes (locked vocabulary):

| Reason code | Class | Origin | Raised when | Members recorded |
| --- | --- | --- | --- | --- |
| `MATCHED_REFERENCE` | `UNAMBIGUOUS_MATCH` | `reconciliation` | unique mutual shared reference digest, same known provider scope, exact amount and currency, admissible time | observation and its single transaction, both `MATCHED` |
| `AGGREGATE_TOTALS_MATCH` | `AGGREGATE_AMBIGUOUS` | `reconciliation` | one complete, balanced member set in one currency; only permutation inside that set is undetermined, so no pairing is reported | every cohort member `MEMBER` |
| `NO_FINANCIAL_BACKING` | `UNMATCHED` | `reconciliation` | observation with no corroborating statement row | observation `MEMBER` |
| `NO_NOTIFICATION` | `UNMATCHED` | `reconciliation` | statement row with no observation | transaction `MEMBER` |
| `NO_CANDIDATE_IN_WINDOW` | `UNMATCHED` | `reconciliation` | no candidate after scope, currency, and time narrowing, including cross-currency-only rows that share no reference with the observation | observation `MEMBER` |
| `SCOPE_UNKNOWN` | `UNMATCHED` | `reconciliation` | both sides carry a reference but at least one provider scope is unknown, so reference equality is inadmissible | both members `MEMBER` |
| `SUBSET_EXHAUSTED` | `UNMATCHED` | `reconciliation` | several distinct complete member sets compete and none is proven, or only a partial assignment exists; no best-effort pairing, no permutation-based settlement, no search-limit guessing | the examined members `MEMBER` |
| `CONFLICTING_REFERENCE` | `CONTRADICTORY` | `reconciliation` | the same non-empty independent scoped reference carries an incompatible amount or currency, evaluated before currency partitioning; a currency difference alone, without a shared reference, is not a conflict | both members `MEMBER` |
| `UNKNOWN_PROVIDER_FORMAT` | `CONTRADICTORY` | `ingestion` | an authenticated envelope-valid delivery names a provider or text that no known parser version recognizes | none; attached to `delivery_id` |
| `MALFORMED_PAYLOAD` | `CONTRADICTORY` | `ingestion` | an authenticated envelope-valid delivery is semantically unusable: `schema_version` is an integer other than `1`, or `message_type` does not denote a notification | none; attached to `delivery_id` |
| `EVENT_ID_CONFLICT` | `CONTRADICTORY` | `ingestion` | the same device and `event_id` arrive with a different canonical payload hash (`409`); recorded once per distinct conflicting hash | none; attached to the existing `delivery_id`, whose row is never modified |

Amounts and currencies are matched exactly; there is no tolerance, no fuzzy text
matching, and no currency conversion anywhere in the system.

### 8.3 Normative synthetic cohorts

These cohorts are the reference scenarios for the reconciliation slice. Amounts
are `PEN` unless stated, all members share one known provider scope and one
calendar date, and the reference column shows the normalized reference or "no
reference".

| Cohort | Observations | Statement rows | Expected class | Expected reason code |
| --- | --- | --- | --- | --- |
| S1 | S/ 25.00 (no reference) | S/ 10.00 + S/ 15.00 (no reference) | `AGGREGATE_AMBIGUOUS` | `AGGREGATE_TOTALS_MATCH` |
| S2 | S/ 10.00 + S/ 15.00 (no reference) | S/ 25.00 (no reference) | `AGGREGATE_AMBIGUOUS` | `AGGREGATE_TOTALS_MATCH` |
| S3 | S/ 10.00 + S/ 10.00 (no reference) | S/ 10.00 + S/ 10.00 (no reference) | `AGGREGATE_AMBIGUOUS` | `AGGREGATE_TOTALS_MATCH` |
| S4 | S/ 10.00 reference R1 | S/ 10.00 reference R1 | `UNAMBIGUOUS_MATCH` | `MATCHED_REFERENCE` |
| S5 | S/ 10.00 reference R2 | S/ 12.00 reference R2 | `CONTRADICTORY` | `CONFLICTING_REFERENCE` |
| S6 | S/ 10.00 (no reference) | S/ 10.00 (no reference) | `AGGREGATE_AMBIGUOUS` | `AGGREGATE_TOTALS_MATCH` |
| S7 | S/ 10.00 (no reference) | S/ 10.00 USD (no reference) | `UNMATCHED` | `NO_CANDIDATE_IN_WINDOW` |
| S8 | S/ 10.00 + S/ 20.00 + S/ 30.00 + S/ 40.00 (no reference) | S/ 30.00 + S/ 70.00 (no reference) | `UNMATCHED` | `SUBSET_EXHAUSTED` |

Reading the table:

- **S1 and S2** are the same arithmetic in both directions (1:N and N:1). The
  totals balance exactly, so the cohort is ambiguous; neither direction assigns
  a pair.
- **S3** is the duplicate-10.00 2×2: two equal observations and two equal rows
  with no distinguishing reference. There is exactly **one** complete, balanced
  member set (all four members, 10.00 + 10.00 on each side), and the only
  freedom inside it is which observation pairs with which row. A permutation is
  not a competing member set and is not evidence, so the answer is
  unequivocally `AGGREGATE_AMBIGUOUS`: nothing is paired, no `MATCHED` role is
  written, and the result does not depend on whether a search happens to emit
  the identity permutation.
- **S4** is the only cohort that settles, and only because one unique non-empty
  reference appears on both sides in a known scope with equal amount and
  currency.
- **S5** is a reference conflict: the same non-empty scoped reference carries an
  incompatible amount, so the result is explicit rather than silently unmatched.
- **S6** shows that a reference-free 1×1 cohort does not settle; a library
  singleton pairing is not identity.
- **S7** shows that a cross-currency pair on the same date, sharing no reference,
  is not a contradiction: the rows are simply never candidates for each other.
  S5 is the boundary case where a shared reference makes the difference
  explicit. Currency difference is therefore never decisive by itself: what is
  decisive is the shared non-empty reference or its absence.
- **S8** is the competing-member-set case, and the contrast with S3 is the point
  of the table: the same totals can be explained by two genuinely different
  groupings ({10.00, 20.00} against 30.00 with {30.00, 40.00} against 70.00, or
  30.00 alone against 30.00 with {10.00, 20.00, 40.00} against 70.00). Two or more
  complete member sets compete, none is proven, and no set is complete on the
  remaining evidence, so the cohort is unresolved (`SUBSET_EXHAUSTED`) rather
  than merely permuted (`AGGREGATE_AMBIGUOUS`).

## 9. Package and command surface

| Name | State |
| --- | --- |
| `import payment_reconciliation` | available now; exposes `__version__` |
| `payment_reconciliation.domain` | available now; money policy, UTC instants with a separate observed date, the four typed identities, and two independent evidence models |
| `payment_reconciliation.parsers` | available now; emitter-scoped versioned registry with the `yape/v1`, `yape/v2` and `plin/bbva/v1` grammars and explicit rejections |
| `payment_reconciliation.storage` | available now; the locked schema as package source, WAL connections with the locked pragmas, one `BEGIN IMMEDIATE` per write, idempotent delivery and statement writes, deterministic reads |
| `payment_reconciliation.ingestion` | available now; strict two-tier envelope, canonical payload hash, redacted ingestion exceptions, and the atomic CSV statement importer |
| `payment_reconciliation.reconciliation` | available now; private `_tieout` adapter (`tieout_adapter.py`), six-phase cohort classifier, normative S1–S8 outcomes, and atomic SQLite replacement |
| `payment_reconciliation.api` | available now; authenticated webhook (`POST /webhooks/android-message487`), live HTML dashboard (`GET /`), and JSON endpoints (`/api/summary`, `/api/outcomes`, `/health`) |
| `payment-reconciliation` console script | available now (`payment_reconciliation.cli:main`): `demo`, `serve`, `import-csv`, `import-yape-report`, `reconcile`, `review-candidates`, `export` |
| `docs/SPEC.md` | this file |

CLI safety rules:

- `demo --db <path>` claims an explicit path with exclusive creation and refuses
  an existing database with exit code `2` without modifying its schema or rows.
  Omitting `--db` keeps the fresh temporary database path.
- `demo` has no fixed fallback token: on loopback without `PAYRECON_WEBHOOK_TOKEN`
  it generates a fresh random token per run and never prints or logs it; off
  loopback it exits `2` before creating a database unless the env token is set
  (then dashboard auth is on); `demo --no-serve` needs no token.
- `reconcile` validates `--date-from` and `--date-to` immediately after parsing
  and rejects `--date-from` later than `--date-to` with exit code `2` before
  opening SQLite; equal dates remain valid.
- `reconcile` and `export` reject a missing database file with exit code `2` and
  never create it: a mistyped path is not an empty result.
- A filtered `reconcile` that keeps outcomes crossing its filter prints how many
  it did not re-check.
- `import-csv` enforces the homogeneous statement provider scope in [§6](#6-csv-statement-import-contract).

## 10. AndroidMessage487 transport path

This section documents the transport shape our webhook is built to accept. It
is a design contract derived from the public source of AndroidMessage487 v1.2.1
(MIT, commit `eab80f37e9f4e968db6e67a6509ee3d5f19b856d`), including its
`WebhookClient` payload construction, and of the `notification_key` field added
in v1.3.0 (commit `451248c6fa81390ac6b80e491857e6844023d48e`). **No live
compatibility with a real wallet is claimed**: a debug build of the collector has
delivered synthetic notifications to this webhook from an emulator only.

| Collector behaviour | Our contract |
| --- | --- |
| Body is JSON v1; `schema_version` is written as the JSON integer `1`, not a string | the key is required, its type is an envelope check, and the value `1` is a semantics check |
| Nine keys are always present; `title`, `sender`, `channel_id` are nullable in the collector and may be omitted by `JSONObject` | those three are optional and nullable; canonical form normalizes absent and `null` to `null`, so both hash identically |
| v1.3.0 adds `notification_key` to notifications and v1.2.1 does not send it | optional; both versions are accepted. It never groups or deduplicates payments |
| Text-only notification subset: no images, attachments, or media fields | the thirteen documented keys are the entire recognized set; the nine required keys must be present, the four optional keys may be absent or `null`, and any other key is an envelope rejection reported as `unknown_key`. The collector adds `images` when a notification carries a picture, so that notification is rejected |
| `source` carries the emitter application package name (for example `com.bcp.innovacxion.yapeapp`) and `source_name` an untrusted display hint | neither is the transport scope, the payment channel, nor persisted; they only feed parser resolution, and the stored `provider` comes from the grammar version that matched |
| `Authorization: Bearer <token>` | `PAYRECON_WEBHOOK_TOKEN`, constant-time comparison, `401` with no body on mismatch |
| `event_id` is stable across retries and the retried body is byte-identical | `delivery_id` is the single derivation in [§2](#2-identities); an identical canonical hash returns `200` |
| Delivery is confirmed only for JSON `{"status": "accepted", "event_id": "<the same event_id>"}` | exactly that body for both `202` and `200` |
| `occurred_at` is created by the collector's wall clock | stored as `observed_at`, with the reported date component kept as `observed_on`; `source_timestamp` stays `NULL` because no provider timestamp is reported |
| Optional content-based deduplication inside the collector | **must be disabled** so two legitimate identical payments with different event ids are delivered as two events; our layer never deduplicates on content either |
| `device_id`, `device_code` | `device_id` only as a digest inside the delivery identity and transport scope; `device_code` never persisted, never logged |
| Attachments, body text | never persisted or logged by us |

The transport scope is derived from the authenticated body as documented in
[§2](#2-identities): a fixed collector namespace plus a digest prefix of the
device identifier. It is stable across retries, distinct per device, and
contains no raw device identifier. The wire `source` key never becomes the
scope, and the wire `event_id` is never re-encoded into `source_event_id`.

Example request body (one delivery; retries repeat it byte for byte):

```json
{
  "schema_version": 1,
  "event_id": "9f0c1d2b7a4e4c53b0f1a4d8c0e9b712",
  "device_id": "e7b2c1d4-3a91-4b7e-9a2c-5f8d0e1a2b3c",
  "device_code": "device-local-code",
  "message_type": "notification",
  "occurred_at": "2026-01-15T14:32:07Z",
  "source": "com.bcp.innovacxion.yapeapp",
  "source_name": "Yape",
  "text": "Cliente S***o te envió un pago por S/ 25.00\nNro. de operación: OP-SYNTH-0001",
  "title": "Yape",
  "sender": null,
  "channel_id": null,
  "notification_key": "0|com.bcp.innovacxion.yapeapp|42|synthetic|10123"
}
```

Required response for the collector to consider the delivery delivered:

```json
{"status": "accepted", "event_id": "9f0c1d2b7a4e4c53b0f1a4d8c0e9b712"}
```

## 11. Security and privacy baseline

- The webhook is authenticated, size-limited, and strictly validated in two
  tiers; the app fails closed when no token is configured.
- Auth proves an authorized sender, not settled funds; the README and the
  Android guide (documentation slice) repeat that sentence wherever the token is
  mentioned.
- Error bodies are sanitized without exception: `422` reports closed identifiers
  only (`missing_key`, `unknown_key`, `value_type`, `value_range`,
  `timestamp_format`) and never a submitted key name, value, FastAPI `input`/`ctx`
  payload, or notification text; `409` echoes only the bounded logical
  `delivery_id`.
- Rejected requests persist nothing: no body, no observation, no exception, no
  counter change.
- Storage is minimized but not anonymous: the schema retains `source_event_id`,
  CSV filenames, `transport_scope` (device digest prefix), delivery/observation/
  transaction/statement identifiers, canonical and content SHA-256 digests,
  unsalted SHA-256 of normalized references (enumerable when short), amounts,
  currencies, provider/parser versions, timestamps, row counts, outcome records
  and explanations, and webhook counters. Message text, sender names, device codes,
  clear-text references, raw device identifiers, and bearer tokens never enter it.
- Dashboard access is decided once at startup from the configured bind host:
  loopback stays anonymous; any other host requires the webhook bearer token on
  `/`, `/api/summary`, and `/api/outcomes`, with `/health` public. `Host`,
  `X-Forwarded-*`, and peer address are never consulted. Bearer over plain HTTP is
  not encrypted and a browser cannot send the header by itself, so loopback or a
  tunnel is the way to view the page.
- Logs are allowlisted: identifiers, statuses, counters, reason codes. Bodies,
  headers, tokens, security codes, and notification text never enter a log line.
- Yape security codes are never stored, echoed, or logged.
- Fixtures are synthetic or anonymized; no real financial data enters the
  repository, tests, benchmarks, or demo.

## 12. Delivery plan

| Area | Package path | State |
| --- | --- | --- |
| Scaffold, SPEC, attribution, CI | `pyproject.toml`, `uv.lock`, `LICENSE`, `THIRD_PARTY_NOTICES.md`, `.github/workflows/ci.yml`, `docs/SPEC.md` | present |
| Vendored matching engine (money, records, rules, matching, subset search, results, reports) | `src/payment_reconciliation/_tieout/` | present |
| Domain (money, timestamps, evidence models) | `src/payment_reconciliation/domain/` | present: exact PEN minor units, UTC instants with a separate observed date, four typed identities, two independent evidence models |
| Parsers (versioned Yape/Plin, explicit unknown-format rejection) | `src/payment_reconciliation/parsers/` | present for the synthetic `yape/v1` grammar and the reported `yape/v2` and `plin/bbva/v1` messages; Plin from any other bank is rejected explicitly |
| Storage (schema, transactions, idempotency, counters) | `src/payment_reconciliation/storage/` | present: locked schema constant, WAL and per-connection pragmas, one `BEGIN IMMEDIATE` per write, counters in the same transaction as evidence |
| Ingestion (webhook, CSV importer, sanitized errors) | `src/payment_reconciliation/ingestion/` | present: strict two-tier envelope, canonical payload hash, redacted ingestion exceptions, idempotent CSV importer and bounded Yape spreadsheet conversion |
| Reconciliation (adapter, cohort phases, classifier) | `src/payment_reconciliation/reconciliation/` | present: private `_tieout` adapter, six-phase cohort classifier, four-way outcomes, and atomic SQLite persistence |
| API and dashboard | `src/payment_reconciliation/api/` | present: authenticated webhook, JSON summary/outcomes API, and server-rendered live HTML dashboard |
| CLI, examples, architecture/limits docs | `src/payment_reconciliation/cli.py`, `examples/`, `docs/` | present: Typer CLI (`demo`, `serve`, `import-csv`, `import-yape-report`, `reconcile`, `review-candidates`, `export`), AndroidMessage487 guide, architecture, limitations, and bilingual READMEs |

## 13. Verification and attribution

| Gate | Command | Must show |
| --- | --- | --- |
| Environment | `uv sync --locked --python 3.12` | no lockfile drift |
| Vendored engine | `uv run python -c "from importlib.util import find_spec; from payment_reconciliation._tieout import reconcile; assert callable(reconcile); assert find_spec('tieout') is None"` | no output |
| Lint | `uv run ruff check .` | no findings (includes `DTZ`) |
| Types | `uv run mypy src tests` | no errors (`--strict`) |
| Tests | `uv run pytest` | all pass |
| Whitespace | `git diff --check` | no output |

Parts of this document are executed by the test suite rather than trusted as
prose:

| Check | Proof |
| --- | --- |
| Wire example | the JSON block is parsed; `schema_version` must be the integer `1`; the example must show all thirteen documented keys; `occurred_at` must parse as a UTC instant |
| Ack example | the accepted response must name the same `event_id` as the request example |
| Normative cohorts | the cohort table is parsed; S1–S8 must carry the expected class and reason code, S1/S2 must show both directions of the 25.00 = 10.00 + 15.00 arithmetic, S3 must be the duplicate-10.00 2×2, S8 must show competing complete member sets, and S4 must be the only settling cohort |
| Schema | the single SQL DDL block is applied to a temporary SQLite database; identity uniqueness, actual-integer positive amounts, lowercase 64-hex digests with no embedded NUL, provider namespaces, the singleton counter row, reason-code/class/origin congruence, the per-member and per-outcome `MATCHED` limits, and the class restriction on `MATCHED` roles in both relation tables are enforced there. The package ships the same block as `payment_reconciliation.storage.SCHEMA_SQL`; a parity test proves it is byte-identical to this section, so the installed package never reads repository documentation at runtime |
| Identity | `observations` must not carry a second copy of the scope or event identity |
| Parser rules | the synthetic `yape/v1` fixtures are parsed for their exact money and reference, terminal punctuation is accepted, the security code is discarded, and amount-bearing noise is rejected, so [§5.6](#56-versioned-parser-rules-v1) is executed rather than trusted as prose |
| Outcome vocabulary | the reason-code table must contain exactly the locked codes with their class and origin, and those classes must match the DDL constraint |

`LICENSE` is Apache-2.0 and ships in the built distribution, together with the
vendored engine's Apache-2.0 `LICENSE`. `THIRD_PARTY_NOTICES.md` records exact
versions, licenses, and provenance for every third-party component: the vendored
engine (tieout 0.1.0, commit `d0d9d9b2d3eeea2469f3db427fb41b38ea6a4067`, with
per-module and per-test local deltas), runtime dependencies (FastAPI, Pydantic,
Typer, Rich, Uvicorn, openpyxl), development tools (pytest, Hypothesis, httpx, ruff, mypy), the
projects read for format compatibility without being dependencies, the strict CSV
reader functions adapted from the tieout connector, and the MIT-licensed
webhook-idempotency-demo pattern and repeat-delivery test baseline. No external
`tieout` distribution is installed, declared, or imported.

## Checklist

- [ ] `uv sync --locked --python 3.12` reproduces the environment, `payment_reconciliation._tieout.reconcile` is callable, and no `tieout` module or distribution resolves.
- [ ] The four identifiers in [§2](#2-identities) are still distinct, and `delivery_id` has exactly one derivation.
- [ ] `schema_version` is the JSON integer `1`, the string `"1"` is rejected, and optional keys may be absent or `null`.
- [ ] Two events with different `event_id` and identical text remain two deliveries.
- [ ] The transport scope is collector namespace plus device digest; no raw device identifier is stored.
- [ ] Cohorts are built before amounts are considered; amount and currency never pre-filter group members.
- [ ] `UNAMBIGUOUS_MATCH` comes only from a unique mutual shared reference in a known provider scope.
- [ ] A reference-free 1×1 cohort does not settle, and 1:N / N:1 / 2×2 cohorts stay `AGGREGATE_AMBIGUOUS` with no `MATCHED` role.
- [ ] Competing or partial partitions produce `SUBSET_EXHAUSTED`, never a best-effort pairing.
- [ ] Two equal observations against two equal rows with no reference form one complete member set and stay `AGGREGATE_AMBIGUOUS`, with no pairing and no dependence on an identity permutation.
- [ ] Distinct competing complete member sets, or a partial assignment, produce `SUBSET_EXHAUSTED` instead of a guessed pairing.
- [ ] Currency difference alone is never a contradiction; the same non-empty reference with an incompatible amount or currency is `CONFLICTING_REFERENCE` before any currency partition.
- [ ] Digests reject an embedded NUL as well as wrong length or non-lowercase-hex characters.
- [ ] Empty or whitespace-only references are `NULL` on both channels and never hashed.
- [ ] Parser selection requires an allowlisted emitter package, its validated display hint, and a matching versioned grammar; a display label, `title`, `sender`, `channel_id`, or an amount alone selects nothing.
- [ ] The synthetic `yape/v1` grammar accepts the documented shape including one optional terminal full stop, and rejects excessive precision without rounding.
- [ ] A Yape security code is discarded and never used as a reference; two events that share it share no reference digest.
- [ ] Plin is a channel with per-emitter formats; v0.1 registers only BBVA and rejects unsupported emitters explicitly.
- [ ] Dates reach the vendored engine as explicit real dates (`booked_on`, `observed_on`); instants stay app-owned.
- [ ] Every `400`/`401`/`413`/`422` writes nothing, and a replay moves telemetry only.
- [ ] Re-importing exact statement bytes inserts no rows, two identical rows stay two transactions, and one bad row rejects the whole file.
- [ ] 100 concurrent identical authenticated deliveries persist one observation and 99 replays under real SQLite connections.
- [ ] The shipped schema constant is byte-identical to the DDL block in [§7](#7-sqlite-schema).
- [ ] A `409` is recorded once per distinct conflicting hash, stays visible to the CLI and dashboard, and echoes only `delivery_id`.
- [ ] A `422` reports fixed identifiers only, never a submitted key, value, or notification text.
- [ ] A reconciliation run replaces only its own outcomes; ingestion exceptions survive across runs.
- [ ] Every outcome carries a reason code whose class and origin agree with the locked vocabulary.
- [ ] No message text, device code, token, or clear-text reference appears in the database or logs.
- [ ] The package, license, notices, and vendored-engine boundary checks still pass.

## Next step

Complete physical Android device validation (AndroidMessage487 + live Yape
notifications + official statement export) before publishing v0.1.

Use a dedicated device and an authorized account. Keep the workbook, raw payloads, SQLite files,
identifiers and screenshots private. Record only the build, OS and app versions, counts and verdicts.

1. Follow the [collector guide](../examples/android-message487/README.md). Check that a known
   received payment is visible on the phone and the collector delivers it. Record any redaction
   or unknown format as a failure to validate that path, not as a successful payment.
2. Import the official report into the same isolated database. Compare the received amount and
   Peru-to-UTC conversion locally. Reimport the same report and verify the count does not increase.
3. Run `reconcile`, then `review-candidates`. A reference-free notification must not become an
   individual confirmation. Compare the exported totals with the independent statement and investigate
   unexplained differences before release.
4. Record the result against the tested commit. A green synthetic suite or emulator run alone does
   not satisfy this gate. Rebuild and check the distributions from the exact release commit.
