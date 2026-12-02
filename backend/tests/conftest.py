"""Test setup: point the app at a throwaway local Postgres.

If DATABASE_URL/POSTGRES_URL is already set, it is used as-is (CI or a real
Supabase database). Otherwise a local pgserver instance is started and a
fresh ``vyora_test`` database is created for this run, so tests never touch
any other database and are isolated run-to-run.

This runs at import time (before test modules import ``app.database``),
because the app creates its tables on module import.
"""
import os
from urllib.parse import urlparse, urlunparse


def _ensure_test_database():
    if os.environ.get("DATABASE_URL") or os.environ.get("POSTGRES_URL"):
        return
    try:
        import pgserver
    except ImportError:
        raise RuntimeError(
            "DATABASE_URL is not set and pgserver is not installed. "
            "Set DATABASE_URL to a Postgres DSN or `pip install pgserver`."
        )
    server = pgserver.get_server("/tmp/pgdata-vyora-test")
    uri = server.get_uri()
    import psycopg2

    conn = psycopg2.connect(uri)
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute("DROP DATABASE IF EXISTS vyora_test")
    cur.execute("CREATE DATABASE vyora_test")
    conn.close()
    parsed = urlparse(uri)
    os.environ["DATABASE_URL"] = urlunparse(parsed._replace(path="/vyora_test"))


_ensure_test_database()
