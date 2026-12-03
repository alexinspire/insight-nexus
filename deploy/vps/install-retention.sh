#!/usr/bin/env bash
# Install deploy/vps/retention.service + retention.timer as systemd *system*
# units. This is the VPS runtime: the pruner is a root oneshot that reads
# POSTGRES_DSN from /root/insight-nexus/.env via EnvironmentFile=.
#
# Idempotent: re-running overwrites the units, reloads systemd, and re-runs
# `enable --now`, which is a no-op for an already-enabled, already-started
# timer. The timer pulls retention.service; the service is not enabled itself.
#
#   sudo deploy/vps/install-retention.sh                 # real install
#   SYSTEMD_UNIT_DIR=$PWD/tmp deploy/vps/install-retention.sh --dry-run
#
# --dry-run checks everything and prints the actions, but needs neither root
# nor systemd and changes nothing.
#
# POST-WINDOW ONLY: do not install this while the 48-hour observation window is
# open, and never point it at the laptop database (the rollback target).
set -euo pipefail

UNITS=(retention.service retention.timer)
TIMER=retention.timer
REPO_ROOT=$(cd -- "$(dirname -- "$(readlink -f -- "${BASH_SOURCE[0]}")")/../.." && pwd)
ENV_FILE="$REPO_ROOT/.env"
UNIT_DIR="${SYSTEMD_UNIT_DIR:-/etc/systemd/system}"
DRY_RUN=no

die() { printf 'error: %s\n' "$*" >&2; exit 1; }

for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=yes ;;
    -h|--help)
      printf 'usage: %s [--dry-run]\n' "$0"
      exit 0
      ;;
    *) die "unknown argument: $arg (try --help)" ;;
  esac
done

# Root is needed to write /etc/systemd/system and talk to the system manager. A
# dry run must stay usable from a checkout as an ordinary user.
if [[ "$DRY_RUN" != yes && "$(id -u)" -ne 0 ]]; then
  die "run as root, e.g. sudo $0 (or add --dry-run to inspect without root)."
fi

for unit in "${UNITS[@]}"; do
  [[ -f "$REPO_ROOT/deploy/vps/$unit" ]] || die "missing $REPO_ROOT/deploy/vps/$unit"
done

[[ -f "$ENV_FILE" ]] || die \
  "missing $ENV_FILE — the units load POSTGRES_DSN from it via EnvironmentFile=."$'\n'\
  "       Create it first: cp .env.example .env  (then fill in POSTGRES_DSN)."

# Never append here: without a DSN the pruner refuses to run, so an install
# that "succeeded" would only fail at 04:00. Fail now, in front of a human.
grep -Eq '^[[:space:]]*(export[[:space:]]+)?POSTGRES_DSN=[^[:space:]]' "$ENV_FILE" || die \
  "POSTGRES_DSN is missing or empty in $ENV_FILE."$'\n'\
  "       Add the same DSN agent-service uses: POSTGRES_DSN=postgresql://..."$'\n'\
  "       The pruner deletes rows; it will not guess a database."

if [[ "$REPO_ROOT" != /root/insight-nexus ]]; then
  printf 'warning: repo is at %s but the units pin /root/insight-nexus.\n' \
    "$REPO_ROOT" >&2
  printf '         the installed units will run from /root, not this checkout.\n' >&2
fi

printf 'repo:   %s\n' "$REPO_ROOT"
printf 'units:  %s\n' "${UNITS[*]}"
printf 'dest:   %s\n' "$UNIT_DIR"

if [[ "$DRY_RUN" == yes ]]; then
  printf '+ install -d %s\n' "$UNIT_DIR"
  for unit in "${UNITS[@]}"; do
    printf '+ install -m 0644 %s %s\n' \
      "$REPO_ROOT/deploy/vps/$unit" "$UNIT_DIR/$unit"
  done
  printf '+ systemctl daemon-reload\n'
  printf '+ systemctl enable --now %s\n' "$TIMER"
  printf 'dry run: nothing changed.\n'
  exit 0
fi

command -v systemctl >/dev/null 2>&1 || die "systemctl not found — this host is not using systemd."

install -d "$UNIT_DIR"
for unit in "${UNITS[@]}"; do
  install -m 0644 "$REPO_ROOT/deploy/vps/$unit" "$UNIT_DIR/$unit"
done

systemctl daemon-reload
# The timer owns the schedule; enabling it does not start the oneshot now.
systemctl enable --now "$TIMER"

cat <<EOF

Installed: ${UNIT_DIR}/retention.service
           ${UNIT_DIR}/retention.timer
Status:    systemctl status $TIMER
Next run:  systemctl list-timers $TIMER
Logs:      journalctl -u retention.service -n 50

Dry-run by hand before trusting the schedule:
  set -a; . $ENV_FILE; set +a
  /root/insight-nexus/.venv/bin/python deploy/vps/retention.py --dry-run
EOF
