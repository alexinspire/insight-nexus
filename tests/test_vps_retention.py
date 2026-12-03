"""Tests for deploy/vps/retention.py and its installer.

HARD SAFETY: nothing here connects to a database. Every run goes through an
injected executor that records the SQL and returns fake counts, and the
installer runs with a stub ``systemctl`` and a temporary ``SYSTEMD_UNIT_DIR``.
There is no real-DB test, so no test can issue a DELETE against the shared
``public`` schema or any live database.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType

import pytest

REPO = Path(__file__).resolve().parents[1]
VPS = REPO / "deploy" / "vps"
TOOL_PATH = VPS / "retention.py"
NOW = datetime(2026, 12, 3, 4, 0, tzinfo=UTC)
TABLE_ORDER = ["run_ledger", "spans", "run_idempotency", "run_failures"]


def _load_tool() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "insight_nexus_retention", TOOL_PATH
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


tool = _load_tool()


class Recorder:
    """Fake executor: records every call, returns canned counts."""

    def __init__(self, counts: tuple[int, ...]) -> None:
        self.counts = counts
        self.calls: list[tuple[str, tuple[object, ...], bool]] = []

    def __call__(self, dsn, statements, read_only):
        self.calls.append((dsn, tuple(statements), read_only))
        return self.counts


# --- Pure planning ----------------------------------------------------------


def test_cutoff_is_exactly_n_days_before_now():
    for days in (30, 14, 7, 90):
        assert tool.compute_cutoff(NOW, days) == NOW - timedelta(days=days)


def test_default_windows_are_the_documented_ones():
    plan = tool.build_plan(NOW)

    assert {table.table: table.days for table in plan.tables} == {
        "run_ledger": 30,
        "spans": 14,
        "run_idempotency": 7,
        "run_failures": 90,
    }
    assert [table.table for table in plan.tables] == TABLE_ORDER


def test_each_window_maps_to_its_own_table_and_cutoff():
    plan = tool.build_plan(
        NOW,
        ledger_days=10,
        spans_days=5,
        idempotency_days=2,
        failures_days=200,
    )
    by_table = {table.table: table for table in plan.tables}

    assert [table.table for table in plan.tables] == TABLE_ORDER
    assert by_table["run_ledger"].days == 10
    assert by_table["spans"].days == 5
    assert by_table["run_idempotency"].days == 2
    assert by_table["run_failures"].days == 200
    for table in plan.tables:
        assert table.cutoff == NOW - timedelta(days=table.days)
        assert table.qualified == f"public.{table.table}"


@pytest.mark.parametrize("table", TABLE_ORDER)
def test_live_sql_is_one_parameterized_delete_with_an_explicit_cutoff(table):
    plan = tool.build_plan(NOW)
    statement = next(
        statement
        for statement in tool.statements(plan, dry_run=False)
        if statement.table == table
    )
    cutoff = next(t.cutoff for t in plan.tables if t.table == table)

    assert statement.sql == (
        f"DELETE FROM public.{table} WHERE created_at < %s"
    )
    assert statement.params == (cutoff,)
    # The cutoff is a bound value, never an interval baked into the string.
    assert "interval" not in statement.sql.lower()
    assert "app_config" not in statement.sql


# --- Dry run ----------------------------------------------------------------


def test_dry_run_builds_counts_and_no_delete_sql():
    plan = tool.build_plan(NOW)
    recorder = Recorder((11, 22, 33, 44))

    report = tool.apply_plan(
        plan, dsn="unused", dry_run=True, execute=recorder
    )

    (dsn, statements, read_only), = recorder.calls
    assert dsn == "unused"
    assert read_only is True
    assert [statement.table for statement in statements] == TABLE_ORDER
    for statement, table in zip(statements, plan.tables, strict=True):
        assert statement.sql == (
            f"SELECT count(*) FROM public.{statement.table} "
            "WHERE created_at < %s"
        )
        assert statement.params == (table.cutoff,)
        assert "DELETE" not in statement.sql.upper()

    assert report.dry_run
    assert [result.rows for result in report.results] == [11, 22, 33, 44]
    assert report.total == 110


def test_live_run_reports_deleted_counts_without_dry_run_flag():
    plan = tool.build_plan(NOW)
    recorder = Recorder((1, 2, 3, 4))

    report = tool.apply_plan(
        plan, dsn="unused", dry_run=False, execute=recorder
    )

    (_, statements, read_only), = recorder.calls
    assert read_only is False
    assert all(
        statement.sql.startswith("DELETE FROM public.")
        for statement in statements
    )
    assert not report.dry_run
    assert report.total == 10


def test_json_report_exposes_the_action_and_the_cutoff():
    plan = tool.build_plan(NOW)
    report = tool.apply_plan(
        plan,
        dsn="unused",
        dry_run=True,
        execute=Recorder((5, 6, 7, 8)),
    )

    payload = tool.report_as_dict(report)

    assert payload["ok"] is True
    assert payload["dry_run"] is True
    assert payload["total"] == 26
    assert [row["table"] for row in payload["tables"]] == TABLE_ORDER
    assert payload["tables"][0]["would_delete"] == 5
    assert payload["tables"][0]["deleted"] is None
    assert payload["tables"][0]["days"] == 30
    assert payload["tables"][0]["cutoff"] == (
        NOW - timedelta(days=30)
    ).isoformat()
    json.dumps(payload)  # must be serialisable


# --- The one table that must never be touched -------------------------------


@pytest.mark.parametrize("dry_run", [True, False])
def test_no_statement_mentions_app_config(dry_run):
    plan = tool.build_plan(NOW)

    for statement in tool.statements(plan, dry_run=dry_run):
        assert "app_config" not in statement.sql
        assert "app_config" not in statement.params


def test_app_config_appears_in_the_source_only_as_a_comment():
    offenders = [
        f"{n}: {line.strip()}"
        for n, line in enumerate(TOOL_PATH.read_text().splitlines(), 1)
        if "app_config" in line and not line.lstrip().startswith("#")
    ]

    assert not offenders


# --- Configuration and validation -------------------------------------------


def test_missing_dsn_refuses_before_touching_a_database(monkeypatch, capsys):
    monkeypatch.delenv("POSTGRES_DSN", raising=False)

    assert tool.main(["--dry-run"]) == 2

    err = capsys.readouterr().err
    assert "POSTGRES_DSN" in err
    assert "refusing" in err


def test_missing_dsn_json_is_machine_readable(monkeypatch, capsys):
    monkeypatch.delenv("POSTGRES_DSN", raising=False)

    assert tool.main(["--json"]) == 2

    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert "POSTGRES_DSN" in payload["error"]


@pytest.mark.parametrize("days", [0, -1])
def test_non_positive_window_is_refused(days):
    with pytest.raises(ValueError):
        tool.build_plan(NOW, ledger_days=days)

    with pytest.raises(ValueError):
        tool.TablePlan("run_ledger", days, NOW)


def test_unknown_table_is_refused():
    with pytest.raises(ValueError):
        tool.TablePlan("app_config", 30, NOW)


@pytest.mark.parametrize("raw", ["0", "-5", "nope"])
def test_cli_rejects_a_bad_window(raw):
    with pytest.raises(argparse.ArgumentTypeError):
        tool.positive_days(raw)


def test_help_exits_zero():
    with pytest.raises(SystemExit) as excinfo:
        tool.build_parser().parse_args(["--help"])

    assert excinfo.value.code == 0


# --- Installer (offline, stubbed systemd) -----------------------------------

UNITS = ("retention.service", "retention.timer")


def _write_executable(path: Path, body: str) -> None:
    path.write_text(body)
    path.chmod(0o755)


def _make_checkout(
    tmp_path: Path,
    *,
    postgres_dsn: str | None = "postgresql://unused@localhost:5432/unused",
    env: bool = True,
) -> Path:
    """Minimal checkout: the installer, the units it installs, and .env."""
    root = tmp_path / "repo"
    (root / "deploy" / "vps").mkdir(parents=True)
    for name in ("install-retention.sh", *UNITS):
        shutil.copy2(VPS / name, root / "deploy" / "vps" / name)
    (root / "deploy" / "vps" / "install-retention.sh").chmod(0o755)

    if env:
        lines = []
        if postgres_dsn is not None:
            lines.append(f"POSTGRES_DSN={postgres_dsn}\n")
        (root / ".env").write_text("".join(lines))
    return root


def _make_stub_bin(tmp_path: Path, *, uid: int) -> Path:
    """systemctl logs argv; id answers the installer's root check."""
    bin_dir = tmp_path / f"stub-bin-{uid}"
    bin_dir.mkdir()
    _write_executable(
        bin_dir / "systemctl",
        "#!/usr/bin/env bash\n"
        'printf %s "$(basename "$0")" >> "$STUB_LOG"\n'
        'for arg in "$@"; do printf " %s" "$arg" >> "$STUB_LOG"; done\n'
        'printf "\\n" >> "$STUB_LOG"\n',
    )
    _write_executable(bin_dir / "id", f"#!/usr/bin/env bash\necho {uid}\n")
    return bin_dir


