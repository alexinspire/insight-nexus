"""Execute deploy/watchdog/install.sh offline, with the host commands stubbed.

`bash -n` proves the script parses, but the installer merged once without ever
being run. Only executing it catches a script that parses and then dies before
the enable step. There is no real systemd here: fake HOME, a fake checkout at
$HOME/insight-nexus, and stub systemctl/loginctl that only log their argv.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
WATCHDOG = REPO / "deploy" / "watchdog"


def _write_executable(path: Path, body: str) -> None:
    path.write_text(body)
    path.chmod(0o755)


def _make_stub_repo(home: Path) -> Path:
    """Build the minimal checkout install.sh expects, at $HOME/insight-nexus."""
    root = home / "insight-nexus"
    watchdog = root / "deploy" / "watchdog"
    watchdog.mkdir(parents=True)
    for name in ("install.sh", "watchdog.service", "watchdog.timer"):
        shutil.copy2(WATCHDOG / name, watchdog / name)

    (root / ".env").write_text(
        "POSTGRES_DSN=postgresql://unused@127.0.0.1:5432/unused\n"
        "HEALTHCHECK_URL=https://example.invalid/hc-ping\n"
    )

    # install.sh imports psycopg only as a presence check; accept any argv.
    venv_python = root / ".venv" / "bin" / "python"
    venv_python.parent.mkdir(parents=True)
    _write_executable(venv_python, "#!/usr/bin/env bash\nexit 0\n")
    return root


def _make_stub_bin(home: Path) -> Path:
    """Commands install.sh runs, replaced by argv loggers (never real systemd)."""
    bin_dir = home / "stub-bin"
    bin_dir.mkdir()
    for name in ("systemctl", "loginctl"):
        _write_executable(
            bin_dir / name,
            "#!/usr/bin/env bash\n"
            'printf %s "$(basename "$0")" >> "$STUB_LOG"\n'
            'for arg in "$@"; do printf " %s" "$arg" >> "$STUB_LOG"; done\n'
            'printf "\\n" >> "$STUB_LOG"\n',
        )

    # Keep the test runnable even when the suite is invoked as root (CI
    # containers): install.sh refuses root, and that is not what this tests.
    _write_executable(bin_dir / "id", "#!/usr/bin/env bash\necho 1000\n")
    return bin_dir


def test_install_script_reaches_enable_and_creates_symlinks(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    root = _make_stub_repo(home)
    bin_dir = _make_stub_bin(home)
    log = tmp_path / "calls.log"

    env = os.environ.copy()
    env.update(
        {
            "HOME": str(home),
            "XDG_CONFIG_HOME": str(home / ".config"),
            "PATH": f"{bin_dir}{os.pathsep}{env['PATH']}",
            "STUB_LOG": str(log),
        }
    )

    result = subprocess.run(
        [str(root / "deploy" / "watchdog" / "install.sh")],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr

    unit_dir = home / ".config" / "systemd" / "user"
    service = unit_dir / "watchdog.service"
    timer = unit_dir / "watchdog.timer"
    assert service.is_symlink()
    assert timer.is_symlink()
    src = root / "deploy" / "watchdog"
    assert service.resolve() == src / "watchdog.service"
    assert timer.resolve() == src / "watchdog.timer"

    calls = log.read_text()
    assert "systemctl --user daemon-reload" in calls
    assert "systemctl --user enable watchdog.timer" in calls
    assert "systemctl --user restart watchdog.timer" in calls
