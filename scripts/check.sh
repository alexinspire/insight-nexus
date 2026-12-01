#!/usr/bin/env bash
# The single definition of "green". CI calls this; run it locally too.
set -euo pipefail

# Local .env carries POSTGRES_DSN (service tests need it) and model creds.
# CI supplies the same names from its postgres service. Absence is a failure.
if [[ -f .env ]]; then
  set -a
  # shellcheck source=/dev/null
  . ./.env
  set +a
fi

step() { printf '\n=== %s ===\n' "$1"; }

step "shell syntax"
shopt -s globstar nullglob
shell_scripts=(deploy/**/*.sh scripts/*.sh)
shopt -u globstar nullglob
if ((${#shell_scripts[@]} == 0)); then
  printf 'no shell scripts found\n' >&2
  exit 1
fi
for script in "${shell_scripts[@]}"; do
  bash -n "$script"
done
# bash -n is the floor; shellcheck is a bonus when the host already has it.
if command -v shellcheck >/dev/null 2>&1; then
  shellcheck "${shell_scripts[@]}"
fi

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
