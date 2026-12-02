#!/usr/bin/env python3
"""Read-only 48-hour observation check for the insight-nexus VPS runtime.

The runtime moved from the laptop to the VPS. The laptop stays up as the
rollback target until a 48-hour observation window closes; at the end of the
window a human has to show that the VPS behaved. This script is the scriptable
half of that proof, and it is deliberately read-only:

  * it opens Postgres with ``default_transaction_read_only=on`` so the *server*
    rejects a write (not merely this file's discipline), and
  * every statement below is a read: SELECT only, with no data-modifying verb
    anywhere in the file, so pasting it into psql cannot change a row.

What it cannot check is healthchecks.io. "Up" is out-of-band: there is no API
key in the environment, so the runbook (docs/vps-observation.md) tells a human
to read the check's Log tab. The summary line always says so, so a passing
script run is never mistaken for a passing observation.

The threshold constants carry the justification for their numbers. The
decision logic is pure -- ``evaluate_cadence`` and ``evaluate_run_failures``
take plain values -- so tests/test_verify_observation.py needs neither a
database nor POSTGRES_DSN. The DB fetch is the single side-effect seam and is
injectable.

Exit status is 0 only when every script-checkable criterion passes.
"""
from __future__ import annotations

import argparse
import itertools
import json
import os
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

# --- Thresholds -------------------------------------------------------------
#
# The heartbeat workflow fires every 15 minutes. Over 48 h that is
# 48 * 60 / 15 = 192 beats.
WINDOW = timedelta(hours=48)
HEARTBEAT_INTERVAL = timedelta(minutes=15)
EXPECTED_HEARTBEATS = int(WINDOW / HEARTBEAT_INTERVAL)  # 192

# 180 of 192 allows 12 missing beats, i.e. 3 h of downtime (~6.25%). That is
# enough for a restart, a publish, or one VPS maintenance window, and it is
# clearly not enough for a heartbeat that merely runs at the wrong cadence.
# A count alone cannot say *where* the hole was, which is why the gap check
# below exists; this one is the coarse "was it running at all" gate.
MIN_HEARTBEATS = 180

# 15-minute cadence: one missed beat makes a 30-minute gap. +5 minutes of
# tolerance covers n8n scheduling jitter and DB clock rounding. Two consecutive
# misses (45 minutes) FAIL, which is the smallest hole a manual check would
# have called an outage.
MAX_GAP_S = 35 * 60.0

# The newest beat must be within one interval + 5 minutes of --until. Without
# this a heartbeat that stopped 3 h before the window closed can still show a
# passing 48 h count if an earlier outage left the count above 180.
MAX_NEWEST_AGE_S = 20 * 60.0

# The baseline row count recorded before the window opened is exactly 1. Any
# additional row means the error workflow fired during the window, which is the
# one signal that the migration did not "just work".
EXPECTED_RUN_FAILURES = 1

# A full root filesystem stops Postgres (WAL cannot be written) and then n8n.
# 2 GiB is several days of headroom at the observed ledger growth rate: enough
# to notice and act, low enough not to fail a healthy small VPS.
MIN_DISK_FREE_BYTES = 2 * 1024**3

# --- SQL --------------------------------------------------------------------
#
# starts_with() avoids LIKE's "_" wildcard, matching deploy/watchdog/watchdog.py
# so 'heartbeat:%' cannot also match an unrelated run_id.
HEARTBEAT_SQL = """
SELECT created_at
FROM public.run_ledger
WHERE starts_with(run_id, 'heartbeat:')
  AND created_at >= %s
  AND created_at <= %s
ORDER BY created_at
"""

FAILURE_COUNT_SQL = "SELECT count(*) FROM public.run_failures"

# Only columns present in migrations/0001_init.sql *and* in the observed VPS
# shape. The tool reports every row when the count is off so the operator can
# tell the baseline row from the new one by eye.
FAILURE_ROWS_SQL = """
SELECT id, created_at, run_id
FROM public.run_failures
ORDER BY id
"""

