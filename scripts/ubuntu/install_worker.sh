#!/bin/bash
# The always-on worker (manage.py cadence_worker: meeting recordings → transcripts) as systemd service
# pi-company-worker, plus ffmpeg (makes recordings seekable and measures them). Called by setup_ubuntu.sh and
# update.sh; safe to run again. Run with sudo from the app folder.
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "Run with sudo: sudo $0"; exit 1; }
cd "$(dirname "$0")/../.."
APP_DIR="$(pwd)"
APP_USER=picompany
APP_HOME=/var/lib/pi-company
if ! command -v ffmpeg >/dev/null; then
  echo "   Installing ffmpeg (recordings)"
  DEBIAN_FRONTEND=noninteractive apt-get install -y -qq ffmpeg >/dev/null
fi
cat > /etc/systemd/system/pi-company-worker.service <<UNIT
[Unit]
Description=Cadence & Compliance Insight: worker (meeting transcripts)
After=network.target postgresql.service
Requires=postgresql.service

[Service]
User=$APP_USER
Group=$APP_USER
WorkingDirectory=$APP_DIR
Environment=HOME=$APP_HOME
ExecStart=$APP_DIR/.venv/bin/python $APP_DIR/manage.py cadence_worker
Restart=always
RestartSec=10
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=full
ProtectHome=true

[Install]
WantedBy=multi-user.target
UNIT
if [ -d /run/systemd/system ]; then
  systemctl daemon-reload
  systemctl enable pi-company-worker.service >/dev/null 2>&1
  systemctl restart pi-company-worker.service
fi
