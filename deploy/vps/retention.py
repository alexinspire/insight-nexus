#!/usr/bin/env python3
"""Scheduled retention pruner for the insight-nexus VPS Postgres.

The VPS disk is 38 GB and has been filled to 100% once. Three tables grow
without bound because nothing ever removes old rows:

  * run_ledger      -- ~96 heartbeat rows/day plus triage rows.
  * spans           -- several rows per /v1/route call; the largest grower.
  * run_idempotency -- heartbeat keys are unique per run
                       (``heartbeat:<ms>:1``) and the 24 h TTL is enforced on
                       *read* only, so rows are never deleted.
  * run_failures    -- rare, but worth a bounded history.

This pruner deletes rows older than a per-table cutoff. It is the whole
retention policy: one parameterized statement per table, with the cutoff passed
as a value (never built with string formatting).

The planning half (``build_plan`` / ``statements``) is pure and takes an
injectable executor, so tests never need a database. ``execute_statements`` is
the only side-effect seam. In dry-run mode the statements are ``SELECT
count(*)`` and the connection is opened read-only at the *server*, so a dry run
cannot delete a row even if this file is wrong.

Exit status: 0 on success, 1 on a database error, 2 when the configuration
(e.g. POSTGRES_DSN) is missing or invalid.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

# --- Windows ----------------------------------------------------------------
#
# The defaults are the policy, and the reason for each number:
#
# ledger 30 d: ~96 heartbeat rows/day, so ~3k rows/month -- cheap to keep, and
#   a month covers "when did the switch last change behaviour?" debugging.
# spans 14 d: many rows per route call. Two weeks is plenty to inspect a recent
#   trace and it is the window that actually bounds the disk.
# idempotency 7 d: the service only honours a key for 24 h, so a 7-day delete
#   window can never remove an entry that is still live, while still reclaiming
#   the heartbeat keys that are unique per run and never reused.
# failures 90 d: rare; keep a quarter for incident history.
DEFAULT_LEDGER_DAYS = 30
DEFAULT_SPANS_DAYS = 14
DEFAULT_IDEMPOTENCY_DAYS = 7
DEFAULT_FAILURES_DAYS = 90

# The only tables this program may ever write to. A table name that is not in
# this tuple cannot reach a statement: ``TablePlan`` refuses to exist.
#
# public.app_config is configuration, not telemetry: it is deliberately absent
# here and is NEVER pruned. No DELETE or UPDATE in this file names it.
PRUNABLE_TABLES = (
    "run_ledger",
    "spans",
    "run_idempotency",
    "run_failures",
)


# --- Pure planning ----------------------------------------------------------


def _as_utc(value: datetime) -> datetime:
    """psycopg returns aware datetimes; tests may pass naive. Never shift one."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def compute_cutoff(now: datetime, days: int) -> datetime:
    """The instant before which rows are removed: ``now - days``."""
    if days < 1:
        raise ValueError(f"retention window must be at least 1 day, got {days!r}")
    return _as_utc(now) - timedelta(days=days)


@dataclass(frozen=True)
class TablePlan:
    """One table, its window in days, and the cutoff that window implies."""

    table: str
    days: int
    cutoff: datetime

    def __post_init__(self) -> None:
        # Both guards are cheap and make a bug loud before any SQL is built.
        if self.table not in PRUNABLE_TABLES:
            raise ValueError(f"refusing to prune unknown table {self.table!r}")
        if self.days < 1:
            raise ValueError(
                f"refusing a {self.days!r}-day window for {self.table}"
            )

    @property
    def qualified(self) -> str:
        return f"public.{self.table}"


@dataclass(frozen=True)
class Plan:
    """Everything that is decided before touching a database."""

    now: datetime
    tables: tuple[TablePlan, ...]


@dataclass(frozen=True)
class Statement:
    """One parameterized statement and the values it binds."""

    table: str
    sql: str
    params: tuple[datetime, ...]


