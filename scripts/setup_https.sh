#!/bin/bash
# One-time: switch Safety Compliance Insight to HTTPS (encrypted) on this Mac.
# Installs Caddy, makes this Mac trust Caddy's certificates (asks for your Mac password), and turns on USE_HTTPS.
# Afterwards the address is https://<this-mac>.local:8001 (same port). Run ./scripts/start.sh again.
# To switch back to plain http: set USE_HTTPS=0 in .env and restart.
set -euo pipefail
cd "$(dirname "$0")/.."
say() { printf "\n\033[1m==> %s\033[0m\n" "$1"; }

say "Installing Caddy (Homebrew)"
brew list caddy >/dev/null 2>&1 || brew install caddy

say "Making this Mac trust the app's certificates (you may be asked for your Mac password)"
# "caddy trust" asks a running Caddy for its certificate: start a temporary one, then stop it again.
caddy stop >/dev/null 2>&1 || true
caddy start --config scripts/Caddyfile.setup --adapter caddyfile >/dev/null
for i in $(seq 1 20); do curl -s http://localhost:2019/config/ >/dev/null 2>&1 && break; sleep 0.5; done
curl -sk https://localhost:18443 >/dev/null 2>&1 || true   # makes sure the certificate authority exists
caddy trust
caddy stop >/dev/null 2>&1 || true

PORT="$(grep -E '^PORT=' .env 2>/dev/null | cut -d= -f2)"; PORT="${PORT:-8001}"
HOST="$(scutil --get LocalHostName 2>/dev/null || hostname -s).local"

set_env() {  # set_env KEY VALUE: replace the line in .env, or add it
  if grep -qE "^$1=" .env 2>/dev/null; then
    sed -i '' -E "s|^$1=.*|$1=$2|" .env
  else
    printf '%s=%s\n' "$1" "$2" >> .env
  fi
}
say "Turning on HTTPS in .env"
set_env USE_HTTPS 1
set_env DJANGO_ALLOWED_HOSTS "localhost,127.0.0.1,$HOST"
set_env DJANGO_CSRF_TRUSTED_ORIGINS "https://localhost:$PORT,https://$HOST:$PORT"
set_env SITE_URL "https://$HOST:$PORT"

# (caddy trust made it.) The root certificate colleagues install once on their computer or phone, so the browser trusts the app.
ROOT="$HOME/Library/Application Support/Caddy/pki/authorities/local/root.crt"
[ -f "$ROOT" ] && cp "$ROOT" "Safety Compliance Insight - HTTPS Certificate.crt"

say "Done"
echo "Start the app again:  ./scripts/start.sh"
echo "New address for colleagues:  https://$HOST:$PORT"
echo "Each colleague's computer or phone must trust the certificate once (see README, 'HTTPS'):"
echo "  give them the file 'Safety Compliance Insight - HTTPS Certificate.crt' from this folder."