def _run(
    script: Path, bin_dir: Path, log: Path, unit_dir: Path, *args: str
) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env.update(
        {
            "PATH": f"{bin_dir}{os.pathsep}{env['PATH']}",
            "STUB_LOG": str(log),
            "SYSTEMD_UNIT_DIR": str(unit_dir),
        }
    )
    return subprocess.run(
        [str(script), *args], env=env, text=True, capture_output=True, check=False
    )


def test_installs_both_units_and_enables_the_timer(tmp_path):
    root = _make_checkout(tmp_path)
    bin_dir = _make_stub_bin(tmp_path, uid=0)
    log = tmp_path / "calls.log"
    unit_dir = tmp_path / "units"

    result = _run(
        root / "deploy" / "vps" / "install-retention.sh",
        bin_dir,
        log,
        unit_dir,
    )
    assert result.returncode == 0, result.stderr

    for name in UNITS:
        installed = unit_dir / name
        assert installed.is_file()
        assert installed.read_bytes() == (
            root / "deploy" / "vps" / name
        ).read_bytes()

    service = (unit_dir / "retention.service").read_text()
    assert "Type=oneshot" in service
    assert "WorkingDirectory=/root/insight-nexus" in service
    assert "EnvironmentFile=/root/insight-nexus/.env" in service
    assert (
        "ExecStart=/root/insight-nexus/.venv/bin/python "
        "deploy/vps/retention.py"
    ) in service
    assert "TimeoutStartSec=" in service

    timer = (unit_dir / "retention.timer").read_text()
    assert "OnCalendar=*-*-* 04:00:00" in timer
    assert "Persistent=true" in timer
    assert "RandomizedDelaySec=" in timer

    calls = log.read_text().splitlines()
    assert "systemctl daemon-reload" in calls
    assert "systemctl enable --now retention.timer" in calls
    # The timer pulls the oneshot; the service is not enabled on its own.
    assert "systemctl enable --now retention.service" not in calls


