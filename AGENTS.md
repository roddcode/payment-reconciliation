# Agent guide

Bootstrap for coding agents working in this repository. The normative contract is
[`docs/SPEC.md`](docs/SPEC.md); design, limits, and security boundaries live in
[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md),
[`docs/LIMITATIONS.md`](docs/LIMITATIONS.md), and [`SECURITY.md`](SECURITY.md).

## Setup and checks

Requires Python 3.12+ and `uv`. Run from the repository root. `uv sync` and `uv build` may download
packages; the checks and the demo need no network:

```bash
uv sync --locked --python 3.12
uv run ruff check .
uv run mypy src tests
uv run pytest
uv run payment-reconciliation demo
uv run payment-reconciliation demo --no-serve
uv build
```

`demo` runs five synthetic adversarial scenarios on a temporary SQLite database and
serves `http://127.0.0.1:8000/` until it is interrupted, so use `--no-serve` in scripts: it exits
after printing the results.
`demo --db <path>` creates a new database and refuses an existing path with exit code `2`.
`uv build` writes the wheel and sdist to `dist/`.

## Module map

- `src/payment_reconciliation/cli.py`: Typer CLI with `demo`, `serve`, `import-csv`, `import-yape-report`, `reconcile`, `review-candidates`, and `export`.
- `src/payment_reconciliation/api/`: FastAPI webhook, dashboard JSON endpoints, and server-rendered HTML dashboard.
- `src/payment_reconciliation/domain/`: money policy, UTC timestamps, identities, and evidence models.
- `src/payment_reconciliation/parsers/`: versioned parser registry with the synthetic `yape/v1` and the reported, unverified `yape/v2` and `plin/bbva/v1`; anything else is rejected explicitly.
- `src/payment_reconciliation/storage/`: locked schema constant, WAL connections, transactional writes, and reads.
- `src/payment_reconciliation/ingestion/`: strict webhook envelope, canonical payload hash, atomic CSV statement import, and the Yape report converter.
- `src/payment_reconciliation/reconciliation/`: six-phase classifier, atomic outcome replacement, and the only adapter over `_tieout`.
- `src/payment_reconciliation/_tieout/`: vendored tieout 0.1.0 source (Apache-2.0), private to the package.
- `benchmarks/evidence_simulator.py`: payments with a known truth, damaged evidence, and the comparison published in both READMEs. Rerun it and update both tables when the engine or the simulator changes.

## Invariants

- Every write path opens one `BEGIN IMMEDIATE` transaction and every dashboard read uses one deferred snapshot: `src/payment_reconciliation/storage/database.py` (`Database.transaction`, `Database.read_snapshot`), used by `record_delivery`, `record_statement`, `reconcile_database`, and `build_dashboard_snapshot`. Covered by `tests/test_storage.py` and `tests/test_dashboard_snapshot.py`.
- `src/payment_reconciliation/storage/schema.py` and the SQL DDL in `docs/SPEC.md` §7 are byte-identical; change them together. Enforced by `test_schema_constant_matches_the_published_ddl` in `tests/test_storage.py`.
- Delivery idempotency is keyed by `(transport_scope, source_event_id)` and the canonical payload hash: an identical retry replays, and the same identity with a different hash returns `409` and records one exception without modifying existing rows. Enforced by `src/payment_reconciliation/storage/database.py` (`record_delivery`) and `src/payment_reconciliation/ingestion/webhook.py` (`canonical_payload_sha256`).
- Money is integer minor units (`amount_minor: int`) with exact `Decimal` parsing at boundaries; never `float`. Enforced by `src/payment_reconciliation/domain/money.py` and the SQLite `typeof(amount_minor) = 'integer'` checks in `storage/schema.py`.
- Ambiguity never becomes a match: only a unique mutual non-empty reference in a known scope and admissible time produces `UNAMBIGUOUS_MATCH`; groups stay `AGGREGATE_AMBIGUOUS` or `SUBSET_EXHAUSTED` with no pairing. Enforced by `src/payment_reconciliation/reconciliation/engine.py` and `tieout_adapter.py`.
- Scoped reconciliation preserves boundary-crossing outcomes: only outcomes entirely inside the examined members are replaced, and in-scope members of a crossing outcome are skipped. Enforced by `StoredOutcome.within` and `replace_reconciliation_outcomes_in_connection` in `src/payment_reconciliation/storage/database.py`, called from `reconciliation/engine.py`.
- Core never calls an LLM: `src/payment_reconciliation/reconciliation/models.py` rejects non-zero inference counts or cost, and `pyproject.toml` runtime dependencies include no LLM client.
- `src/payment_reconciliation/_tieout/` is vendored Apache-2.0 code from tieout 0.1.0. Edit it only when a required fix cannot live in project-owned code; then record the local change in the module header (Apache-2.0 §4(b)), keep `_tieout/LICENSE` unchanged, and update `THIRD_PARTY_NOTICES.md` (including the affected module/compatibility delta). Enforced by `tests/test_vendored_tieout.py` and `tests/test_packaging.py`.

## Test rules

- Tests run offline with synthetic or anonymized data only; no network, API keys, or real financial data.
- Write the failing deterministic test first (RED), then the minimal fix (GREEN), then run the focused tests and the full suite.
- Never weaken, skip, or delete tests, and never relax `ruff` or `mypy --strict` to pass.
- Pass `encoding="utf-8"` explicitly on file reads and writes; Windows defaults are not UTF-8.

## Documentation updates

- When a number, command, or limit changes, update `README.md`, `README.es.md`, `docs/LIMITATIONS.md`, and `docs/ARCHITECTURE.md` in the same change, and verify with real commands or grep.
- Schema changes require `docs/SPEC.md` §7 and `src/payment_reconciliation/storage/schema.py` together.
- Security behavior changes require `SECURITY.md`; user-visible release changes require `CHANGELOG.md`.
