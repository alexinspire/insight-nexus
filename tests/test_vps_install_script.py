"""Execute deploy/vps/install.sh offline, with systemd stubbed.

`bash -n` only proves the installer parses. The VPS unit itself is installed
later, by a human, after a 48-hour window; a script that parses and then dies
before `enable --now` would only be discovered then. This runs it here with a
temp SYSTEMD_UNIT_DIR and a fake `systemctl` that logs its argv, plus a fake
`id` so the root check is testable both ways. No root, no real systemd.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
VPS = REPO / "deploy" / "vps"
# TEST-NET-3, not a real host: anything usable here will do, the point is that
# the installer reads the bind host from .env instead of hard-coding one.
BIND_HOST = "203.0.113.10"


def _write_executable(path: Path, body: str) -> None:
    path.write_text(body)
    path.chmod(0o755)


def _make_checkout(tmp_path: Path, *, bind_host: str | None) -> Path:
    """Minimal checkout: the installer, the unit it installs, and .env."""
    root = tmp_path / "repo"
    (root / "deploy" / "vps").mkdir(parents=True)
    for name in ("install.sh", "agent-service.service"):
        shutil.copy2(VPS / name, root / "deploy" / "vps" / name)
    (root / "deploy" / "vps" / "install.sh").chmod(0o755)

    lines = ["POSTGRES_DSN=postgresql://unused@localhost:5432/unused\n"]
    if bind_host is not None:
        lines.append(f"BIND_HOST={bind_host}\n")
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


def test_installs_unit_and_enables_it(tmp_path):
    root = _make_checkout(tmp_path, bind_host=BIND_HOST)
    bin_dir = _make_stub_bin(tmp_path, uid=0)
    log = tmp_path / "calls.log"
    unit_dir = tmp_path / "units"

    result = _run(root / "deploy" / "vps" / "install.sh", bin_dir, log, unit_dir)
    assert result.returncode == 0, result.stderr

    installed = unit_dir / "agent-service.service"
    assert installed.is_file()
    assert installed.read_bytes() == (
        root / "deploy" / "vps" / "agent-service.service"
    ).read_bytes()
    # The committed unit has no private address; the host comes from .env.
    assert b"${BIND_HOST}" in installed.read_bytes()

    calls = log.read_text()
    assert "systemctl daemon-reload" in calls
    assert "systemctl enable --now agent-service.service" in calls


def test_refuses_missing_bind_host(tmp_path):
    root = _make_checkout(tmp_path, bind_host=None)
    bin_dir = _make_stub_bin(tmp_path, uid=0)
    log = tmp_path / "calls.log"
    unit_dir = tmp_path / "units"

    result = _run(root / "deploy" / "vps" / "install.sh", bin_dir, log, unit_dir)
    assert result.returncode != 0
    assert "BIND_HOST" in result.stderr
    assert not (unit_dir / "agent-service.service").exists()
    assert not log.exists()


def test_dry_run_is_unprivileged_and_changes_nothing(tmp_path):
    root = _make_checkout(tmp_path, bind_host=BIND_HOST)
    bin_dir = _make_stub_bin(tmp_path, uid=1000)
    log = tmp_path / "calls.log"
    unit_dir = tmp_path / "units"

    result = _run(
        root / "deploy" / "vps" / "install.sh",
        bin_dir,
        log,
        unit_dir,
        "--dry-run",
    )
    assert result.returncode == 0, result.stderr
    assert "enable --now agent-service.service" in result.stdout
    assert not unit_dir.exists()
    assert not log.exists()