OUT_OF_BAND = (
    "healthchecks.io Up cannot be checked here (no API key in the environment).",
    "Open the check the VPS heartbeat pings -> Log tab -> confirm no Down event",
    "between --since and --until, and that the check is Up now.",
)


@dataclass(frozen=True)
class Check:
    """One PASS/FAIL line. ``notes`` are extra indented diagnostic lines."""

    name: str
    ok: bool
    detail: str
    notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class FailureRow:
    id: int
    created_at: datetime | None
    run_id: str | None


@dataclass(frozen=True)
class HeartbeatStats:
    """What the heartbeat rows say; None fields mean "nothing to measure"."""

    count: int
    max_gap_s: float | None
    max_gap_end: datetime | None
    newest_age_s: float | None
    newest_at: datetime | None


@dataclass(frozen=True)
class CadenceReport:
    stats: HeartbeatStats
    checks: tuple[Check, ...]

    @property
    def ok(self) -> bool:
        return all(check.ok for check in self.checks)


@dataclass(frozen=True)
class Observation:
    """Everything the DB contributes, already reduced to plain values."""

    heartbeat_times: tuple[datetime, ...]
    failure_count: int
    failure_rows: tuple[FailureRow, ...] = ()


@dataclass(frozen=True)
class Report:
    since: datetime
    until: datetime
    cadence: CadenceReport
    failure_check: Check
    observation: Observation
    disk_check: Check | None = None
    disk_output: tuple[str, ...] = ()

    @property
    def checks(self) -> tuple[Check, ...]:
        checks = list(self.cadence.checks)
        checks.append(self.failure_check)
        if self.disk_check is not None:
            checks.append(self.disk_check)
        return tuple(checks)

    @property
    def ok(self) -> bool:
        return all(check.ok for check in self.checks)


# --- Pure logic -------------------------------------------------------------


