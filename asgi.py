"""ASGI entry point for Litestar application."""

from app.litestar_app.main import create_app

app = create_app()
