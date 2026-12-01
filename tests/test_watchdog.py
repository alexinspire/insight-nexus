"""Tests for deploy/watchdog/watchdog.py.

The DB query and the HTTP ping are the two side-effect seams. Every decision
test monkeypatches them, so it needs neither Postgres nor healthchecks.io. One
extra test runs the real SQL against the local Postgres/CI service: the mocked
tests cannot catch a SQL syntax error, and a broken query means no ping.
"""
from __future__ import annotations

import importlib.util
import os
import sys
import uuid
from pathlib import Path
from types import ModuleType

import pytest

WATCHDOG_PATH = (
    Path(__file__).resolve().parents[1] / "deploy" / "watchdog" / "watchdog.py"
)

ENV = {
    "POSTGRES_DSN": "postgresql://unused@127.0.0.1:5432/unused",
    "HEALTHCHECK_URL": "https://example.invalid/hc-ping",
}


def _load_watchdog() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "insight_nexus_watchdog", WATCHDOG_PATH
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


watchdog = _load_watchdog()


def _capture_pings(monkeypatch) -> list[str]:
    calls: list[str] = []

    def fake_ping(url: str) -> None:
        calls.append(url)

    monkeypatch.setattr(watchdog, "ping_url", fake_ping)
    return calls


def _freshness(heartbeat_s, switch_s):
    def fake_query(dsn: str):
        assert dsn == ENV["POSTGRES_DSN"]
        return watchdog.Freshness(heartbeat_s, switch_s)

    return fake_query


def test_fresh_markers_send_one_ping(monkeypatch):
    calls = _capture_pings(monkeypatch)
    monkeypatch.setattr(watchdog, "query_freshness", _freshness(60.0, 60.0))

    assert watchdog.run(dict(ENV)) == 0
    assert calls == [ENV["HEALTHCHECK_URL"]]


def test_stale_heartbeat_withholds_ping(monkeypatch):
    calls = _capture_pings(monkeypatch)
    # 31 minutes: one minute past the 30-minute limit.
    monkeypatch.setattr(
        watchdog, "query_freshness", _freshness(31 * 60.0, 60.0)
    )

    assert watchdog.run(dict(ENV)) == 0
    assert calls == []


def test_stale_switch_alive_withholds_ping(monkeypatch):
    calls = _capture_pings(monkeypatch)
    # 121 minutes: one minute past the 2-hour limit.
    monkeypatch.setattr(
        watchdog, "query_freshness", _freshness(60.0, 121 * 60.0)
    )

    assert watchdog.run(dict(ENV)) == 0
    assert calls == []


def test_database_error_withholds_ping(monkeypatch):
    calls = _capture_pings(monkeypatch)

    def failing_query(dsn: str):
        raise RuntimeError("connection refused")

    monkeypatch.setattr(watchdog, "query_freshness", failing_query)

    assert watchdog.run(dict(ENV)) == 0
    assert calls == []


def test_missing_marker_withholds_ping(monkeypatch):
    calls = _capture_pings(monkeypatch)
    monkeypatch.setattr(watchdog, "query_freshness", _freshness(None, 60.0))

    assert watchdog.run(dict(ENV)) == 0
    assert calls == []


def test_age_exactly_at_limit_still_pings(monkeypatch):
    calls = _capture_pings(monkeypatch)
    monkeypatch.setattr(
        watchdog, "query_freshness", _freshness(30 * 60.0, 120 * 60.0)
    )

    assert watchdog.run(dict(ENV)) == 0
    assert calls == [ENV["HEALTHCHECK_URL"]]


def test_missing_healthcheck_url_withholds_ping(monkeypatch):
    calls = _capture_pings(monkeypatch)
    monkeypatch.setattr(watchdog, "query_freshness", _freshness(60.0, 60.0))
    env = dict(ENV)
    del env["HEALTHCHECK_URL"]

    assert watchdog.run(env) == 0
    assert calls == []


def test_ping_failure_is_not_an_exception(monkeypatch):
    def failing_ping(url: str) -> None:
        raise OSError("network is down")

    monkeypatch.setattr(watchdog, "query_freshness", _freshness(60.0, 60.0))
    monkeypatch.setattr(watchdog, "ping_url", failing_ping)

    assert watchdog.run(dict(ENV)) == 0


def test_dry_run_never_pings(monkeypatch):
    calls = _capture_pings(monkeypatch)
    monkeypatch.setattr(watchdog, "query_freshness", _freshness(60.0, 60.0))

    assert watchdog.run(dict(ENV), dry_run=True) == 0
    assert calls == []


def test_query_freshness_against_postgres():
    """Exercise the real aggregate SQL, which the mocked tests cannot see.

    The green gate always provides POSTGRES_DSN (local .env or the CI postgres
    service). CI does not create run_ledger, so create it there; on a dev
    machine it already exists and only two marker rows are written. Everything
    is cleaned up, including the table on CI.
    """
    dsn = os.environ.get("POSTGRES_DSN", "").strip()
    if not dsn:
        pytest.fail(
            "POSTGRES_DSN is required here, same as the other DB tests. "
            "Local: `set -a; . ./.env; set +a`. CI: the postgres service.",
            pytrace=False,
        )

    import psycopg

    run_ids = (
        f"heartbeat:test-{uuid.uuid4()}",
        f"switch_alive:test-{uuid.uuid4()}",
    )
    with psycopg.connect(dsn, autocommit=True) as conn:
        existed = (
            conn.execute("SELECT to_regclass('public.run_ledger')").fetchone()[0]
            is not None
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS public.run_ledger (
              id bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
              run_id text,
              route text,
              latency_ms integer,
              status text,
              created_at timestamptz NOT NULL DEFAULT now()
            )
            """
        )
        try:
            conn.execute(
                "INSERT INTO public.run_ledger (run_id) VALUES (%s), (%s)",
                run_ids,
            )
            freshness = watchdog.query_freshness(dsn)
            assert freshness.heartbeat_age_s is not None
            assert freshness.switch_alive_age_s is not None
            # Just inserted, so both are seconds old, not the 30-min/2-h limits.
            assert 0 <= freshness.heartbeat_age_s < 60
            assert 0 <= freshness.switch_alive_age_s < 60
        finally:
            conn.execute(
                "DELETE FROM public.run_ledger WHERE run_id = ANY(%s)",
                (list(run_ids),),
            )
            if not existed:
                conn.execute("DROP TABLE public.run_ledger")
