#!/bin/bash
# Back up the database (every account) and the uploaded evidence files.
#   backups/safety-YYYYmmdd-HHMM.sql.gz   and   backups/media-YYYYmmdd-HHMM.tar.gz
# Keeps the last 30 of each. Point BACKUP_DIR (here or in .env) at a second location, e.g. a NAS or external drive.
# On the Ubuntu server it runs every night (pi-safety-backup.timer); on the Mac run it by hand.
set -euo pipefail
umask 077   # backups hold personal data: only the owner may read them
cd "$(dirname "$0")/.."
envval() { grep -E "^$1=" .env 2>/dev/null | head -1 | cut -d= -f2- || true; }
BACKUP_DIR="${BACKUP_DIR:-$(envval BACKUP_DIR)}"
BACKUP_DIR="${BACKUP_DIR:-$(pwd)/backups}"
mkdir -p "$BACKUP_DIR"
if command -v brew >/dev/null 2>&1 && brew --prefix postgresql@16 >/dev/null 2>&1; then
  export PATH="$(brew --prefix postgresql@16)/bin:$PATH"
fi
DB="$(envval POSTGRES_DB)"; DB="${DB:-safety_compliance}"
HOST="$(envval POSTGRES_HOST || true)"
USER_ARG=(); [ -n "$(envval POSTGRES_USER || true)" ] && USER_ARG=(-U "$(envval POSTGRES_USER)")
STAMP="$(date +%Y%m%d-%H%M)"
pg_dump ${HOST:+-h "$HOST"} "${USER_ARG[@]}" "$DB" | gzip > "$BACKUP_DIR/safety-$STAMP.sql.gz"
if [ -d media ]; then tar -czf "$BACKUP_DIR/media-$STAMP.tar.gz" media; fi
for kind in safety media; do
  ls -1t "$BACKUP_DIR"/$kind-*.gz 2>/dev/null | tail -n +31 | while read -r old; do rm -- "$old"; done
done
echo "Backup written to $BACKUP_DIR (stamp $STAMP)"
