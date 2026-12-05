"""Deterministic, evidence-first payment notification ingestion and reconciliation.

A payment notification is not a payment: notifications are observations that
must be corroborated by an independent financial statement before they count as
money. This package is assembled slice by slice; for now it exposes only the
distribution version and package metadata, so that installs, imports, and the
vendored ``payment_reconciliation._tieout`` matching engine (tieout 0.1.0 source,
Apache-2.0) can be verified on their own.
"""

from __future__ import annotations

__all__ = ["__version__"]

__version__ = "0.1.0"
