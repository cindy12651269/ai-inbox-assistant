#!/usr/bin/env bash
# Runs every check that must pass before work counts as done.
set -euo pipefail
cd "$(dirname "$0")/../api"

if command -v ruff >/dev/null 2>&1; then
  ruff check .
  ruff format --check .
else
  echo "ruff not installed; skipping lint" >&2
fi

python -m pytest -q
