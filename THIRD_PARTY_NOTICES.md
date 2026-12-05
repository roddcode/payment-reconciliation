# Third-party notices

This project is distributed under the Apache License 2.0 (see `LICENSE`).

**No third-party source code is vendored in this repository.** Every component
below is consumed as an unmodified package published on the public Python
Package Index and pinned through `uv.lock`. The only upstream code we studied
without depending on it is listed separately under "Reference-only projects".

## Runtime dependencies

Pinned in `pyproject.toml`, resolved exactly in `uv.lock`.

| Package | Version | License | Role |
| --- | --- | --- | --- |
| [tieout](https://github.com/Vinay-K-Rajith/tieout) | 0.1.0 (exact pin) | Apache-2.0 | Math-only matching engine (1:1, 1:N, N:1 subset search, integer minor-unit money) used behind `payment_reconciliation.reconciliation.tieout_adapter` |
| [fastapi](https://github.com/fastapi/fastapi) | 0.165.2 | MIT | Authenticated webhook and dashboard HTTP layer |
| [pydantic](https://github.com/pydantic/pydantic) | 2.14.4 | MIT | Strict request/parser validation |
| [typer](https://github.com/fastapi/typer) | 0.29.3 | MIT | Command-line interface |
| [rich](https://github.com/Textualize/rich) | 14.3.4 | MIT | Terminal output |

License values were read from each installed distribution's metadata
(`License-Expression` / `License` classifiers) at the locked versions above.

### tieout 0.1.0 provenance

The integration target was verified to be the audited upstream source, not a
different build:

* Public source tag commit: `d0d9d9b2d3eeea2469f3db427fb41b38ea6a4067`
  (`Vinay-K-Rajith/tieout`).
* The PyPI `tieout==0.1.0` wheel and sdist contain the same 17 package files as
  that tag.
* Wheel SHA-256: `33171f59fc76289e9208d5b30e9ac4cf5e0069ab2ae181fa5f3c4425d2197dc8`.
* License shipped in the wheel: Apache-2.0 (matches `LICENSE` in this
  repository).

`tieout` is pinned exactly (`tieout==0.1.0`). Upgrading it requires re-running
the provenance check above, because our reconciliation outcomes depend on its
observable matching behaviour.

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

`LICENSE` is shipped in the built distribution (`license-files = ["LICENSE"]`).
When redistributing this project, keep this file together with the packages
listed above; Apache-2.0 (tieout) and MPL-2.0 (Hypothesis, build-time only) both
require their notices to travel with the software.
