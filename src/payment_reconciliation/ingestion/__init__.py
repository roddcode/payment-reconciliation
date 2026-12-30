"""Ingestion: the authenticated webhook pipeline and the statement importer.

``validate_envelope`` plus ``WebhookIngestor`` turn one AndroidMessage487 v1
payload into exactly one atomic storage write, while ``import_statement`` turns
one independent statement file into one atomic statement import. Neither path
deduplicates on content: a retried delivery is identified by its canonical
payload hash, and a statement row is identified by its file plus data row.
"""

from __future__ import annotations

from .csv_statement import CsvStatementError, import_statement
from .webhook import (
    MAX_WEBHOOK_BODY_BYTES,
    AndroidMessage487Payload,
    EnvelopeError,
    IngestResult,
    WebhookIngestor,
    canonical_payload_sha256,
    validate_envelope,
)
from .yape_report import YAPE_REPORT_FILENAME, YapeReport, convert_yape_report

__all__ = [
    "MAX_WEBHOOK_BODY_BYTES",
    "AndroidMessage487Payload",
    "CsvStatementError",
    "EnvelopeError",
    "IngestResult",
    "YAPE_REPORT_FILENAME",
    "WebhookIngestor",
    "YapeReport",
    "canonical_payload_sha256",
    "convert_yape_report",
    "import_statement",
    "validate_envelope",
]
