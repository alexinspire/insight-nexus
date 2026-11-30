"""Postgres-backed idempotency store for the /v1/route seam.

Replaces the in-process dict recorded in Appendix H.5: that dict was coherent
only at one uvicorn worker, returned different answers to identical keys under
N > 1 workers, and forgot every key on restart. It is the "looks installed,
is inert" failure H.3 flags.

Table public.run_idempotency (created in Session 6; verify its shape with psql):
  idempotency_key text primary key   -- verbatim Idempotency-Key header
  response        jsonb not null     -- original body, WITHOUT the cached flag
  created_at      timestamptz        -- 24h TTL enforced on read

Sync psycopg, not asyncpg: service/main.py is a sync endpoint whose deadline
path uses futures.result(timeout=...). Do not convert to async here.
"""
from __future__ import annotations

import json
import os
from collections.abc import Callable

from psycopg_pool import ConnectionPool

_TTL = "24 hours"

_pool: ConnectionPool | None = None


def _dsn() -> str:
    dsn = os.environ.get("POSTGRES_DSN", "").strip()
    if not dsn:
        raise RuntimeError(
            "POSTGRES_DSN is not set. The idempotency store needs it. "
            "Local: `set -a; . ./.env; set +a`. CI: the postgres service."
        )
    return dsn


def pool() -> ConnectionPool:
    global _pool
    if _pool is None:
        # timeout=5.0 so a dead DB fails in 5s, not psycopg_pool's 30s default —
        # that default would exceed n8n's 30s Call Router timeout.
        _pool = ConnectionPool(_dsn(), min_size=1, max_size=8, timeout=5.0, open=True)
    return _pool


def close() -> None:
    global _pool
    if _pool is not None:
        _pool.close()
        _pool = None


def _decode(raw: object) -> dict:
    return json.loads(raw) if isinstance(raw, str) else raw  # type: ignore[return-value]


def get(key: str) -> dict | None:
    with pool().connection() as conn:
        row = conn.execute(
            "SELECT response FROM run_idempotency "
            "WHERE idempotency_key = %s AND created_at > now() - %s::interval",
            (key, _TTL),
        ).fetchone()
    return _decode(row[0]) if row else None


def _store(key: str, payload: dict) -> bool:
    """True if this call wrote a fresh row; False if it lost a race."""
    with pool().connection() as conn:
        row = conn.execute(
            "INSERT INTO run_idempotency (idempotency_key, response, created_at) "
            "VALUES (%s, %s::jsonb, now()) "
            "ON CONFLICT (idempotency_key) DO UPDATE "
            "  SET response = EXCLUDED.response, created_at = now() "
            "  WHERE run_idempotency.created_at <= now() - %s::interval "
            "RETURNING 1",
            (key, json.dumps(payload), _TTL),
        ).fetchone()
    return row is not None


def get_or_create(key: str, compute: Callable[[], dict]) -> tuple[dict, bool]:
    """Return (payload, cached). Exactly one caller per fresh key sees cached=False.

    There is no in-process key lock: the old _key_locks dict was unbounded and
    useless across workers, and ON CONFLICT gives the cross-process guarantee
    it lacked. Cost: simultaneous retries may each compute once before one
    wins the insert; the loser reads the winner's row, so answers stay equal.
    """
    hit = get(key)
    if hit is not None:
        return hit, True

    payload = compute()
    if _store(key, payload):
        return payload, False

    winner = get(key)
    if winner is None:  # pragma: no cover
        raise RuntimeError(f"idempotency row {key!r} vanished mid-race")
    return winner, True
