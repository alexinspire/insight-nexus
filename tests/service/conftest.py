"""Fixture wiring for tests/service/.

A missing POSTGRES_DSN is a FAILURE, not a skip. A skipped test is a green
that means nothing (Appendix §3.6); the point of H-A is a suite that actually
exercises Postgres.
"""
from __future__ import annotations

import os

import psycopg
import pytest

_SCHEMA = """
CREATE TABLE IF NOT EXISTS public.run_idempotency (
  idempotency_key text        PRIMARY KEY,
  response        jsonb       NOT NULL,
  created_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS run_idempotency_created_at_idx
  ON public.run_idempotency (created_at);
"""


@pytest.fixture(scope="session")
def dsn() -> str:
    value = os.environ.get("POSTGRES_DSN", "").strip()
    if not value:
        pytest.fail(
            "POSTGRES_DSN is required for tests/service/. "
            "Local: `set -a; . ./.env; set +a`. CI: the postgres service container.",
            pytrace=False,
        )
    return value


@pytest.fixture(scope="session", autouse=True)
def _schema(dsn: str):
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(_SCHEMA)
    yield


@pytest.fixture(autouse=True)
def _clean(dsn: str):
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute("TRUNCATE public.run_idempotency")
    yield