def build_plan(
    now: datetime,
    *,
    ledger_days: int = DEFAULT_LEDGER_DAYS,
    spans_days: int = DEFAULT_SPANS_DAYS,
    idempotency_days: int = DEFAULT_IDEMPOTENCY_DAYS,
    failures_days: int = DEFAULT_FAILURES_DAYS,
) -> Plan:
    """Map the four windows onto their tables. Pure; no I/O."""
    windows = (
        ("run_ledger", ledger_days),
        ("spans", spans_days),
        ("run_idempotency", idempotency_days),
        ("run_failures", failures_days),
    )
    now = _as_utc(now)
    return Plan(
        now=now,
        tables=tuple(
            TablePlan(table, days, compute_cutoff(now, days))
            for table, days in windows
        ),
    )


def count_statement(plan: TablePlan) -> Statement:
    """What ``--dry-run`` runs: count the rows the DELETE *would* remove."""
    return Statement(
        table=plan.table,
        sql=f"SELECT count(*) FROM {plan.qualified} WHERE created_at < %s",
        params=(plan.cutoff,),
    )


def delete_statement(plan: TablePlan) -> Statement:
    """The real run: one DELETE per table, cutoff bound as a parameter."""
    return Statement(
        table=plan.table,
        sql=f"DELETE FROM {plan.qualified} WHERE created_at < %s",
        params=(plan.cutoff,),
    )


def statements(plan: Plan, *, dry_run: bool) -> tuple[Statement, ...]:
    """All statements for one run. Dry-run never contains the word DELETE."""
    builder = count_statement if dry_run else delete_statement
    return tuple(builder(table) for table in plan.tables)


# --- DB seam ----------------------------------------------------------------


Executor = Callable[[str, Sequence[Statement], bool], tuple[int, ...]]


def execute_statements(
    dsn: str,
    statements: Sequence[Statement],
    read_only: bool = False,
) -> tuple[int, ...]:
    """Run the statements on one connection; return one count per statement.

    psycopg is imported lazily so importing this module (as the unit tests do)
    needs no driver. ``default_transaction_read_only=on`` is the server-side
    enforcement for dry-run: the database, not this file's discipline, rejects
    a write.
    """
    import psycopg

    options = "-c default_transaction_read_only=on" if read_only else None
    results: list[int] = []
    with (
        psycopg.connect(dsn, connect_timeout=10, options=options) as conn,
        conn.cursor() as cur,
    ):
        for statement in statements:
            cur.execute(statement.sql, statement.params)
            if read_only:
                row = cur.fetchone()
                results.append(0 if row is None else int(row[0]))
            else:
                results.append(int(cur.rowcount))
    return tuple(results)


# --- Applying the plan ------------------------------------------------------


@dataclass(frozen=True)
class TableResult:
    table: str
    days: int
    cutoff: datetime
    rows: int


@dataclass(frozen=True)
class Report:
    plan: Plan
    dry_run: bool
    results: tuple[TableResult, ...]

    @property
    def total(self) -> int:
        return sum(result.rows for result in self.results)


def apply_plan(
    plan: Plan,
    *,
    dsn: str,
    dry_run: bool,
    execute: Executor | None = None,
) -> Report:
    """Execute (or merely count) the plan. Pure except for the executor seam."""
    execute = execute_statements if execute is None else execute
    todo = statements(plan, dry_run=dry_run)
    counts = execute(dsn, todo, dry_run)
    if len(counts) != len(todo):
        raise RuntimeError(
            f"executor returned {len(counts)} counts for {len(todo)} statements"
        )
    return Report(
        plan=plan,
        dry_run=dry_run,
        results=tuple(
            TableResult(t.table, t.days, t.cutoff, count)
            for t, count in zip(plan.tables, counts, strict=True)
        ),
    )


# --- Output -----------------------------------------------------------------


