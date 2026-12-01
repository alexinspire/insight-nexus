#!/usr/bin/env python3
"""External check-in for the insight-nexus dead-man's switch.

Runs from a systemd *user* timer on the laptop. It is deliberately a separate OS
process from n8n: if n8n's scheduler dies, this timer still wakes up, sees the
run_ledger rows go stale, and withholds the healthchecks.io ping. The missing
ping is the alarm.

Two assertions, both against the database clock (not the laptop clock):

  * the newest run_ledger row with run_id = 'heartbeat:<ms>' is at most 30 min old
  * the newest run_ledger row with run_id = 'switch_alive:<ms>' is at most 2 h old

Ping only when both pass. Exit 0 in every case: the healthchecks.io check is on
the pings, not on this process's exit status. A crash that exits non-zero shows
up in `systemctl --user status`, but it would not alert anyone at 3am; a with-
held ping would.

The query function is the test seam: tests monkeypatch `query_freshness` (and
`ping_url`) rather than needing a database or the network.
"""
from __future__ import annotations

import argparse
import logging
import math
import os
import sys
import urllib.parse
import urllib.request
from dataclasses import dataclass

log = logging.getLogger("insight-nexus-watchdog")

# `starts_with` avoids LIKE's `_` wildcard, so 'switch_alive:%' cannot match an
# unrelated run_id such as 'switchXalive:...'.
# FILTER attaches to max(), not to the surrounding subtraction. NULL when no
# matching row exists; the aggregate still returns exactly one row.
SQL = """
SELECT
  extract(epoch FROM (
    now() - max(created_at) FILTER (WHERE starts_with(run_id, 'heartbeat:'))
  )) AS heartbeat_age_s,
  extract(epoch FROM (
    now() - max(created_at) FILTER (WHERE starts_with(run_id, 'switch_alive:'))
  )) AS switch_alive_age_s
FROM run_ledger
WHERE starts_with(run_id, 'heartbeat:')
   OR starts_with(run_id, 'switch_alive:');
"""

DEFAULT_HEARTBEAT_MAX_MIN = 30.0
DEFAULT_SWITCH_ALIVE_MAX_MIN = 120.0


@dataclass(frozen=True)
class Freshness:
    """Age in seconds of the newest marker, or None when there is no marker."""

    heartbeat_age_s: float | None
    switch_alive_age_s: float | None


@dataclass(frozen=True)
class Verdict:
    ok: bool
    reasons: tuple[str, ...]


def query_freshness(dsn: str) -> Freshness:
    """Read both marker ages in one round trip. Raises on DB/connection error."""
    # Imported here so importing this module in a unit test does not require the
    # Postgres driver to be installed.
    import psycopg

    with psycopg.connect(dsn, connect_timeout=10) as conn, conn.cursor() as cur:
        cur.execute(SQL)
        row = cur.fetchone()
    if row is None:
        return Freshness(None, None)
    heartbeat = None if row[0] is None else float(row[0])
    switch = None if row[1] is None else float(row[1])
    return Freshness(heartbeat, switch)


def evaluate(
    freshness: Freshness,
    heartbeat_max_s: float,
    switch_max_s: float,
) -> Verdict:
    """Apply both freshness assertions. Equality at the limit still counts as fresh."""
    checks = (
        ("heartbeat", freshness.heartbeat_age_s, heartbeat_max_s),
        ("switch_alive", freshness.switch_alive_age_s, switch_max_s),
    )
    reasons: list[str] = []
    for name, age_s, limit_s in checks:
        if age_s is None:
            reasons.append(f"no {name}:* row in run_ledger")
        elif age_s > limit_s:
            reasons.append(
                f"{name} is {age_s / 60:.1f} min old "
                f"(limit {limit_s / 60:.0f} min)"
            )
    return Verdict(ok=not reasons, reasons=tuple(reasons))


def ping_url(url: str) -> None:
    """GET the healthchecks.io ping URL. Raises on network error or non-2xx."""
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "insight-nexus-watchdog/1"},
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        response.read(1)
        status = getattr(response, "status", 200)
    if not 200 <= int(status) < 300:
        raise RuntimeError(f"healthcheck returned HTTP {status}")


def _env_minutes(env: dict[str, str], name: str, default: float) -> float:
    raw = env.get(name, "").strip()
    if raw == "":
        return default * 60.0
    value = float(raw)
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be a positive number of minutes")
    return value * 60.0


def _is_http_url(url: str) -> bool:
    parsed = urllib.parse.urlparse(url)
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def _format_ages(freshness: Freshness) -> str:
    def fmt(age_s: float | None) -> str:
        return "never" if age_s is None else f"{age_s / 60:.1f}m"

    return (
        f"heartbeat_age={fmt(freshness.heartbeat_age_s)} "
        f"switch_alive_age={fmt(freshness.switch_alive_age_s)}"
    )


def run(
    env: dict[str, str] | None = None,
    *,
    query=None,
    ping=None,
    dry_run: bool = False,
) -> int:
    """One watchdog pass. Always returns 0; the check is on pings, not exit codes."""
    env = os.environ if env is None else env
    # Resolve at call time, not in the signature, so tests can monkeypatch the
    # module-level functions.
    query = query_freshness if query is None else query
    ping = ping_url if ping is None else ping

    try:
        heartbeat_max_s = _env_minutes(
            env, "HEARTBEAT_MAX_AGE_MIN", DEFAULT_HEARTBEAT_MAX_MIN
        )
        switch_max_s = _env_minutes(
            env, "SWITCH_ALIVE_MAX_AGE_MIN", DEFAULT_SWITCH_ALIVE_MAX_MIN
        )
    except ValueError as exc:
        log.error("config error: %s; withholding ping", exc)
        return 0

    dsn = env.get("POSTGRES_DSN", "").strip()
    url = env.get("HEALTHCHECK_URL", "").strip()

    if not dsn:
        log.error("POSTGRES_DSN is empty; withholding ping")
        return 0
    if not dry_run and not url:
        log.error("HEALTHCHECK_URL is empty; withholding ping")
        return 0
    if not dry_run and not _is_http_url(url):
        log.error("HEALTHCHECK_URL is not an http(s) URL; withholding ping")
        return 0

    try:
        freshness = query(dsn)
    except Exception as exc:  # noqa: BLE001 - any DB failure must withhold the ping
        log.error("database query failed (%s); withholding ping", exc)
        return 0

    verdict = evaluate(freshness, heartbeat_max_s, switch_max_s)
    ages = _format_ages(freshness)

    if not verdict.ok:
        log.warning("withholding ping: %s [%s]", "; ".join(verdict.reasons), ages)
        return 0

    log.info("fresh [%s]", ages)
    if dry_run:
        log.info("dry run: not pinging")
        return 0

    try:
        ping(url)
    except Exception as exc:  # noqa: BLE001 - a failed ping is already the alarm
        log.error("healthcheck ping failed (%s); the check will go late", exc)
        return 0

    log.info("ping sent")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Assert insight-nexus liveness and ping healthchecks.io."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="query and log the verdict, but never send a ping",
    )
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        stream=sys.stderr,
    )
    try:
        return run(dry_run=args.dry_run)
    except Exception:  # last resort: a crash must not become a non-zero exit
        log.exception("watchdog crashed; withholding ping")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