def _as_aware(value: datetime) -> datetime:
    """psycopg returns aware datetimes for timestamptz; tests may pass naive."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def cadence_stats(
    timestamps: Sequence[datetime],
    *,
    until: datetime,
) -> HeartbeatStats:
    """Count, largest gap, and age of the newest beat. Safe on empty input."""
    until = _as_aware(until)
    ordered = sorted(_as_aware(stamp) for stamp in timestamps)
    if not ordered:
        return HeartbeatStats(0, None, None, None, None)

    max_gap_s: float | None = None
    max_gap_end: datetime | None = None
    for previous, current in itertools.pairwise(ordered):
        gap_s = (current - previous).total_seconds()
        if max_gap_s is None or gap_s > max_gap_s:
            max_gap_s = gap_s
            max_gap_end = current

    newest = ordered[-1]
    return HeartbeatStats(
        count=len(ordered),
        max_gap_s=max_gap_s,
        max_gap_end=max_gap_end,
        newest_age_s=(until - newest).total_seconds(),
        newest_at=newest,
    )


def evaluate_cadence(
    timestamps: Sequence[datetime],
    *,
    until: datetime,
) -> CadenceReport:
    """Apply the three heartbeat thresholds. No I/O, no division by zero."""
    stats = cadence_stats(timestamps, until=until)

    count_check = Check(
        "heartbeat count",
        stats.count >= MIN_HEARTBEATS,
        f"{stats.count} beats in window "
        f"(expected ~{EXPECTED_HEARTBEATS}, minimum {MIN_HEARTBEATS})",
    )
    checks = [count_check]

    if stats.count == 0:
        # Fail loudly and specifically: an empty window is not "0 gaps".
        checks.append(
            Check("heartbeat max gap", False, "no heartbeat rows in window")
        )
        checks.append(
            Check("heartbeat freshness", False, "no heartbeat rows in window")
        )
        return CadenceReport(stats, tuple(checks))

    if stats.max_gap_s is None:
        # Exactly one row: the cadence cannot be verified at all.
        checks.append(
            Check(
                "heartbeat max gap",
                False,
                "only one heartbeat in window; gap cannot be measured",
            )
        )
    else:
        gap_end = stats.max_gap_end
        assert gap_end is not None  # implied by max_gap_s is not None
        checks.append(
            Check(
                "heartbeat max gap",
                stats.max_gap_s <= MAX_GAP_S,
                f"{stats.max_gap_s / 60:.1f} min "
                f"(limit {MAX_GAP_S / 60:.0f} min), "
                f"ending {gap_end.isoformat()}",
            )
        )

    age_s = stats.newest_age_s
    assert age_s is not None  # count > 0
    fresh = age_s <= MAX_NEWEST_AGE_S
    notes = () if fresh else (f"newest beat is {_iso(stats.newest_at)}",)
    checks.append(
        Check(
            "heartbeat freshness",
            fresh,
            f"newest beat {age_s / 60:.1f} min before --until "
            f"(limit {MAX_NEWEST_AGE_S / 60:.0f} min)",
            notes,
        )
    )
    return CadenceReport(stats, tuple(checks))


def evaluate_run_failures(
    count: int,
    rows: Sequence[FailureRow] = (),
) -> Check:
    """Exactly one baseline row. Any other count lists every row."""
    ok = count == EXPECTED_RUN_FAILURES
    detail = f"count {count} (expected exactly {EXPECTED_RUN_FAILURES})"
    notes: tuple[str, ...] = ()
    if not ok:
        detail += "; the error workflow fired, or a row was removed"
        notes = tuple(
            f"row id={row.id} created_at={_iso(row.created_at)} "
            f"run_id={row.run_id}"
            for row in rows
        )
        if not notes:
            notes = ("row details unavailable; query run_failures by hand",)
    return Check("run_failures", ok, detail, notes)


def _iso(value: datetime | None) -> str:
    return "unknown" if value is None else value.isoformat()


# --- Disk probe (optional, host-local, read-only) ---------------------------


def parse_df_available_bytes(text: str) -> int | None:
    """Available bytes from ``df -P -k`` output, or None if unparseable."""
    lines = [line for line in text.splitlines() if line.strip()]
    if len(lines) < 2:
        return None
    fields = lines[-1].split()
    if len(fields) < 4:
        return None
    try:
        return int(fields[3]) * 1024
    except ValueError:
        return None


def _run_command(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def _merged_output(result: subprocess.CompletedProcess[str]) -> str:
    text = (result.stdout or "") + (result.stderr or "")
    return text.strip() or "<no output>"


def check_disk(
    run: Callable[[list[str]], subprocess.CompletedProcess[str]] | None = None,
) -> tuple[tuple[str, ...], Check]:
    """Print ``df -h /`` and ``docker system df``; score free space on /.

    ``df -h /`` is what the runbook asks for (human-readable, goes into the
    record). ``df -P -k /`` is the POSIX form of the same number, parsed so the
    threshold is arithmetic rather than string-matching "12G". Nothing is
    deleted or pruned; ``docker system df`` is informational and a failure
    there (no docker, no permission) does not fail the check.
    """
    runner = _run_command if run is None else run
    lines: list[str] = []

    lines.append("$ df -h /")
    lines.append(_merged_output(runner(["df", "-h", "/"])))

    posix = runner(["df", "-P", "-k", "/"])
    free_bytes = parse_df_available_bytes(_merged_output(posix))

    lines.append("$ docker system df")
    lines.append(_merged_output(runner(["docker", "system", "df"])))

    if free_bytes is None:
        return (
            tuple(lines),
            Check("disk free", False, "could not parse `df` output; check by hand"),
        )
    ok = free_bytes >= MIN_DISK_FREE_BYTES
    return (
        tuple(lines),
        Check(
            "disk free",
            ok,
            f"{free_bytes / 1024**3:.1f} GiB free on / "
            f"(minimum {MIN_DISK_FREE_BYTES / 1024**3:.0f} GiB)",
        ),
    )


# --- DB seam ----------------------------------------------------------------


def fetch_observation(
    dsn: str,
    since: datetime,
    until: datetime,
) -> Observation:
    """Read the heartbeat window and the failure count. Raises on DB error.

    psycopg is imported here so importing this module (as the unit tests do)
    does not require the driver. ``default_transaction_read_only=on`` makes the
    server, not this process, the enforcer of "never write".
    """
    import psycopg

    with psycopg.connect(
        dsn,
        connect_timeout=10,
        options="-c default_transaction_read_only=on",
    ) as conn, conn.cursor() as cur:
        cur.execute(HEARTBEAT_SQL, (since, until))
        times = tuple(row[0] for row in cur.fetchall())

        cur.execute(FAILURE_COUNT_SQL)
        row = cur.fetchone()
        failure_count = 0 if row is None else int(row[0])

        rows: tuple[FailureRow, ...] = ()
        if failure_count != EXPECTED_RUN_FAILURES:
            cur.execute(FAILURE_ROWS_SQL)
            rows = tuple(
                FailureRow(id=int(r[0]), created_at=r[1], run_id=r[2])
                for r in cur.fetchall()
            )

    return Observation(
        heartbeat_times=times,
        failure_count=failure_count,
        failure_rows=rows,
    )


Fetcher = Callable[[str, datetime, datetime], Observation]


def verify(
    since: datetime,
    until: datetime,
    *,
    dsn: str = "",
    fetch: Fetcher | None = None,
    disk: bool = False,
    run: Callable[[list[str]], subprocess.CompletedProcess[str]] | None = None,
) -> Report:
    """Run every check once. Pure except for the injected fetch/disk seams."""
    fetch = fetch_observation if fetch is None else fetch
    observation = fetch(dsn, since, until)

    disk_output: tuple[str, ...] = ()
    disk_check: Check | None = None
    if disk:
        disk_output, disk_check = check_disk(run)

    return Report(
        since=_as_aware(since),
        until=_as_aware(until),
        cadence=evaluate_cadence(observation.heartbeat_times, until=until),
        failure_check=evaluate_run_failures(
            observation.failure_count, observation.failure_rows
        ),
        observation=observation,
        disk_check=disk_check,
        disk_output=disk_output,
    )


# --- Output -----------------------------------------------------------------


def report_as_dict(report: Report) -> dict[str, Any]:
    """Machine-readable form for ``--json``; datetimes become ISO 8601."""
    stats = report.cadence.stats
    return {
        "ok": report.ok,
        "window": {
            "since": report.since.isoformat(),
            "until": report.until.isoformat(),
            "hours": round(
                (report.until - report.since).total_seconds() / 3600.0, 2
            ),
        },
        "heartbeats": {
            "count": stats.count,
            "expected": EXPECTED_HEARTBEATS,
            "minimum": MIN_HEARTBEATS,
            "max_gap_s": stats.max_gap_s,
            "max_gap_end": _optional_iso(stats.max_gap_end),
            "newest_age_s": stats.newest_age_s,
            "newest_at": _optional_iso(stats.newest_at),
        },
        "run_failures": {
            "count": report.observation.failure_count,
            "expected": EXPECTED_RUN_FAILURES,
            "rows": [
                {
                    "id": row.id,
                    "created_at": _optional_iso(row.created_at),
                    "run_id": row.run_id,
                }
                for row in report.observation.failure_rows
            ],
        },
        "disk": (
            None
            if report.disk_check is None
            else {
                "ok": report.disk_check.ok,
                "detail": report.disk_check.detail,
                "output": list(report.disk_output),
            }
        ),
        "checks": [
            {
                "name": check.name,
                "ok": check.ok,
                "detail": check.detail,
                "notes": list(check.notes),
            }
            for check in report.checks
        ],
        "out_of_band": list(OUT_OF_BAND),
    }


def _optional_iso(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()


def format_report(report: Report) -> str:
    """Human report: PASS/FAIL per check, then the manual line and summary."""
    stats = report.cadence.stats
    hours = (report.until - report.since).total_seconds() / 3600.0
    lines = [
        "=== insight-nexus VPS observation verification ===",
        (
            f"window    : {report.since.isoformat()} .. "
            f"{report.until.isoformat()} ({hours:.1f} h)"
        ),
        f"heartbeats: {stats.count} in window (expected ~{EXPECTED_HEARTBEATS})",
    ]
    if stats.max_gap_s is not None:
        lines.append(
            f"max gap   : {stats.max_gap_s / 60:.1f} min, "
            f"ending {_iso(stats.max_gap_end)}"
        )
    if stats.newest_age_s is not None:
        lines.append(f"newest    : {stats.newest_age_s / 60:.1f} min before --until")
    lines.append("")

    if report.disk_output:
        lines.append("--- disk probe (read-only) ---")
        lines.extend(report.disk_output)
        lines.append("")

    for check in report.checks:
        status = "PASS" if check.ok else "FAIL"
        lines.append(f"[{status}] {check.name:<20} {check.detail}")
        for note in check.notes:
            lines.append(f"       {'':<20} {note}")

    lines.append("")
    lines.append("MANUAL  healthchecks.io Up is out of band (no API key here):")
    for note in OUT_OF_BAND:
        lines.append(f"        {note}")

    passed = sum(1 for check in report.checks if check.ok)
    total = len(report.checks)
    if report.ok:
        lines.append("")
        lines.append(
            f"SUMMARY: PASS - {passed}/{total} script-checkable checks passed. "
            "The window is not verified until the healthchecks.io line above "
            "is recorded by a human."
        )
    else:
        lines.append("")
        lines.append(
            f"SUMMARY: FAIL - {passed}/{total} script-checkable checks passed. "
            "Do not decommission the laptop until this is PASS and the "
            "healthchecks.io line is recorded."
        )
    return "\n".join(lines)


# --- CLI --------------------------------------------------------------------


def parse_timestamp(raw: str) -> datetime:
    """ISO 8601 with an explicit offset. Naive input is rejected on purpose.

    The recorded start is stated in +08 wall-clock and the S.6 note in UTC; a
    silently-assumed zone would move the window by hours. Requiring an offset
    makes the operator write down which one they meant.
    """
    text = raw.strip()
    if text[-1:] in {"Z", "z"}:
        text = text[:-1] + "+00:00"
    try:
        value = datetime.fromisoformat(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"not an ISO 8601 timestamp: {raw!r} ({exc})"
        ) from exc
    if value.tzinfo is None:
        raise argparse.ArgumentTypeError(
            f"timestamp needs a UTC offset, e.g. 2026-12-03T00:00:00+08:00 "
            f"or 2026-12-02T16:00:00Z: {raw!r}"
        )
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Read-only 48-hour observation verification for the VPS runtime. "
            "Reads POSTGRES_DSN from the environment (the same value "
            "agent-service uses); run it on the VPS. Writes nothing."
        ),
        epilog=(
            "Exit 0 only when every script-checkable criterion passes. "
            "healthchecks.io Up is manual; see docs/vps-observation.md."
        ),
    )
    parser.add_argument(
        "--since",
        type=parse_timestamp,
        default=None,
        help=(
            "window start, ISO 8601 with offset "
            "(default: --until minus 48 h)"
        ),
    )
    parser.add_argument(
        "--until",
        type=parse_timestamp,
        default=None,
        help="window end, ISO 8601 with offset (default: now UTC)",
    )
    parser.add_argument(
        "--disk",
        action="store_true",
        help="also run df -h / and docker system df on this host",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="print one JSON document instead of the human report",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    until = args.until or datetime.now(UTC)
    since = args.since or (until - WINDOW)
    if since >= until:
        print(
            f"FAIL: --since ({since.isoformat()}) must be before "
            f"--until ({until.isoformat()})",
            file=sys.stderr,
        )
        return 1

    dsn = os.environ.get("POSTGRES_DSN", "").strip()
    if not dsn:
        message = "POSTGRES_DSN is not set; run on the VPS with the service env"
        if args.json:
            print(
                json.dumps({"ok": False, "error": message}, indent=2),
            )
        else:
            print(f"FAIL: {message}", file=sys.stderr)
        return 1

    try:
        report = verify(since, until, dsn=dsn, disk=args.disk)
    except Exception as exc:  # noqa: BLE001 - a DB error is a FAIL, not a crash
        message = f"{type(exc).__name__}: {exc}"
        if args.json:
            print(json.dumps({"ok": False, "error": message}, indent=2))
        else:
            print(f"FAIL: could not read the database: {message}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(report_as_dict(report), indent=2))
    else:
        print(format_report(report))
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
