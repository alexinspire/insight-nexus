"""Tests for deploy/vps/verify_observation.py — pure logic only.

No database, no VPS, no POSTGRES_DSN: the module is loaded from its file path
(same pattern as tests/test_watchdog.py) and every decision is fed fake values.
The five scenarios the runbook cares about are the first five tests: a healthy
window, one missed beat (still PASS), two in a row (FAIL), an empty window
(FAIL, no crash), and an extra run_failures row (FAIL).
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType

import pytest

TOOL_PATH = (
    Path(__file__).resolve().parents[1]
    / "deploy"
    / "vps"
    / "verify_observation.py"
)


def _load_tool() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "insight_nexus_verify_observation", TOOL_PATH
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


tool = _load_tool()

UNTIL = datetime(2026, 12, 4, 16, 0, tzinfo=UTC)
SINCE = UNTIL - timedelta(hours=48)
INTERVAL = tool.HEARTBEAT_INTERVAL


def _beats(count: int) -> list[datetime]:
    """``count`` beats 15 minutes apart starting at SINCE."""
    return [SINCE + i * INTERVAL for i in range(count)]


def _by_name(report) -> dict[str, object]:
    return {check.name: check for check in report.checks}


def test_healthy_window_passes_every_heartbeat_check():
    report = tool.evaluate_cadence(_beats(192), until=UNTIL)

    assert report.stats.count == 192
    assert report.stats.max_gap_s == 15 * 60
    assert report.stats.newest_age_s == 15 * 60
    assert [check.ok for check in report.checks] == [True, True, True]
    assert report.ok


def test_one_missed_beat_is_a_30_minute_gap_and_still_passes():
    beats = _beats(192)
    del beats[100]

    report = tool.evaluate_cadence(beats, until=UNTIL)
    checks = _by_name(report)

    assert report.stats.count == 191
    assert report.stats.max_gap_s == 30 * 60
    assert checks["heartbeat max gap"].ok
    assert checks["heartbeat count"].ok
    assert report.ok


def test_two_missed_beats_is_a_45_minute_gap_and_fails():
    beats = _beats(192)
    del beats[100]
    del beats[100]

    report = tool.evaluate_cadence(beats, until=UNTIL)
    checks = _by_name(report)

    assert report.stats.count == 190
    assert report.stats.max_gap_s == 45 * 60
    # The count alone still passes: this is exactly the hole the gap check is
    # for, so assert the split rather than only the overall verdict.
    assert checks["heartbeat count"].ok
    assert not checks["heartbeat max gap"].ok
    assert not report.ok


def test_empty_window_fails_loudly_without_dividing_by_zero():
    report = tool.evaluate_cadence([], until=UNTIL)

    assert report.stats.count == 0
    assert report.stats.max_gap_s is None
    assert report.stats.newest_age_s is None
    assert [check.ok for check in report.checks] == [False, False, False]
    assert all(
        "no heartbeat rows" in check.detail or "0 beats" in check.detail
        for check in report.checks
    )
    assert not report.ok


def test_single_heartbeat_cannot_verify_cadence():
    report = tool.evaluate_cadence([UNTIL - timedelta(minutes=10)], until=UNTIL)
    checks = _by_name(report)

    assert report.stats.count == 1
    assert report.stats.max_gap_s is None
    assert not checks["heartbeat count"].ok
    assert not checks["heartbeat max gap"].ok
    assert checks["heartbeat freshness"].ok
    assert not report.ok


def test_heartbeat_stopping_before_the_end_fails_freshness():
    # Newest beat 60 minutes before --until: count and gaps still pass.
    beats = _beats(192)[:-3]

    report = tool.evaluate_cadence(beats, until=UNTIL)
    checks = _by_name(report)

    assert report.stats.count == 189
    assert report.stats.newest_age_s == 60 * 60
    assert checks["heartbeat count"].ok
    assert checks["heartbeat max gap"].ok
    assert not checks["heartbeat freshness"].ok
    assert not report.ok


def test_run_failures_baseline_passes():
    check = tool.evaluate_run_failures(1)

    assert check.ok
    assert "count 1" in check.detail


def test_extra_run_failures_row_fails_and_is_reported():
    rows = (
        tool.FailureRow(
            id=1,
            created_at=datetime(2026, 11, 30, 9, 0, tzinfo=UTC),
            run_id="baseline",
        ),
        tool.FailureRow(
            id=2,
            created_at=datetime(2026, 12, 3, 4, 30, tzinfo=UTC),
            run_id="run-2026-12-03",
        ),
    )

    check = tool.evaluate_run_failures(2, rows)

    assert not check.ok
    assert "count 2" in check.detail
    assert any("id=2" in note and "run-2026-12-03" in note for note in check.notes)


def test_verify_with_injected_fetch_needs_no_database():
    healthy = tool.Observation(
        heartbeat_times=tuple(_beats(192)),
        failure_count=1,
    )

    report = tool.verify(
        SINCE, UNTIL, dsn="unused", fetch=lambda dsn, s, u: healthy
    )

    assert report.ok
    encoded = json.dumps(tool.report_as_dict(report))
    assert '"ok": true' in encoded
    assert '"count": 192' in encoded


def test_verify_fails_when_failures_grew():
    broken = tool.Observation(
        heartbeat_times=tuple(_beats(192)),
        failure_count=2,
        failure_rows=(
            tool.FailureRow(1, UNTIL - timedelta(days=3), "baseline"),
            tool.FailureRow(2, UNTIL - timedelta(hours=2), "run-new"),
        ),
    )

    report = tool.verify(
        SINCE, UNTIL, dsn="unused", fetch=lambda dsn, s, u: broken
    )

    assert not report.ok
    assert "FAIL" in tool.format_report(report)


@pytest.mark.parametrize(
    "raw",
    [
        "2026-12-03T00:00:00+08:00",
        "2026-12-02T16:00:00Z",
        "2026-12-02T16:00:00+00:00",
    ],
)
def test_timestamps_with_an_offset_parse(raw):
    parsed = tool.parse_timestamp(raw)

    assert parsed.tzinfo is not None
    assert parsed.astimezone(UTC) == datetime(
        2026, 12, 2, 16, 0, tzinfo=UTC
    )


def test_timestamp_without_an_offset_is_rejected():
    with pytest.raises(argparse.ArgumentTypeError):
        tool.parse_timestamp("2026-12-03T00:00:00")


def test_help_exits_zero():
    parser = tool.build_parser()
    with pytest.raises(SystemExit) as excinfo:
        parser.parse_args(["--help"])

    assert excinfo.value.code == 0
