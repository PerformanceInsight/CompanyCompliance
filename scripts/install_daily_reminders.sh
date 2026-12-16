#!/bin/bash
# Run the expiry reminders every day at 07:00 on this Mac (launchd). If the Mac is asleep at 07:00,
# it runs when the Mac wakes up. Output goes to logs/reminders.log.
# Usage:  ./scripts/install_daily_reminders.sh          (install or update)
#         ./scripts/install_daily_reminders.sh remove   (stop the daily run)
set -euo pipefail
cd "$(dirname "$0")/.."
APP_DIR="$(pwd)"
LABEL=com.simpology.safety-compliance-tracker.reminders
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

launchctl unload "$PLIST" 2>/dev/null || true
if [ "${1:-}" = "remove" ]; then
  rm -f "$PLIST"
  echo "Daily reminders stopped."
  exit 0
fi

mkdir -p "$HOME/Library/LaunchAgents" logs
cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>WorkingDirectory</key><string>$APP_DIR</string>
  <key>ProgramArguments</key>
  <array>
    <string>$APP_DIR/.venv/bin/python</string>
    <string>manage.py</string>
    <string>send_reminders</string>
  </array>
  <key>StartCalendarInterval</key><dict><key>Hour</key><integer>7</integer><key>Minute</key><integer>0</integer></dict>
  <key>StandardOutPath</key><string>$APP_DIR/logs/reminders.log</string>
  <key>StandardErrorPath</key><string>$APP_DIR/logs/reminders.log</string>
</dict>
</plist>
EOF
launchctl load "$PLIST"
echo "Daily reminders scheduled for 07:00. Test now with:  .venv/bin/python manage.py send_reminders --dry-run"
