"""The HTTP surface: an authenticated webhook over the real ASGI app.

Only the webhook exists in this slice. The dashboard, CLI, and reconciliation
endpoints land in later slices; nothing here reads notification text after the
parser returns.
"""

from __future__ import annotations

from .app import WEBHOOK_PATH, WEBHOOK_TOKEN_ENV, create_app

__all__ = ["WEBHOOK_PATH", "WEBHOOK_TOKEN_ENV", "create_app"]
