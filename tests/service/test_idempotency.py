from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest

from service import idempotency


def _payload(route: str = "code", run_id: str = "r") -> dict:
    return {"route": route, "latency_ms": 5, "run_id": run_id}


def test_dsn_missing_raises(monkeypatch):
    monkeypatch.delenv("POSTGRES_DSN", raising=False)
    with pytest.raises(RuntimeError, match="POSTGRES_DSN is not set"):
        idempotency._dsn()


def test_get_missing_returns_none():
    assert idempotency.get("absent:1") is None


def test_roundtrip_via_store_and_get():
    idempotency._store("k:1", _payload())
    assert idempotency.get("k:1") == _payload()


def test_get_or_create_miss_stores_and_returns_fresh():
    calls = []

    def compute():
        calls.append(1)
        return _payload()

    payload, cached = idempotency.get_or_create("m:1", compute)
    assert cached is False
    assert payload == _payload()
    assert len(calls) == 1


def test_get_or_create_hit_does_not_compute():
    idempotency._store("h:1", _payload(route="strategy"))
    calls = []

    def compute():
        calls.append(1)
        return _payload(route="code")

    payload, cached = idempotency.get_or_create("h:1", compute)
    assert cached is True
    assert payload["route"] == "strategy"
    assert calls == []


def test_expired_row_is_ignored_and_overwritten(dsn):
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO run_idempotency (idempotency_key, response, created_at) "
            "VALUES ('old:1', %s::jsonb, now() - interval '25 hours')",
            ('{"route": "strategy", "latency_ms": 1, "run_id": "old"}',),
        )

    assert idempotency.get("old:1") is None

    calls = []

    def compute():
        calls.append(1)
        return _payload(route="code", run_id="old")

    payload, cached = idempotency.get_or_create("old:1", compute)
    assert cached is False
    assert payload["route"] == "code"
    assert len(calls) == 1

    with psycopg.connect(dsn, autocommit=True) as conn:
        n = conn.execute(
            "SELECT count(*) FROM run_idempotency WHERE idempotency_key = 'old:1'"
        ).fetchone()[0]
    assert n == 1  # overwritten in place, not duplicated


def test_concurrent_same_key_yields_one_fresh_answer():
    barrier = threading.Barrier(2)

    def compute():
        barrier.wait(timeout=5)
        return _payload(run_id="race")

    with ThreadPoolExecutor(max_workers=2) as ex:
        f1 = ex.submit(idempotency.get_or_create, "race:1", compute)
        f2 = ex.submit(idempotency.get_or_create, "race:1", compute)
        r1, r2 = f1.result(timeout=10), f2.result(timeout=10)

    assert r1[0] == r2[0]
    assert sum(1 for _, cached in (r1, r2) if not cached) == 1
