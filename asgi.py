"""ASGI entry point for Litestar application."""

from __future__ import annotations

from passerby.web.main import create_app

app = create_app()
