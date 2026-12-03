#!/usr/bin/env bash
# Install deploy/vps/agent-service.service as a systemd *system* unit.
#
# This is the VPS runtime. It is a system unit /etc/systemd/system, runs as root
# today, and binds ${BIND_HOST} — the docker0/host-gateway address that
# containers reach as host.docker.internal — never all interfaces (this host has
# no firewall). BIND_HOST is read by systemd from the repo .env via
# EnvironmentFile=; this script only checks it is there.
#
# Idempotent: re-running overwrites the unit, reloads systemd, and re-runs
# `enable --now`, which is a no-op for an already-enabled, already-started unit.
#
#   sudo deploy/vps/install.sh                 # real install
#   SYSTEMD_UNIT_DIR=$PWD/tmp deploy/vps/install.sh --dry-run
#
# --dry-run checks everything and prints the actions, but needs neither root nor
# systemd and changes nothing.
set -euo pipefail

UNIT_NAME=agent-service.service
REPO_ROOT=$(cd -- "$(dirname -- "$(readlink -f -- "${BASH_SOURCE[0]}")")/../.." && pwd)
UNIT_SRC="$REPO_ROOT/deploy/vps/$UNIT_NAME"
ENV_FILE="$REPO_ROOT/.env"
UNIT_DIR="${SYSTEMD_UNIT_DIR:-/etc/systemd/system}"
UNIT_DST="$UNIT_DIR/$UNIT_NAME"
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

[[ -f "$UNIT_SRC" ]] || die "missing $UNIT_SRC"

[[ -f "$ENV_FILE" ]] || die \
  "missing $ENV_FILE — the unit loads env from it via EnvironmentFile=."$'\n'\
  "       Create it first: cp .env.example .env  (then fill in BIND_HOST etc.)."

# Never append here: a wrong bind address is worse than a refused install. The
# unit must bind one specific address, so an empty BIND_HOST would leave uvicorn
# with an empty --host argument.
grep -Eq '^[[:space:]]*(export[[:space:]]+)?BIND_HOST=[^[:space:]]' "$ENV_FILE" || die \
  "BIND_HOST is missing or empty in $ENV_FILE."$'\n'\
  "       Add: BIND_HOST=<docker0 host-gateway address>  (find it: ip -4 addr show docker0)"$'\n'\
  "       It must be that single address, never all interfaces: this host has no firewall."

if [[ "$REPO_ROOT" != /root/insight-nexus ]]; then
  printf 'warning: repo is at %s but the unit pins /root/insight-nexus.\n' \
    "$REPO_ROOT" >&2
  printf '         the installed unit will start from /root, not this checkout.\n' >&2
fi

# The unit expands ${BIND_HOST}; show the effective value so an operator sees it
# before systemd does. The value is not a secret.
bind_host=$(sed -n 's/^[[:space:]]*\(export[[:space:]]\+\)\?BIND_HOST=//p' "$ENV_FILE" \
  | tail -n 1)
printf 'unit:   %s -> %s\n' "$UNIT_SRC" "$UNIT_DST"
printf 'bind:   %s (from %s)\n' "$bind_host" "$ENV_FILE"

if [[ "$DRY_RUN" == yes ]]; then
  printf '+ install -d %s\n' "$UNIT_DIR"
  printf '+ install -m 0644 %s %s\n' "$UNIT_SRC" "$UNIT_DST"
  printf '+ systemctl daemon-reload\n'
  printf '+ systemctl enable --now %s\n' "$UNIT_NAME"
  printf 'dry run: nothing changed.\n'
  exit 0
fi

command -v systemctl >/dev/null 2>&1 || die "systemctl not found — this host is not using systemd."

install -d "$UNIT_DIR"
install -m 0644 "$UNIT_SRC" "$UNIT_DST"

systemctl daemon-reload
systemctl enable --now "$UNIT_NAME"

cat <<EOF

Installed: $UNIT_DST
Status:    systemctl status $UNIT_NAME
Logs:      journalctl -u $UNIT_NAME -f

Verify (healthz only proves the process is up, not that routing works):
  set -a; . $ENV_FILE; set +a
  curl -fsS "http://\$BIND_HOST:8000/healthz"
then send a real POST /v1/route — see deploy/vps/README.md.
EOF
