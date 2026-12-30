# Third-party notices

This project is distributed under the Apache License 2.0 (see `LICENSE`).

The reconciliation engine is **vendored source code**, not an external
dependency: tieout 0.1.0 (Apache-2.0) lives inside the package as
`src/payment_reconciliation/_tieout/`. Every other third-party component is
consumed as an unmodified package published on the public Python Package Index
and pinned through `uv.lock`. Projects we studied without copying or depending on
are listed separately under "Reference-only projects".

## Vendored source: tieout 0.1.0 (Apache-2.0)

| Item | Value |
| --- | --- |
| Upstream | <https://github.com/Vinay-K-Rajith/tieout> |
| Version / tag | `0.1.0`, commit `d0d9d9b2d3eeea2469f3db427fb41b38ea6a4067` |
| License | Apache-2.0 |
| Copyright | Vinay K Rajith |
| Vendored into | `src/payment_reconciliation/_tieout/` (private module, not part of the public import contract) |
| License copy | `src/payment_reconciliation/_tieout/LICENSE` is the upstream Apache-2.0 text, byte-for-byte; it ships inside the built wheel |
| Modification notices | every adapted file states its local changes in its header, as Apache-2.0 §4(b) requires |

The vendored tree and this notice describe the same commit. The project declares
no `tieout` dependency, installs no `tieout` distribution, and imports no
top-level `tieout` module at runtime; `payment_reconciliation._tieout.engine`
carries the version as a literal (`ENGINE_VERSION = "0.1.0"`) instead of reading
installed distribution metadata.

### Vendored modules

"Verbatim" means byte-for-byte identical to `src/tieout/<module>.py` at that
commit. All paths are relative to `src/payment_reconciliation/_tieout/`.

| Upstream module | Local module | State and local changes |
| --- | --- | --- |
| `src/tieout/errors.py` | `errors.py` | verbatim |
| `src/tieout/money.py` | `money.py` | adapted: package-relative import; the `register_currency` hint names the vendored module instead of `tieout.money` |
| `src/tieout/records.py` | `records.py` | adapted: package-relative imports |
| `src/tieout/conditions.py` | `conditions.py` | adapted: package-relative imports |
| `src/tieout/matching.py` | `matching.py` | adapted: package-relative imports |
| `src/tieout/subset_search.py` | `subset_search.py` | adapted: package-relative imports |
| `src/tieout/result.py` | `result.py` | adapted: package-relative import |
| `src/tieout/report.py` | `report.py` | adapted: package-relative imports |
| `src/tieout/engine.py` | `engine.py` | adapted: package-relative imports; `ENGINE_VERSION` is the literal `"0.1.0"` instead of `importlib.metadata.version("tieout")` |
| `src/tieout/spec.py` | `spec.py` | adapted: package-relative import; YAML file loading (`load_spec`, `_StrictLoader`) removed together with the PyYAML dependency; `parse_spec` validates data the caller has already loaded |
| `src/tieout/__init__.py` | `__init__.py` | adapted: package docstring and `__all__` without `load_spec` |
| `src/tieout/cli.py` | none | not vendored: this project owns its own command-line interface |
| `src/tieout/connectors/{__init__,csv,stripe,camt}.py` | none | not vendored: Stripe payouts and CAMT.053 statements are outside the approved contract, and the generic CSV connector (column mapping, external/content ids, signed amounts, row exclusions) is not this project's statement contract; vendoring it would also add `defusedxml` and `click`. Its strict reader primitives (`check_header`, `iter_rows`) were adapted into `src/payment_reconciliation/ingestion/csv_statement.py` with a local-change notice (see below) |
| `src/tieout/py.typed` | none | not vendored: this project ships its own marker |

No matching, money, record, classification, or reporting behavior was changed by
vendoring. The observable differences are the module namespace, the absence of
the YAML file loader, the `register_currency` hint text, and the engine version
source described above.

### Vendored tests

The upstream suite travels with the vendored source, with imports rewritten to
`payment_reconciliation._tieout`. Every kept case exercises vendored code only.

