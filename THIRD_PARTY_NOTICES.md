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
| `src/tieout/spec.py` | `spec.py` | adapted: package-relative import; YAML file loading (`load_spec`, `_StrictLoader`) removed together with the PyYAML dependency — `parse_spec` validates data the caller has already loaded |
| `src/tieout/__init__.py` | `__init__.py` | adapted: package docstring and `__all__` without `load_spec` |
| `src/tieout/cli.py` | — | not vendored: this project owns its own command-line interface |
| `src/tieout/connectors/{__init__,csv,stripe,camt}.py` | — | not vendored: Stripe payouts and CAMT.053 statements are outside the approved contract, and the generic CSV reader would be a second statement importer beside the locked one; vendoring them would also add `defusedxml` and `click` |
| `src/tieout/py.typed` | — | not vendored: the distribution does not yet advertise PEP 561 typing |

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
| `tests/test_connectors.py` | — | not vendored: the connectors are not vendored |
| `tests/test_cli.py` | — | not vendored: the upstream CLI is not vendored |

## Runtime dependencies

Pinned in `pyproject.toml`, resolved exactly in `uv.lock`.

| Package | Version | License | Role |
| --- | --- | --- | --- |
| [fastapi](https://github.com/fastapi/fastapi) | 0.165.2 | MIT | Authenticated webhook and dashboard HTTP layer |
| [pydantic](https://github.com/pydantic/pydantic) | 2.14.4 | MIT | Strict request/parser validation, and the vendored spec/rule models |
| [typer](https://github.com/fastapi/typer) | 0.29.3 | MIT | Command-line interface |
| [rich](https://github.com/Textualize/rich) | 14.3.4 | MIT | Terminal output |

License values were read from each installed distribution's metadata
(`License-Expression` / `License` classifiers) at the locked versions above.

## Development and tooling dependencies

Development tools are installed from the `dev` dependency group; they are not
part of the shipped runtime.

| Package | Version | License | Role |
| --- | --- | --- | --- |
| [pytest](https://github.com/pytest-dev/pytest) | 8.4.2 | MIT | Test runner |
| [hypothesis](https://github.com/HypothesisWorks/hypothesis) | 6.170.29 | MPL-2.0 | Property-based tests |
| [ruff](https://github.com/astral-sh/ruff) | 0.17.6 | MIT | Linter and formatter (includes the `DTZ` timezone rules) |
| [mypy](https://github.com/python/mypy) | 1.20.2 | MIT | Static type checker (`--strict`) |

Hypothesis is MPL-2.0 (file-level copyleft). It is used unmodified as a test
dependency and is not linked into the runtime code, so the MPL-2.0 obligations
stay with the Hypothesis files themselves.

## Reference-only projects

The following projects were read to understand notification and collector
formats. **No code was copied from them, and none of them is a dependency of
this repository.** No APK, application, or upstream script was executed.

| Project | Version / commit | License | How it is used |
| --- | --- | --- | --- |
| [AndroidMessage487](https://github.com/andre487/AndroidMessage487) | v1.2.1, `eab80f37e9f4e968db6e67a6509ee3d5f19b856d` | MIT | Documentation of the collector's webhook payload, bearer authentication, retry and acknowledgement behaviour, so our transport path is explicitly compatible in shape |
| [yape-sonido](https://github.com/EijunnN/yape-sonido) | v1.0, `0b37e5d57f57d07faf1c00eef4128ca281fd0f81` | No license identified in the audited source | Behaviour reference for Yape notification capture only |
| [notificationlistenerback](https://github.com/EdixCarlos/notificationlistenerback) | `6531c7208750271bc4497dc56f2e4131330f0a6b` | No license identified in the audited source | Behaviour reference for wallet notification parsing only |

Because no license was identified for `yape-sonido` and
`notificationlistenerback`, no code, fixtures, regular expressions, or assets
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
