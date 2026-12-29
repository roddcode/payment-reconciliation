# Limitations and Non-Goals (v0.1)

This document states explicitly what v0.1 **does not do** and what has **not yet been verified**.

## Verification status

- **Synthetic fixtures only:** All parsers, statements, tests, benchmarks, and the flagship demo
  use synthetic/anonymized data.
- **No physical Android verification yet:** The `AndroidMessage487` webhook contract was derived
  from the audited v1.2.1 source code, not from live device capture. Physical validation with an
  Android device, real Yape notifications, and an official bank/wallet statement export is pending.

## Wallet and currency scope

- **Yape synthetic grammar only (`yape/v1`):** Only the documented synthetic `yape/v1` notification
  shape is registered. Real-world template variations will be rejected explicitly as
  `UNKNOWN_PROVIDER_FORMAT` until verified and registered as a new parser version.
- **No Plin parser registered:** Plin is a multi-emitter channel with per-bank notification formats.
  No Plin format has been verified in v0.1, so Plin notifications are rejected explicitly rather
  than guessed.
- **PEN only at domain boundary:** `Money` enforces `PEN` (integer minor units, strictly positive,
  no rounding) in v0.1. There is no currency conversion.

## Matching and reconciliation boundaries

- **No LLM, no fuzzy matching, no scoring tiebreaks:** Determinism is not certainty. When
  evidence is insufficient (e.g., two identical `S/ 10.00` payments on the same day without
  distinguishing references), the engine refuses to pair them (`AGGREGATE_AMBIGUOUS`) rather than
  guessing.
- **Bearer auth is not financial proof:** Webhook authentication proves only that an authorized
  collector sent the HTTP request; it never proves that funds settled.
- **Manual obligation linking:** The `obligations` table exists in the schema as an independent
  commercial dimension, but v0.1 does not ship ERP/SUNAT invoicing or automated sales matching.
- **Ordered date filters and homogeneous statement scope:** `reconcile` rejects `--date-from`
  later than `--date-to` before opening SQLite (equal dates remain valid), and a CSV statement
  must use one provider scope across all rows: either all blank/unknown or the same named
  provider. Mixing blank and named provider cells rejects the whole file.
- **Scoped runs keep boundary-crossing outcomes intact:** A `reconcile` filtered by provider or
  date range preserves any existing outcome that has both in-scope and out-of-scope members (for
  example a cross-midnight match). Its in-scope members are not recomputed; unrelated in-scope
  members are still recomputed.

## Operational scope

- **No demo overwrite:** `demo --db` creates a new SQLite file and refuses an existing path with
  exit code `2`; omit `--db` for an ephemeral database.
- **Single local SQLite file:** Designed for single-node local or small-business operation in WAL
  mode, not multi-tenant SaaS or distributed horizontal scaling.
- **No user authentication or retention/delete CLI:** The dashboard is intended for local or
  network-restricted inspection; v0.1 does not include multi-user RBAC or automated data purging.