| Upstream test | Local test (`tests/vendored_tieout/`) | State and exclusions |
| --- | --- | --- |
| `tests/test_money.py` | `test_money.py` | imports only |
| `tests/test_engine.py` | `test_engine.py` | imports only |
| `tests/test_properties.py` | `test_properties.py` | imports only, minus the CSV-round-trip property, which needs the excluded CSV connector |
| `tests/test_spec.py` | `test_spec.py` | imports only, minus the four `load_spec` YAML-file tests, excluded with YAML loading |
| `tests/test_guarantees.py` | `test_guarantees.py` | imports only, minus the connector-dependent cases: generic CSV shape safety, Stripe timezone and date-column handling, CAMT.053 balances/reversals/stable ids, and the `validate_spec` field cross-check |
| `tests/test_connectors.py` | none | not vendored: the connectors are not vendored |
| `tests/test_cli.py` | none | not vendored: the upstream CLI is not vendored |

## Adapted source: tieout generic CSV reader (Apache-2.0)

| Item | Value |
| --- | --- |
| Upstream | tieout 0.1.0, `src/tieout/connectors/csv.py`, commit `d0d9d9b2d3eeea2469f3db427fb41b38ea6a4067` (read from the repository audit ref `refs/payrecon/upstream/tieout/v0.1.0`) |
| License | Apache-2.0 |
| Adapted functions | `check_header` (duplicate-header refusal) and `iter_rows` (strict `csv` reader with an exact field count per row) |
| Adapted into | `src/payment_reconciliation/ingestion/csv_statement.py` |
| Local changes (§4(b)) | The generic column-mapping connector is not vendored; the reader is narrowed to the fixed statement contract in `docs/SPEC.md` §6. Header names are compared case-insensitively after a BOM-tolerant UTF-8 decode. Diagnostics report only a closed reason code and the 1-based data row, never a path, a column name, or a cell value. Blank-row skipping, external/content ids, signed amounts, exclusion lists, and row deduplication are deliberately absent: a statement row's identity is its exact file plus its 1-based data row, and identical rows are legitimate payments. |

The connector itself, its options model, its record-id assignment, and its exclusion behaviour are not part of this package.

## Adapted pattern and test baseline: webhook-idempotency-demo (MIT)

| Item | Value |
| --- | --- |
| Upstream | <https://github.com/SuperRedHat/webhook-idempotency-demo>, commit `7d9b32c487b697e0553d36c98dcea573f2592ab6` |
| License | MIT (the audited `LICENSE` is the complete grant below) |
| Copyright | `Copyright (c) 2026` exactly as published; the audited licence names no holder |
| Adapted | `webhook_idempotency/engine.py:185-203`'s single-transaction resolve-then-ack shape informed the `BEGIN IMMEDIATE` write path in `src/payment_reconciliation/storage/database.py`. The repeated-identical-delivery baseline in `tests/test_exactly_once.py::test_explicit_redelivery_of_same_event_is_idempotent` informed our repeat-delivery test. The 100-concurrent authenticated HTTP test is our own extension of that baseline over independent connections and transactions; it is not an upstream test, whose loop is sequential. |
| Not used | The upstream HMAC flow, inbox/outbox tables, worker, dead-letter queue, and raw-body persistence; those do not satisfy the PayRecon contract, which is one local SQLite transaction with explicit payload-hash conflict detection, `BEGIN IMMEDIATE`, a busy timeout, and no stored body. |

MIT License

Copyright (c) 2026

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.

## Runtime dependencies

Pinned in `pyproject.toml`, resolved exactly in `uv.lock`.

