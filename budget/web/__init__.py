"""Mobile-first web app (PWA). Imports services, never the database directly."""

from .app import create_app

__all__ = ["create_app"]