def report_as_dict(report: Report) -> dict[str, Any]:
    return {
        "ok": True,
        "dry_run": report.dry_run,
        "run_at": report.plan.now.isoformat(),
        "tables": [
            {
                "table": result.table,
                "days": result.days,
                "cutoff": result.cutoff.isoformat(),
                "would_delete": result.rows if report.dry_run else None,
                "deleted": None if report.dry_run else result.rows,
            }
            for result in report.results
        ],
        "total": report.total,
    }


def format_report(report: Report) -> str:
    mode = "dry run" if report.dry_run else "live"
    verb = "would delete" if report.dry_run else "deleted"
    lines = [
        f"=== insight-nexus retention pruner ({mode}) ===",
        f"run at: {report.plan.now.isoformat()}",
    ]
    for result in report.results:
        lines.append(
            f"  {result.table:<16} keep {result.days:>3}d  "
            f"cutoff {result.cutoff.isoformat()}  "
            f"{verb} {result.rows} rows"
        )
    lines.append(f"total:  {report.total} rows {verb}")
    if report.dry_run:
        lines.append("dry run: no rows were changed.")
    return "\n".join(lines)


# --- CLI --------------------------------------------------------------------


def positive_days(raw: str) -> int:
    """argparse type: a whole number of days, at least one.

    Zero or negative would put the cutoff at/after now() and delete everything,
    which is never what a typo meant, so it is rejected instead of executed.
    """
    try:
        value = int(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"not a whole number of days: {raw!r}"
        ) from exc
    if value < 1:
        raise argparse.ArgumentTypeError(
            f"retention window must be at least 1 day, got {value}"
        )
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Delete insight-nexus telemetry rows older than a per-table cutoff. "
            "Reads POSTGRES_DSN from the environment (the service's own value). "
            "Only the four telemetry tables in PRUNABLE_TABLES are touched."
        ),
        epilog=(
            "Runs on the VPS as the retention.timer unit. Use --dry-run to see "
            "the counts without deleting; it opens the DB read-only."
        ),
    )
    parser.add_argument(
        "--ledger-days",
        type=positive_days,
        default=DEFAULT_LEDGER_DAYS,
        help=f"keep run_ledger rows (default {DEFAULT_LEDGER_DAYS})",
    )
    parser.add_argument(
        "--spans-days",
        type=positive_days,
        default=DEFAULT_SPANS_DAYS,
        help=f"keep spans rows (default {DEFAULT_SPANS_DAYS})",
    )
    parser.add_argument(
        "--idempotency-days",
        type=positive_days,
        default=DEFAULT_IDEMPOTENCY_DAYS,
        help=(
            "keep run_idempotency rows; must stay above the 24h read TTL "
            f"(default {DEFAULT_IDEMPOTENCY_DAYS})"
        ),
    )
    parser.add_argument(
        "--failures-days",
        type=positive_days,
        default=DEFAULT_FAILURES_DAYS,
        help=f"keep run_failures rows (default {DEFAULT_FAILURES_DAYS})",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="count what would be removed; issue no DELETE",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="print one JSON document instead of the human report",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    dsn = os.environ.get("POSTGRES_DSN", "").strip()
    if not dsn:
        message = (
            "POSTGRES_DSN is not set; refusing to guess a database. "
            "On the VPS it comes from /root/insight-nexus/.env via "
            "EnvironmentFile=."
        )
        if args.json:
            print(json.dumps({"ok": False, "error": message}, indent=2))
        else:
            print(f"error: {message}", file=sys.stderr)
        return 2

    plan = build_plan(
        datetime.now(UTC),
        ledger_days=args.ledger_days,
        spans_days=args.spans_days,
        idempotency_days=args.idempotency_days,
        failures_days=args.failures_days,
    )

    try:
        report = apply_plan(plan, dsn=dsn, dry_run=args.dry_run)
    except Exception as exc:  # noqa: BLE001 - a DB error is a failed run
        message = f"{type(exc).__name__}: {exc}"
        if args.json:
            print(json.dumps({"ok": False, "error": message}, indent=2))
        else:
            print(f"error: retention failed: {message}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(report_as_dict(report), indent=2))
    else:
        print(format_report(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
