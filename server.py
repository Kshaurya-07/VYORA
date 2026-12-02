"""Vercel entrypoint: expose the FastAPI app.

Vercel's native FastAPI detection looks for a top-level ``app`` instance in
a supported entrypoint file (server.py at the repo root). The app itself
lives in backend/app/main.py; add backend/ to sys.path so its absolute
``from app.…`` imports resolve.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "backend"))

from app.main import app  # noqa: E402,F401  (re-exported for Vercel)
