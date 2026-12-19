#!/bin/bash
# Update Compliance Insight on the Ubuntu server to the latest version on GitHub.
# Run as yourself (not with sudo) from the app folder:  ./scripts/ubuntu/update.sh
# It backs up first, then pulls, installs new packages, updates the tables and restarts the app (about a minute).
set -euo pipefail
cd "$(dirname "$0")/../.."
APP_DIR="$(pwd)"
APP_USER=picompany
manage() { sudo -u "$APP_USER" -H env HOME=/var/lib/pi-company "$APP_DIR/.venv/bin/python" "$APP_DIR/manage.py" "$@"; }
say() { printf "\n\033[1m==> %s\033[0m\n" "$1"; }

say "Backup before the update"
sudo -u "$APP_USER" -H "$APP_DIR/scripts/backup.sh"
say "Getting the latest version (branch main)"
git fetch origin
if [ "$(git rev-parse --abbrev-ref HEAD)" != "main" ]; then
  echo "This copy was on branch $(git rev-parse --abbrev-ref HEAD); switching to main."
  git checkout main 2>/dev/null || git checkout -b main origin/main
fi
git pull --ff-only origin main
.venv/bin/python scripts/env_fixes.py
say "New Python packages (if any)"
.venv/bin/pip install -q -r requirements.txt
say "Updating tables"
manage migrate_schemas --shared -v0
manage migrate_schemas --tenant -v0
manage refresh_default_roles >/dev/null
manage collectstatic --noinput -v0
say "Restarting"
sudo systemctl daemon-reload  # picks up changed service or timer files, so systemd doesn't warn about them
sudo systemctl restart pi-company
sudo "$APP_DIR/scripts/ubuntu/install_worker.sh"   # the worker (transcripts) and ffmpeg; restarts the worker
sleep 2
systemctl is-active --quiet pi-company && echo "Running: $(git log -1 --format='%h %s')" \
  || { echo "The app did not start: see  journalctl -u pi-company -n 50"; exit 1; }
systemctl is-active --quiet pi-company-worker \
  || echo "The worker did not start: see  journalctl -u pi-company-worker -n 50"
grep -qE '^EMAIL_HOST=.+' .env \
  || echo "Emails are NOT sent: EMAIL_HOST is empty in $APP_DIR/.env. Fill in the EMAIL_ lines, restart, then run: .venv/bin/python manage.py check_email you@example.com"
