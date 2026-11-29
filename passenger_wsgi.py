"""Passenger/CloudLinux WSGI entry point for the FastAPI application."""

from a2wsgi import ASGIMiddleware

from app.main import app


application = ASGIMiddleware(app)
