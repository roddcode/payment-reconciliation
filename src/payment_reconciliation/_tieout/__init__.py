"""Vendored matching engine: exact money, records, rules, and reconciliation.

Vendored source: tieout 0.1.0 (Apache-2.0), upstream tag commit
``d0d9d9b2d3eeea2469f3db427fb41b38ea6a4067``. The modules ``errors``, ``money``,
``records``, ``conditions``, ``matching``, ``subset_search``, ``engine``,
``result``, ``report``, and ``spec`` were copied from that tree; every local
change is recorded both in the module it touches and in
``THIRD_PARTY_NOTICES.md``. ``LICENSE`` in this directory is the upstream
Apache-2.0 text and ships inside the built wheel.

This package is private to ``payment_reconciliation``:

* it is the project's single matching engine and single money model, so no
  parallel implementation may be added next to it;
* it reads no installed distribution, so an external ``tieout`` package is
  neither required nor consulted at runtime;
* its types never appear in the public domain, API, or CLI contract — the
  application layer projects its own models onto ``Record``, ``Source``, ``Rule``
  and maps ``Result`` back;
* a match it reports is arithmetic, never financial evidence.
"""

# Modified for Payment Reconciliation (Apache-2.0 §4(b)). Upstream: tieout 0.1.0,
# commit d0d9d9b2d3eeea2469f3db427fb41b38ea6a4067, Apache-2.0 (the upstream text
# ships unchanged as LICENSE in this directory). Local changes to this
# initializer: package-relative imports; the YAML ``load_spec`` loader is not
# vendored, so ``load_spec`` is omitted from the imports and from ``__all__``
# (``parse_spec`` remains); the package intro and provenance above are rewritten
# for this vendor copy. See THIRD_PARTY_NOTICES.md for every module and test.

from .engine import ENGINE_VERSION as __version__
from .engine import reconcile
from .errors import ConnectorError, InputError, MoneyError, SpecError, TieoutError
from .records import Record, Source
from .result import Break, BreakReason, Match, Result, RunInfo
from .spec import Rule, RuleKind, Spec, parse_spec

__all__ = [
    "Break",
    "BreakReason",
    "ConnectorError",
    "InputError",
    "Match",
    "MoneyError",
    "Record",
    "Result",
    "Rule",
    "RuleKind",
    "RunInfo",
    "Source",
    "Spec",
    "SpecError",
    "TieoutError",
    "__version__",
    "parse_spec",
    "reconcile",
]
