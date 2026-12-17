#!/bin/bash
# Start Cadence & Compliance Insight on this Mac. Others on the office network open the address shown.
set -euo pipefail
cd "$(dirname "$0")/.."
PORT="$(grep -E '^PORT=' .env 2>/dev/null | cut -d= -f2)"; PORT="${PORT:-8003}"
brew services start postgresql@16 >/dev/null 2>&1 || true
.venv/bin/python scripts/env_fixes.py
.venv/bin/pip install -q -r requirements.txt  # picks up packages added by updates (quick when nothing is new)
.venv/bin/python manage.py migrate_schemas --shared -v0
.venv/bin/python manage.py migrate_schemas --tenant -v0
.venv/bin/python manage.py refresh_default_roles >/dev/null  # give default roles the permissions of new screens
.venv/bin/python manage.py collectstatic --noinput -v0
HOST="$(scutil --get LocalHostName 2>/dev/null || hostname -s).local"
# The worker turns meeting recordings into transcripts (needs ASSEMBLYAI_API_KEY in .env); it stops with the app.
.venv/bin/python manage.py cadence_worker >logs-worker.txt 2>&1 &
WORKER=$!
trap 'kill $WORKER 2>/dev/null' EXIT INT TERM
USE_HTTPS="$(grep -E '^USE_HTTPS=' .env 2>/dev/null | cut -d= -f2)"
if [ "${USE_HTTPS:-0}" = "1" ]; then
  # HTTPS (scripts/setup_https.sh): Caddy encrypts on $PORT; the app itself only listens on this Mac,
  # so nobody can get round Caddy.
  APP_PORT=18003
  command -v caddy >/dev/null || { echo "Caddy is missing: run ./scripts/setup_https.sh"; exit 1; }
  PCI_HOST="$HOST" PCI_PORT="$PORT" PCI_APP_PORT="$APP_PORT" \
    caddy run --config scripts/Caddyfile --adapter caddyfile >logs-caddy.txt 2>&1 &
  CADDY=$!
  trap 'kill $CADDY $WORKER 2>/dev/null' EXIT INT TERM
  echo "Cadence & Compliance Insight is running (HTTPS):"
  echo "  on this Mac:      https://localhost:$PORT"
  echo "  for colleagues:   https://$HOST:$PORT"
  echo "Keep this window open (and the Mac awake). Press Ctrl+C to stop."
  # waitress trusts Caddy (on this Mac) to say the browser used https and which computer it was
  .venv/bin/waitress-serve --listen="127.0.0.1:$APP_PORT" --threads=8 --trusted-proxy=127.0.0.1 \
    --trusted-proxy-headers="x-forwarded-for x-forwarded-proto x-forwarded-host" insight_site.wsgi:application
else
  echo "Cadence & Compliance Insight is running:"
  echo "  on this Mac:      http://localhost:$PORT"
  echo "  for colleagues:   http://$HOST:$PORT"
  echo "  (not encrypted: run ./scripts/setup_https.sh once to switch to HTTPS)"
  echo "Keep this window open (and the Mac awake). Press Ctrl+C to stop."
  .venv/bin/waitress-serve --listen="0.0.0.0:$PORT" --threads=8 insight_site.wsgi:application
fi
