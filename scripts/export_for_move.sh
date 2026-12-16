#!/bin/bash
# Pack up everything needed to move Cadence & Compliance Insight to another computer (e.g. the Ubuntu server):
#   move-YYYYmmdd-HHMM/insight.dump      the database (every account), without Mac user names
#   move-YYYYmmdd-HHMM/media.tar.gz     the uploaded documents
#   move-YYYYmmdd-HHMM/settings.env     the email and app settings from .env (no database or secret key)
# Usage (on the Mac, with the app stopped):  ./scripts/export_for_move.sh
# Then copy the folder to the server and run:  sudo ./scripts/ubuntu/setup_ubuntu.sh <name> --restore <folder>
set -euo pipefail
cd "$(dirname "$0")/.."
if command -v brew >/dev/null 2>&1 && brew --prefix postgresql@16 >/dev/null 2>&1; then
  export PATH="$(brew --prefix postgresql@16)/bin:$PATH"
fi
envval() { grep -E "^$1=" .env 2>/dev/null | head -1 | cut -d= -f2- || true; }
DB="$(envval POSTGRES_DB)"; DB="${DB:-company_insight}"
OUT="move-$(date +%Y%m%d-%H%M)"
mkdir -p "$OUT"
echo "==> Database"
HOST="$(envval POSTGRES_HOST || true)"
USER_ARG=(); [ -n "$(envval POSTGRES_USER || true)" ] && USER_ARG=(-U "$(envval POSTGRES_USER)")
pg_dump ${HOST:+-h "$HOST"} "${USER_ARG[@]}" --format=custom --no-owner --no-acl "$DB" > "$OUT/insight.dump"
echo "==> Uploaded documents"
if [ -d media ]; then tar -czf "$OUT/media.tar.gz" media; else tar -czf "$OUT/media.tar.gz" --files-from /dev/null; fi
echo "==> Settings (email, app name, support address, security)"
grep -E '^(APP_NAME|EXPIRING_SOON_DAYS|EMAIL_[A-Z_]+|DEFAULT_FROM_EMAIL|SUPPORT_EMAIL|LOCKOUT_[A-Z]+|SESSION_[A-Z]+|PASSWORD_RESET_HOURS|TWO_FACTOR_REMEMBER_DAYS|REQUIRE_2FA_FOR_SYSTEM_ADMINISTRATORS)=' \
  .env > "$OUT/settings.env" 2>/dev/null || true
chmod 600 "$OUT/settings.env"
du -sh "$OUT"/* | sed 's/^/   /'
echo
echo "Done: $OUT"
echo "It holds personal data and the email password: copy it to the server directly (USB stick or scp),"
echo "not by email or a shared folder, and delete the copies once the server is running."
