#!/usr/bin/env bash
# Install the external watchdog as systemd *user* units. Idempotent: re-running
# refreshes the symlinks, reloads systemd, and restarts the timer so a changed
# OnCalendar takes effect. Never touches /etc/systemd and needs no root.
#
# The watchdog is a separate OS process from n8n on purpose. It must keep
# running when n8n's scheduler dies; that is the whole point of the check.
set -euo pipefail

REPO_ROOT=$(cd -- "$(dirname -- "$(readlink -f -- "${BASH_SOURCE[0]}")")/../.." && pwd)
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
UNIT_SRC_DIR="$REPO_ROOT/deploy/watchdog"

die() { printf 'error: %s\n' "$*" >&2; exit 1; }

# A user unit under sudo would land in root's manager, not the human's, and the
# timer would never run in the user session. Refuse early.
[[ "$(id -u)" -ne 0 ]] || die \
  "run this as your own user, not root: the units are systemd *user* units."

# Both unit files pin %h/insight-nexus, so a checkout anywhere else would
# install units that cannot start. Say so instead of leaving a broken timer.
[[ "$REPO_ROOT" == "$HOME/insight-nexus" ]] || die \
  "repo is at $REPO_ROOT but the units expect %h/insight-nexus (= $HOME/insight-nexus)."$'\n'\
  "       Move the checkout there, or edit the paths in deploy/watchdog/watchdog.service."

[[ -f "$REPO_ROOT/.env" ]] || die \
  "missing $REPO_ROOT/.env — the units load env from it via EnvironmentFile=."$'\n'\
  "       Create it first: cp .env.example .env  (then fill in POSTGRES_DSN and HEALTHCHECK_URL)."

[[ -x "$REPO_ROOT/.venv/bin/python" ]] || die \
  "missing $REPO_ROOT/.venv/bin/python — create the venv and install the project first."

"$REPO_ROOT/.venv/bin/python" -c 'import psycopg' 2>/dev/null || die \
  "the project venv cannot import psycopg — reinstall: .venv/bin/pip install -e '.[dev]'"

grep -Eq '^[[:space:]]*(export[[:space:]]+)?POSTGRES_DSN=[^[:space:]]' "$REPO_ROOT/.env" || die \
  "POSTGRES_DSN is missing or empty in $REPO_ROOT/.env."$'\n'\
  "       Add: POSTGRES_DSN=postgresql://n8n:...@127.0.0.1:5432/n8n"

grep -Eq '^[[:space:]]*(export[[:space:]]+)?HEALTHCHECK_URL=[^[:space:]]' "$REPO_ROOT/.env" || die \
  "HEALTHCHECK_URL is missing or empty in $REPO_ROOT/.env."$'\n'\
  "       Create the healthchecks.io check first (deploy/watchdog/README.md), then add:"$'\n'\
  "       HEALTHCHECK_URL=https://hc-ping.com/<uuid>"

[[ -f "$UNIT_SRC_DIR/watchdog.service" ]] || die "missing $UNIT_SRC_DIR/watchdog.service"
[[ -f "$UNIT_SRC_DIR/watchdog.timer" ]] || die "missing $UNIT_SRC_DIR/watchdog.timer"
command -v systemctl >/dev/null 2>&1 || die "systemctl not found — this host is not using systemd."

install -d "$UNIT_DIR"
# Symlinks, not copies: editing deploy/watchdog/* then re-running this script is
# the whole update path.
ln -sfn "$UNIT_SRC_DIR/watchdog.service" "$UNIT_DIR/watchdog.service"
ln -sfn "$UNIT_SRC_DIR/watchdog.timer" "$UNIT_DIR/watchdog.timer"

systemctl --user daemon-reload

# enable is idempotent; restart (not start) applies a changed OnCalendar. The
# service is a oneshot triggered by the timer, so it is not enabled on its own.
systemctl --user enable watchdog.timer
systemctl --user restart watchdog.timer

cat <<EOF

Installed:
  $UNIT_DIR/watchdog.service -> $UNIT_SRC_DIR/watchdog.service
  $UNIT_DIR/watchdog.timer   -> $UNIT_SRC_DIR/watchdog.timer

Status:  systemctl --user list-timers watchdog.timer
         systemctl --user status watchdog.service

Next steps:
  1. Keep the timer alive when you are logged out (once per user, may prompt):
       sudo loginctl enable-linger \$USER
  2. Send the first ping now (also verifies .env and the DB query):
       systemctl --user start watchdog.service
       journalctl --user -u watchdog.service -n 20 --no-pager
     Then check that "Last Ping" on healthchecks.io just updated.
  3. Dry-run the assertions without sending a ping:
       set -a; . ./.env; set +a
       .venv/bin/python deploy/watchdog/watchdog.py --dry-run

Full runbook and fire drill: $REPO_ROOT/deploy/watchdog/README.md
EOF
