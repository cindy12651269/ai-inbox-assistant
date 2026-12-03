#!/usr/bin/env bash
# Runs every check that must pass before work counts as done.
# Prefers the project venv (api/.venv) so the Stop hook never silently skips lint.
set -euo pipefail
cd "$(dirname "$0")/../api"

if [[ -x .venv/bin/python ]]; then
  PY=.venv/bin/python
else
  PY=python3
fi

if [[ -x .venv/bin/ruff ]]; then
  RUFF=(.venv/bin/ruff)
elif command -v ruff >/dev/null 2>&1; then
  RUFF=(ruff)
elif "$PY" -m ruff --version >/dev/null 2>&1; then
  RUFF=("$PY" -m ruff)
else
  echo "ruff not found (looked in api/.venv, PATH and $PY -m ruff); install dev deps" >&2
  exit 1
fi

"${RUFF[@]}" check .
"${RUFF[@]}" format --check .
"$PY" -m pytest -q
