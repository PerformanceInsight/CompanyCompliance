#!/bin/bash
# Install Compliance Insight on an Ubuntu 24.04 server, as an always-on service with HTTPS.
#
#   sudo ./scripts/ubuntu/setup_ubuntu.sh <server-name>                        a new, empty installation
#   sudo ./scripts/ubuntu/setup_ubuntu.sh <server-name> --port 8003            on its own port (server shared with other apps)
#   sudo ./scripts/ubuntu/setup_ubuntu.sh <server-name> --restore <folder>     with the data from the Mac
#
# <server-name> is the name colleagues type, e.g. insight.simpology.local, set up in the office DNS or router,
# or the server's IP address. With --port the app is https://<server-name or IP>:<port> and needs no DNS entry
# (check free ports first with: sudo ss -ltnp). Without it the app takes the usual HTTPS port 443.
# <folder> is what ./scripts/export_for_move.sh made on the Mac (insight.dump, media.tar.gz, settings.env).
# Run it from the app folder, ideally /opt/pi-company-insight. Safe to run again: it skips what is done.
#
# What it sets up:
#   - packages: PostgreSQL 16, Python 3.12, Caddy (HTTPS), ffmpeg (recordings), firewall
#   - a system user "picompany" that runs the app; it may write only media/, logs/, backups/ and staticfiles/
#   - the database company_insight (owned by picompany, reached through the local socket, no password)
#   - .env with a new secret key and the server's name and address
#   - systemd: pi-company (the app, starts with the server), pi-company-worker (meeting transcripts),
#     daily jobs at 07:00, backups at 22:30
#   - Caddy on ports 80 and 443 with its own certificate authority; http://<server-name>/certificate hands out
#     the certificate colleagues install once
#   - firewall (ufw): only SSH, 80 and 443 open, plus Remote Desktop (3389) if it is in use;
#     more with UFW_EXTRA_PORTS="5900/tcp ..." before sudo, or later with: sudo ufw allow <port>
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "Run with sudo: sudo $0 $*"; exit 1; }
cd "$(dirname "$0")/../.."
APP_DIR="$(pwd)"
APP_USER=picompany
APP_HOME=/var/lib/pi-company
APP_PORT=18003
DB=company_insight
OWNER="${SUDO_USER:-root}"          # owns the code and runs git pull; the app itself runs as $APP_USER

NAME="${1:-}"
[ -n "$NAME" ] && [ "${NAME:0:1}" != "-" ] || { sed -n '2,8p' "$0"; exit 1; }
shift
RESTORE=""
WEB_PORT=443
while [ $# -gt 0 ]; do
  case "$1" in
    --restore) RESTORE="$(cd "${2:?--restore needs the folder made by export_for_move.sh}" && pwd)"; shift 2
      for f in insight.dump media.tar.gz; do [ -f "$RESTORE/$f" ] || { echo "$RESTORE/$f is missing"; exit 1; }; done ;;
    --port) WEB_PORT="${2:?--port needs a number, e.g. --port 8003}"; shift 2
      [[ "$WEB_PORT" =~ ^[0-9]+$ ]] || { echo "--port needs a number"; exit 1; } ;;
    *) echo "Unknown option $1"; sed -n '2,11p' "$0"; exit 1 ;;
  esac