| Package | Version | License | Role |
| --- | --- | --- | --- |
| [fastapi](https://github.com/fastapi/fastapi) | 0.165.2 | MIT | Authenticated webhook and dashboard HTTP layer |
| [pydantic](https://github.com/pydantic/pydantic) | 2.14.4 | MIT | Strict request/parser validation, and the vendored spec/rule models |
| [typer](https://github.com/fastapi/typer) | 0.29.3 | MIT | Command-line interface |
| [rich](https://github.com/Textualize/rich) | 14.3.4 | MIT | Terminal output |
| [openpyxl](https://foss.heptapod.net/openpyxl/openpyxl) | 3.1.5 | MIT | Reading the spreadsheet Yape emails (`import-yape-report`) |
| [uvicorn](https://github.com/encode/uvicorn) | 0.55.0 | BSD-3-Clause | ASGI server for the webhook and live dashboard |

License values were read from each installed distribution's metadata
(`License-Expression` / `License` classifiers) at the locked versions above.

## Development and tooling dependencies

Development tools are installed from the `dev` dependency group; they are not
part of the shipped runtime.

| Package | Version | License | Role |
| --- | --- | --- | --- |
| [pytest](https://github.com/pytest-dev/pytest) | 8.4.2 | MIT | Test runner |
| [hypothesis](https://github.com/HypothesisWorks/hypothesis) | 6.170.29 | MPL-2.0 | Property-based tests |
| [httpx](https://github.com/encode/httpx) | 0.29.0 | BSD-3-Clause | ASGI test client for the real webhook app |
| [ruff](https://github.com/astral-sh/ruff) | 0.17.6 | MIT | Linter and formatter (includes the `DTZ` timezone rules) |
| [mypy](https://github.com/python/mypy) | 1.20.2 | MIT | Static type checker (`--strict`) |
| [hatchling](https://github.com/pypa/hatch) | 1.33.0 | MIT | Build backend, also used to test the built archives |

Hypothesis is MPL-2.0 (file-level copyleft). It is used unmodified as a test
dependency and is not linked into the runtime code, so the MPL-2.0 obligations
stay with the Hypothesis files themselves.

## Reference-only projects

The following projects were read to understand notification and collector
formats. **No code was copied from them, and none of them is a dependency of
this repository.** Only AndroidMessage487 was run, in an emulator.

| Project | Version / commit | License | How it is used |
| --- | --- | --- | --- |
| [AndroidMessage487](https://github.com/andre487/AndroidMessage487) | v1.2.1, `eab80f37e9f4e968db6e67a6509ee3d5f19b856d`; v1.3.0, `451248c6fa81390ac6b80e491857e6844023d48e` | MIT | Documentation of the collector's webhook payload, bearer authentication, retry and acknowledgement behaviour, so our transport path is explicitly compatible in shape |
| [yape-sonido](https://github.com/EijunnN/yape-sonido) | v1.0, `0b37e5d57f57d07faf1c00eef4128ca281fd0f81` | No license identified in the audited source | Behaviour reference for Yape notification capture only |
| [notificationlistenerback](https://github.com/EdixCarlos/notificationlistenerback) | `6531c7208750271bc4497dc56f2e4131330f0a6b` | No license identified in the audited source | Behaviour reference for wallet notification parsing only |
| [NotiPago](https://github.com/angel113-cmyk/NotiPago) | `8b15677717200a4d29fd234251ff6cf8ee091591` | No license identified in the audited source | Wording of the Yape and Plin (BBVA) messages only |
| [cuadre](https://github.com/S-kkipie/cuadre) | `54929bda05d10250f645f8e089b9a30e70bfbe57` | No license identified in the audited source | Wording of the Yape and Plin (BBVA) messages only |
| [pagoOK](https://github.com/Sirveme/pagoOK) | `91219cc688d0d75e5dde808495b00f79c6182f85` | No license identified in the audited source | Wording of the Yape message only |

Because no license was identified for `yape-sonido`, `notificationlistenerback`,
`NotiPago`, `cuadre` and `pagoOK`, no code, fixtures, regular expressions, or assets
from them may be copied into this repository. Our Yape/Plin parsers are written
from scratch and tested only against synthetic/anonymized fixtures.

## Attribution in downstream binaries

The built wheel ships the Apache-2.0 license text twice: the project `LICENSE`
and the vendored `payment_reconciliation/_tieout/LICENSE`, both under
`.dist-info/licenses/`, plus the vendored license inside the package directory.
When redistributing this project, keep this file together with the packages
listed above; Apache-2.0 (this project and the vendored engine) and MPL-2.0
(Hypothesis, test-time only) both require their notices to travel with the
software.
