#!/usr/bin/env bash
# Install agent-service.service as a systemd *user* unit. Idempotent: re-running
# refreshes the symlink and restarts only a service that was already running.
# Never touches /etc/systemd and needs no root.
set -euo pipefail

UNIT_NAME=agent-service.service
REPO_ROOT=$(cd -- "$(dirname -- "$(readlink -f -- "${BASH_SOURCE[0]}")")/.." && pwd)
UNIT_SRC="$REPO_ROOT/deploy/$UNIT_NAME"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
UNIT_DST="$UNIT_DIR/$UNIT_NAME"

die() { printf 'error: %s\n' "$*" >&2; exit 1; }

# The unit pins %h/insight-nexus, so a checkout anywhere else would install a
# unit that cannot start. Say so instead of leaving a broken service behind.
[[ "$REPO_ROOT" == "$HOME/insight-nexus" ]] || die \
  "repo is at $REPO_ROOT but the unit expects %h/insight-nexus (= $HOME/insight-nexus)."$'\n'\
  "       Move the checkout there, or edit WorkingDirectory/ExecStart in deploy/$UNIT_NAME."

[[ -f "$REPO_ROOT/.env" ]] || die \
  "missing $REPO_ROOT/.env — the unit loads env from it via EnvironmentFile=."$'\n'\
  "       Create it first: cp .env.example .env  (then fill in POSTGRES_DSN etc.)."

[[ -x "$REPO_ROOT/.venv/bin/uvicorn" ]] || die \
  "missing $REPO_ROOT/.venv/bin/uvicorn — create the venv and install the project first."

was_active=no
if systemctl --user is-active --quiet "$UNIT_NAME"; then was_active=yes; fi

install -d "$UNIT_DIR"
# Symlink, not copy: editing deploy/agent-service.service then re-running this
# script is the whole update path.
ln -sfn "$UNIT_SRC" "$UNIT_DST"

systemctl --user daemon-reload

# The old M.8 deployment was a nohup'd uvicorn from an interactive shell. If that
# process is still alive it owns :8000, systemd cannot bind, and the unit just
# crash-loops into the start limit. Detect it and refuse — stopping it is the
# human's call, so this script never kills anything.
port_state=free
if command -v ss >/dev/null 2>&1; then
  # -H: no header, -l: listening, -t: tcp, -n: numeric. One row per socket.
  # Capture rather than pipe to grep -q: under `set -o pipefail` an early grep
  # exit SIGPIPEs ss and the pipeline fails even when a listener is present.
  if [[ -n "$(ss -H -ltn 'sport = :8000' || true)" ]]; then port_state=busy; fi
elif command -v netstat >/dev/null 2>&1; then
  if [[ -n "$(netstat -ltn 2>/dev/null | grep -E '[:.]8000([[:space:]]|$)' || true)" ]]; then
    port_state=busy
  fi
else
  port_state=unknown
fi

case "$port_state" in
  busy)
    echo "ERROR: something is listening on :8000 (probably the old nohup uvicorn)." >&2
    echo "       stop it with: pkill -f 'uvicorn service.main:app'" >&2
    exit 1
    ;;
  unknown)
    echo "WARNING: neither ss nor netstat is available, so :8000 could not be checked." >&2
    echo "         If the old nohup uvicorn is still bound there, the unit will crash-loop." >&2
    ;;
esac

systemctl --user enable --now "$UNIT_NAME"

if [[ "$was_active" == yes ]]; then
  # Already up: bounce it so a changed unit file actually takes effect.
  systemctl --user try-restart "$UNIT_NAME"
fi

cat <<EOF

Installed: $UNIT_DST -> $UNIT_SRC
Status:    systemctl --user status $UNIT_NAME

Next steps:
  1. Keep it running after logout (once per user, may prompt for auth):
       sudo loginctl enable-linger \$USER
  2. Verify:
       curl -fsS http://127.0.0.1:8000/healthz
  3. Follow logs:
       journalctl --user -u $UNIT_NAME -f

Full runbook: $REPO_ROOT/deploy/README.md
EOF
