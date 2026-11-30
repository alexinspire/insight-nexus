#!/usr/bin/env bash
# The single definition of "green". CI calls this; run it locally too.
set -euo pipefail

# Local .env carries POSTGRES_DSN (service tests need it) and model creds.
# CI supplies the same names from its postgres service. Absence is a failure.
if [[ -f .env ]]; then
  set -a; . ./.env; set +a
fi

step() { printf '\n=== %s ===\n' "$1"; }

step "no internal addresses or secrets"
pytest tests/test_no_internal_addresses.py -q

step "lint"
ruff check .

step "types"
mypy router

step "tests + card evals (replay, offline)"
LLM_MODE=replay pytest tests evals -q --cov --cov-fail-under=80

step "accuracy gate"
LLM_MODE=replay python scripts/gate.py --min 1.0

printf '\n=== all checks passed ===\n'
