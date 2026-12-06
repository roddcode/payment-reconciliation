"""The HTTP surface: authenticated webhook, JSON summary/outcomes API, and live dashboard."""

from __future__ import annotations

from .app import WEBHOOK_PATH, WEBHOOK_TOKEN_ENV, create_app
from .dashboard import build_dashboard_snapshot, format_pen_minor, render_dashboard_html

__all__ = [
    "WEBHOOK_PATH",
    "WEBHOOK_TOKEN_ENV",
    "build_dashboard_snapshot",
    "create_app",
    "format_pen_minor",
    "render_dashboard_html",
]
