"""Authenticated ASGI webhook for the AndroidMessage487 v1 text-only transport.

The endpoint is deliberately not a Pydantic body parameter: FastAPI reads and
validates a declared body before resolving dependencies, which would let an
oversized, unauthenticated, or malformed body reach parsing first. Here the
bearer token is checked before the request stream is touched, the size limit is
enforced on the bytes actually received (so a chunked body cannot bypass it), and
only then is the document parsed and validated.

Wire contract (``docs/SPEC.md`` section 5): ``202`` for a new delivery identity,
the same body with ``200`` for a replay, ``409`` for the same identity with a
different canonical payload, ``400``/``401``/``413``/``422`` for transport
rejections that write nothing. Response bodies and log lines are allowlisted;
they never contain the token, the request body, notification text, a device
code, or a field name.
"""

from __future__ import annotations

import asyncio
import hmac
import ipaddress
import json
import logging
import os
from typing import Final

from fastapi import FastAPI, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse

from .. import __version__
from ..ingestion import (
    MAX_WEBHOOK_BODY_BYTES,
    EnvelopeError,
    WebhookIngestor,
    validate_envelope,
)
from ..parsers import DEFAULT_REGISTRY, ParserRegistry
from ..storage import Database, DeliveryDisposition
from .dashboard import build_dashboard_snapshot, render_dashboard_html

WEBHOOK_PATH: Final = "/webhooks/android-message487"
WEBHOOK_TOKEN_ENV: Final = "PAYRECON_WEBHOOK_TOKEN"

_logger = logging.getLogger(__name__)


def is_loopback_host(host: str) -> bool:
    """Return whether a configured bind host is a literal loopback IP or localhost."""
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def create_app(
    database: Database,
    *,
    registry: ParserRegistry = DEFAULT_REGISTRY,
    demo_mode: bool = False,
    require_dashboard_auth: bool = False,
) -> FastAPI:
    """Build the ASGI app, or refuse to start when the token is not configured.

    ``require_dashboard_auth`` protects ``/``, ``/api/summary`` and
    ``/api/outcomes`` with the same bearer token as the webhook; ``/health``
    stays public. The default ``False`` preserves existing in-process callers.
    Whoever serves the app off loopback must enable it; the CLI derives it from
    the configured bind host at startup.
    """
    token = os.environ.get(WEBHOOK_TOKEN_ENV, "")
    if not token:
        raise RuntimeError(f"{WEBHOOK_TOKEN_ENV} must be set and non-empty")
    database.initialize()
    ingestor = WebhookIngestor(database, registry=registry)
    app = FastAPI(title="payment-reconciliation", version=__version__)

    def dashboard_rejection(request: Request) -> Response | None:
        if not require_dashboard_auth or _authorized(
            request.headers.get("authorization"), token
        ):
            return None
        _logger.warning("dashboard rejected status=401")
        return Response(status_code=401)

    @app.get("/health")
    async def health() -> JSONResponse:
        return JSONResponse({"status": "ok", "version": __version__})

    @app.get("/api/summary")
    async def api_summary(request: Request) -> Response:
        rejected = dashboard_rejection(request)
        if rejected is not None:
            return rejected
        snapshot = await asyncio.to_thread(build_dashboard_snapshot, database)
        return JSONResponse(
            {
                "version": snapshot["version"],
                "engine": snapshot["engine"],
                "webhook_stats": snapshot["webhook_stats"],
                "evidence_counts": snapshot["evidence_counts"],
                "totals": snapshot["totals"],
                "counts_by_class": snapshot["counts_by_class"],
            }
        )

    @app.get("/api/outcomes")
    async def api_outcomes(request: Request) -> Response:
        rejected = dashboard_rejection(request)
        if rejected is not None:
            return rejected
        snapshot = await asyncio.to_thread(build_dashboard_snapshot, database)
        return JSONResponse(
            {
                "reconciliation_outcomes": snapshot["reconciliation_outcomes"],
                "ingestion_exceptions": snapshot["ingestion_exceptions"],
            }
        )

    @app.get("/", response_class=HTMLResponse)
    async def dashboard(request: Request) -> Response:
        rejected = dashboard_rejection(request)
        if rejected is not None:
            return rejected
        snapshot = await asyncio.to_thread(build_dashboard_snapshot, database)
        return HTMLResponse(render_dashboard_html(snapshot, demo_mode=demo_mode))

    @app.post(WEBHOOK_PATH)
    async def android_message487(request: Request) -> Response:
        if not _authorized(request.headers.get("authorization"), token):
            _logger.warning("webhook rejected status=401")
            return Response(status_code=401)

        body = await _read_body(request)
        if body is None:
            _logger.warning("webhook rejected status=413")
            return Response(status_code=413)

        try:
            document = json.loads(body, parse_constant=_reject_json_constant)
        except (ValueError, UnicodeDecodeError, RecursionError):
            # Deeply nested JSON is not a document this endpoint can accept, and
            # it must not surface as an unhandled server error.
            _logger.warning("webhook rejected status=400 reason=invalid_json")
            return _rejected(400, "invalid_json")
        if not isinstance(document, dict):
            _logger.warning("webhook rejected status=400 reason=invalid_json")
            return _rejected(400, "invalid_json")

        try:
            payload = validate_envelope(document)
        except EnvelopeError as error:
            _logger.warning(
                "webhook rejected status=422 reason=invalid_envelope errors=%s",
                ",".join(error.errors),
            )
            return JSONResponse(
                status_code=422,
                content={
                    "status": "rejected",
                    "reason": "invalid_envelope",
                    "errors": list(error.errors),
                },
            )

        # The SQLite write is blocking; keep the event loop free and let the
        # database lock (with busy_timeout) serialize concurrent duplicates.
        result = await asyncio.to_thread(ingestor.ingest, payload)
        if result.status is DeliveryDisposition.CONFLICT:
            _logger.warning("webhook admitted status=409 delivery_id=%s", result.delivery_id)
            return JSONResponse(
                status_code=409,
                content={"status": "conflict", "delivery_id": result.delivery_id},
            )
        status_code = 202 if result.status is DeliveryDisposition.ACCEPTED else 200
        _logger.info("webhook admitted status=%d delivery_id=%s", status_code, result.delivery_id)
        return JSONResponse(
            status_code=status_code,
            content={"status": "accepted", "event_id": result.source_event_id},
        )

    return app


def _reject_json_constant(value: str) -> object:
    # NaN/Infinity are Python extensions, not JSON; the canonical payload hash
    # forbids them, and the transport contract calls them unparseable JSON.
    raise ValueError("non-JSON numeric constant")


def _authorized(header: str | None, token: str) -> bool:
    if header is None:
        return False
    scheme, separator, provided = header.partition(" ")
    if not separator or scheme != "Bearer" or not provided:
        return False
    return hmac.compare_digest(provided.encode("utf-8"), token.encode("utf-8"))


async def _read_body(request: Request) -> bytes | None:
    """Return the body, or ``None`` when it exceeds the limit in either form."""
    declared = request.headers.get("content-length")
    if declared is not None:
        try:
            if int(declared) > MAX_WEBHOOK_BODY_BYTES:
                return None
        except ValueError:
            pass
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > MAX_WEBHOOK_BODY_BYTES:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


def _rejected(status_code: int, reason: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"status": "rejected", "reason": reason},
    )


__all__ = ["WEBHOOK_PATH", "WEBHOOK_TOKEN_ENV", "create_app", "is_loopback_host"]
