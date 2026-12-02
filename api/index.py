"""Vercel Python entrypoint: re-export the FastAPI app.

Vercel loads a file exposing a top-level ``app`` variable as the Function
handler. The app itself lives in backend/app/main.py.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

from app.main import app  # noqa: E402,F401  (re-exported for Vercel)