def test_dry_run_is_unprivileged_and_changes_nothing(tmp_path):
    root = _make_checkout(tmp_path)
    bin_dir = _make_stub_bin(tmp_path, uid=1000)
    log = tmp_path / "calls.log"
    unit_dir = tmp_path / "units"

    result = _run(
        root / "deploy" / "vps" / "install-retention.sh",
        bin_dir,
        log,
        unit_dir,
        "--dry-run",
    )
    assert result.returncode == 0, result.stderr
    assert "enable --now retention.timer" in result.stdout
    assert not unit_dir.exists()
    assert not log.exists()


def test_refuses_to_install_without_root(tmp_path):
    root = _make_checkout(tmp_path)
    bin_dir = _make_stub_bin(tmp_path, uid=1000)
    log = tmp_path / "calls.log"
    unit_dir = tmp_path / "units"

    result = _run(
        root / "deploy" / "vps" / "install-retention.sh",
        bin_dir,
        log,
        unit_dir,
    )
    assert result.returncode != 0
    assert "root" in result.stderr
    assert not unit_dir.exists()
    assert not log.exists()


def test_refuses_missing_postgres_dsn(tmp_path):
    root = _make_checkout(tmp_path, postgres_dsn=None)
    bin_dir = _make_stub_bin(tmp_path, uid=0)
    log = tmp_path / "calls.log"
    unit_dir = tmp_path / "units"

    result = _run(
        root / "deploy" / "vps" / "install-retention.sh",
        bin_dir,
        log,
        unit_dir,
    )
    assert result.returncode != 0
    assert "POSTGRES_DSN" in result.stderr
    assert not unit_dir.exists()
    assert not log.exists()


def test_refuses_missing_env_file(tmp_path):
    root = _make_checkout(tmp_path, env=False)
    bin_dir = _make_stub_bin(tmp_path, uid=0)
    log = tmp_path / "calls.log"
    unit_dir = tmp_path / "units"

    result = _run(
        root / "deploy" / "vps" / "install-retention.sh",
        bin_dir,
        log,
        unit_dir,
    )
    assert result.returncode != 0
    assert ".env" in result.stderr
    assert not unit_dir.exists()
    assert not log.exists()