done
IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
[ "$NAME" = "$IP" ] && IP=""                          # the name is the IP address itself
SUFFIX=""; [ "$WEB_PORT" = 443 ] || SUFFIX=":$WEB_PORT"  # in addresses: https://name:8003
# a port another program already listens on (only checked on a first install: a re-run finds the app itself)
port_taken() { python3 -c 'import socket,sys; s=socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
try: s.bind(("0.0.0.0", int(sys.argv[1])))
except OSError: sys.exit(0)
sys.exit(1)' "$1"; }
if ! [ -f /etc/systemd/system/pi-company.service ]; then
  for port in $WEB_PORT $APP_PORT; do
    if [ "$port" != 443 ] && port_taken "$port"; then
      echo "Port $port is already in use on this server:"
      command -v ss >/dev/null && ss -ltnp "( sport = :$port )" 2>/dev/null | tail -n +2
      echo "Choose a free port with --port (list the ports in use with: sudo ss -ltnp)."; exit 1
    fi
  done
fi
say() { printf "\n\033[1m==> %s\033[0m\n" "$1"; }
as_app() { sudo -u "$APP_USER" -H env HOME="$APP_HOME" "$@"; }
manage() { as_app "$APP_DIR/.venv/bin/python" "$APP_DIR/manage.py" "$@"; }
HAVE_SYSTEMD=0; [ -d /run/systemd/system ] && HAVE_SYSTEMD=1

say "Time zone: Africa/Johannesburg"
if [ $HAVE_SYSTEMD = 1 ]; then timedatectl set-timezone Africa/Johannesburg; fi

say "Installing packages (PostgreSQL, Python, Caddy, firewall)"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq postgresql python3 python3-venv git curl gnupg ufw fonts-dejavu fonts-liberation ffmpeg >/dev/null
if ! command -v caddy >/dev/null; then
  curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/gpg.key \
    | gpg --dearmor --yes -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
  curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt > /etc/apt/sources.list.d/caddy-stable.list
  chmod o+r /usr/share/keyrings/caddy-stable-archive-keyring.gpg /etc/apt/sources.list.d/caddy-stable.list
  apt-get update -qq && apt-get install -y -qq caddy >/dev/null
fi

say "System user $APP_USER"
id "$APP_USER" >/dev/null 2>&1 || useradd --system --user-group --home-dir "$APP_HOME" --create-home \
  --shell /usr/sbin/nologin "$APP_USER"
mkdir -p "$APP_HOME" && chown "$APP_USER:$APP_USER" "$APP_HOME"
if ! sudo -u "$APP_USER" test -r "$APP_DIR/manage.py"; then
  echo "The user $APP_USER cannot read $APP_DIR (a home folder is private on Ubuntu)."
  echo "Put the app in /opt/pi-company-insight (see README) and run this again from there."
  exit 1
fi
for d in media logs backups staticfiles; do mkdir -p "$APP_DIR/$d"; chown -R "$APP_USER:$APP_USER" "$APP_DIR/$d"; done
chmod 750 "$APP_DIR/media" "$APP_DIR/backups" "$APP_DIR/logs"   # documents and backups: personal data

say "Database $DB"
[ $HAVE_SYSTEMD = 1 ] && systemctl enable --now postgresql >/dev/null
for i in $(seq 1 20); do sudo -u postgres pg_isready -q && break; sleep 1; done
sudo -u postgres psql -tAc "SELECT 1 FROM pg_roles WHERE rolname='$APP_USER'" | grep -q 1 \
  || sudo -u postgres createuser "$APP_USER"
NEW_DB=0
if ! sudo -u postgres psql -tAc "SELECT 1 FROM pg_database WHERE datname='$DB'" | grep -q 1; then
  sudo -u postgres createdb -O "$APP_USER" "$DB"; NEW_DB=1
fi

say "Python environment"
[ -d .venv ] || sudo -u "$OWNER" python3 -m venv .venv
sudo -u "$OWNER" .venv/bin/pip install -q --upgrade pip
sudo -u "$OWNER" .venv/bin/pip install -q -r requirements.txt

set_env() {  # set_env KEY VALUE: replace the line in .env, or add it (any characters in VALUE, e.g. a password)
  python3 - "$1" "$2" <<'PY'
import sys, pathlib
key, value = sys.argv[1], sys.argv[2]
p = pathlib.Path(".env"); lines = p.read_text().splitlines()
for i, line in enumerate(lines):
    if line.startswith(key + "="):
        lines[i] = f"{key}={value}"; break
else:
    lines.append(f"{key}={value}")
p.write_text("\n".join(lines) + "\n")
PY
}
if [ ! -f .env ]; then
  say "Writing .env"
  cp .env.example .env
  set_env DJANGO_SECRET_KEY "$(python3 -c 'import secrets;print(secrets.token_urlsafe(50))')"
fi
set_env POSTGRES_DB "$DB"
set_env POSTGRES_USER "$APP_USER"
set_env POSTGRES_HOST ""                       # local socket: no password needed
set_env POSTGRES_PASSWORD ""
set_env USE_HTTPS 1
set_env PORT "$WEB_PORT"
set_env DJANGO_ALLOWED_HOSTS "$NAME${IP:+,$IP},localhost,127.0.0.1"
set_env DJANGO_CSRF_TRUSTED_ORIGINS "https://$NAME$SUFFIX${IP:+,https://$IP$SUFFIX}"
set_env SITE_URL "https://$NAME$SUFFIX"
if [ -n "$RESTORE" ] && [ -f "$RESTORE/settings.env" ]; then
  say "Email and app settings from the Mac"
  while IFS='=' read -r key value; do
    [ -n "$key" ] && set_env "$key" "$value" && echo "   $key"
  done < "$RESTORE/settings.env"
fi
chown "$OWNER:$APP_USER" .env && chmod 640 .env   # holds the secret key and email password

if [ -n "$RESTORE" ]; then
  if [ $NEW_DB = 1 ]; then
    say "Restoring the database from the Mac"
    install -m 644 "$RESTORE/insight.dump" /tmp/pi-company-restore.dump
    as_app pg_restore --no-owner --no-acl --role="$APP_USER" -d "$DB" /tmp/pi-company-restore.dump
    rm -f /tmp/pi-company-restore.dump
    say "Restoring the uploaded documents"
    tar -xzf "$RESTORE/media.tar.gz" -C "$APP_DIR"
    chown -R "$APP_USER:$APP_USER" "$APP_DIR/media" && chmod -R o-rwx "$APP_DIR/media"
  else
    echo "The database already exists, so nothing was restored. To restore again, first remove it:"
    echo "  sudo systemctl stop pi-company && sudo -u postgres dropdb $DB"
  fi
fi

say "Setting up tables (shared, then every account)"
manage migrate_schemas --shared -v0
manage migrate_schemas --tenant -v0
manage refresh_default_roles >/dev/null
manage collectstatic --noinput -v0

if ! manage shell -v 0 -c "from accounts.models import User; import sys; sys.exit(0 if User.objects.filter(is_superuser=True).exists() else 1)"; then
  say "Create your system administrator login"
  manage createsuperuser
  manage shell -v 0 -c "from accounts.models import User; import sys; sys.exit(0 if User.objects.filter(is_superuser=True).exists() else 1)" \
    || { echo "No administrator login yet: run this script again in a terminal to create one."; exit 1; }
fi
if ! manage shell -v 0 -c "from accounts.models import Account; import sys; sys.exit(0 if Account.objects.exists() else 1)"; then
  ADMIN="$(manage shell -v 0 -c "from accounts.models import User; print(User.objects.filter(is_superuser=True).order_by('id').first().username)")"
  say "Creating the first account: Simpology"
  manage create_account "Simpology" --schema simpology --company "Simpology Solutions (Pty) Ltd" --admin "$ADMIN"
fi

say "Services: the app, the worker, daily jobs (07:00) and backups (22:30)"
cat > /etc/systemd/system/pi-company.service <<EOF
[Unit]
Description=Compliance Insight
After=network.target postgresql.service
Requires=postgresql.service

[Service]
User=$APP_USER
Group=$APP_USER
WorkingDirectory=$APP_DIR
Environment=HOME=$APP_HOME
ExecStart=$APP_DIR/.venv/bin/waitress-serve --listen=127.0.0.1:$APP_PORT --threads=8 --trusted-proxy=127.0.0.1 "--trusted-proxy-headers=x-forwarded-for x-forwarded-proto x-forwarded-host" insight_site.wsgi:application
Restart=on-failure
RestartSec=5
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=full
ProtectHome=true

[Install]
WantedBy=multi-user.target
EOF
job() {  # job NAME DESCRIPTION WHEN COMMAND
  cat > "/etc/systemd/system/$1.service" <<EOF
[Unit]
Description=$2
After=postgresql.service

[Service]
Type=oneshot
User=$APP_USER
Group=$APP_USER
WorkingDirectory=$APP_DIR
Environment=HOME=$APP_HOME
ExecStart=$4
EOF
  cat > "/etc/systemd/system/$1.timer" <<EOF
[Unit]
Description=$2 ($3)

[Timer]
OnCalendar=*-*-* $3
Persistent=true

[Install]
WantedBy=timers.target
EOF
}
job pi-company-daily "Compliance Insight: daily jobs" 07:00:00 \
  "$APP_DIR/.venv/bin/python $APP_DIR/manage.py daily_jobs"
job pi-company-backup "Compliance Insight: backup" 22:30:00 "$APP_DIR/scripts/backup.sh"
if [ $HAVE_SYSTEMD = 1 ]; then
  systemctl daemon-reload
  systemctl enable --now pi-company.service pi-company-daily.timer pi-company-backup.timer >/dev/null
  systemctl restart pi-company.service
fi
"$APP_DIR/scripts/ubuntu/install_worker.sh"

say "HTTPS (Caddy)"
mkdir -p /etc/caddy/conf.d /etc/caddy/pi-company
# Another PI app on this server (e.g. Safety Compliance Insight) may already answer on the server's IP address.
# Two apps can't share it, so this one is then reached by its name only.
SITE_IP="$IP"
if [ "$WEB_PORT" = 443 ] && [ -n "$IP" ] && grep -ls -- "$IP" /etc/caddy/conf.d/*.caddy 2>/dev/null | grep -qv pi-company.caddy; then
  SITE_IP=""
  echo "   Another app already uses https://$IP, so this one is reached as https://$NAME only."
fi
cat > /etc/caddy/conf.d/pi-company.caddy <<EOF
# Compliance Insight (written by scripts/ubuntu/setup_ubuntu.sh)
https://$NAME$SUFFIX${SITE_IP:+, https://$SITE_IP$SUFFIX} {
	tls internal
	encode gzip
	# also here: browsers that upgrade http:// to https:// on their own still get the certificate
	handle /certificate {
		root * /etc/caddy/pi-company
		rewrite * /root.crt
		header Content-Disposition "attachment; filename=\"Insight - HTTPS Certificate.crt\""
		file_server
	}
	handle {
		reverse_proxy 127.0.0.1:$APP_PORT
	}
}
EOF
if [ "$WEB_PORT" = 443 ]; then   # on its own port the certificate is at https://<name>:<port>/certificate
  cat >> /etc/caddy/conf.d/pi-company.caddy <<EOF
http://$NAME${SITE_IP:+, http://$SITE_IP} {
	# the certificate colleagues install once, so their browser trusts the app
	handle /certificate {
		root * /etc/caddy/pi-company
		rewrite * /root.crt
		header Content-Disposition "attachment; filename=\"Insight - HTTPS Certificate.crt\""
		file_server
	}
	handle {
		redir https://{host}{uri} permanent
	}
}
EOF
fi
if ! grep -q "import conf.d/\*" /etc/caddy/Caddyfile 2>/dev/null; then
  if grep -q "The Caddyfile is an easy way" /etc/caddy/Caddyfile 2>/dev/null || [ ! -s /etc/caddy/Caddyfile ]; then
    printf '# Sites live in /etc/caddy/conf.d/\nimport conf.d/*.caddy\n' > /etc/caddy/Caddyfile
  else
    printf '\nimport conf.d/*.caddy\n' >> /etc/caddy/Caddyfile
  fi
fi
caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile >/dev/null 2>&1 \
  || { caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile; exit 1; }
ROOT_CRT=/var/lib/caddy/.local/share/caddy/pki/authorities/local/root.crt
if [ $HAVE_SYSTEMD = 1 ]; then
  systemctl enable caddy >/dev/null; systemctl reload-or-restart caddy
  for _ in $(seq 1 30); do
    curl -sk --resolve "$NAME:$WEB_PORT:127.0.0.1" "https://$NAME$SUFFIX/login/" >/dev/null 2>&1 && [ -f "$ROOT_CRT" ] && break
    sleep 1
  done
fi
if [ -f "$ROOT_CRT" ]; then
  install -m 644 "$ROOT_CRT" /etc/caddy/pi-company/root.crt
  install -m 644 "$ROOT_CRT" "$APP_DIR/Insight - HTTPS Certificate.crt"
fi

if [ "${UFW:-1}" = 1 ] && command -v ufw >/dev/null && [ $HAVE_SYSTEMD = 1 ]; then
  say "Firewall: SSH, 80 and 443 (and Remote Desktop if in use)"
  ufw allow 22/tcp >/dev/null; ufw allow 80/tcp >/dev/null; ufw allow 443/tcp >/dev/null; ufw allow "$WEB_PORT/tcp" >/dev/null   # 22 = SSH, even when OpenSSH is not installed yet
  # keep Remote Desktop (xrdp or Ubuntu's own desktop sharing) working if the server uses it
  if ss -ltn 2>/dev/null | grep -q ':3389 '; then ufw allow 3389/tcp >/dev/null; echo "   Remote Desktop (3389) kept open"; fi
  for port in ${UFW_EXTRA_PORTS:-}; do ufw allow "$port" >/dev/null; echo "   $port opened"; done
  ufw --force enable >/dev/null
fi

say "Done"
echo "Address for colleagues:   https://$NAME$SUFFIX${SITE_IP:+   (or https://$SITE_IP$SUFFIX)}"
if [ "$WEB_PORT" = 443 ]; then
  echo "Certificate for their computers and phones (once):   http://$NAME/certificate"
else
  echo "Certificate (once, if their computer doesn't trust this server's other apps yet):   https://$NAME$SUFFIX/certificate"
fi
echo "Check:    systemctl status pi-company     Logs:  journalctl -u pi-company  and  $APP_DIR/logs/"
echo "Email:    sudo -u $APP_USER $APP_DIR/.venv/bin/python $APP_DIR/manage.py check_email you@example.com"
grep -qE '^EMAIL_HOST=.+' .env \
  || echo "Emails are NOT sent yet: fill in the EMAIL_ lines in $APP_DIR/.env, restart pi-company and pi-company-worker, then run the Email check above."
echo "Updates:  ./scripts/ubuntu/update.sh"
[ $HAVE_SYSTEMD = 1 ] || echo "(No systemd here: services, Caddy and the firewall were written but not started.)"
