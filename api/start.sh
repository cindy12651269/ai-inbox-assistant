#!/bin/sh
# Container start. The public demo prepares its own database first; both steps can be repeated.
set -e
port="${PORT:-8000}"
if [ "$(printf '%s' "${DEMO_MODE:-}" | tr -d '[:space:]' | tr '[:upper:]' '[:lower:]')" = "true" ]; then
  alembic upgrade head
  unset MIGRATION_DATABASE_URL  # the owner's URL: nothing that runs from here on may hold it
  python -m app.cli.seed_public_demo
  # No access log: it holds addresses. No proxy headers: the app reads X-Forwarded-For itself,
  # by DEMO_PROXY_HOPS, so that a visitor cannot choose their own address.
  exec uvicorn app.main:app --host 0.0.0.0 --port "$port" --no-access-log --no-proxy-headers
fi
unset MIGRATION_DATABASE_URL
exec uvicorn app.main:app --host 0.0.0.0 --port "$port"
