#!/bin/bash
# One-time setup on a Mac: PostgreSQL, Python environment, database, administrator, first account.
# Usage:  ./scripts/setup_mac.sh
# Safe to run next to PI-Cashflow Management: it uses its own database (company_insight) and port (8003).
set -euo pipefail
cd "$(dirname "$0")/.."
PG=postgresql@16

say() { printf "\n\033[1m==> %s\033[0m\n" "$1"; }

if ! command -v brew >/dev/null 2>&1; then
  echo "Homebrew is not installed. Install it first (one line, from https://brew.sh):"
  echo '  /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"'
  echo "Then run this script again."
  exit 1
fi

say "Installing PostgreSQL and Python (Homebrew)"
brew list $PG >/dev/null 2>&1 || brew install $PG
brew list python@3.12 >/dev/null 2>&1 || brew install python@3.12
brew list ffmpeg >/dev/null 2>&1 || brew install ffmpeg   # recordings: makes them seekable and measures them
brew services start $PG
export PATH="$(brew --prefix $PG)/bin:$PATH"
for i in $(seq 1 20); do pg_isready -q -h localhost && break; sleep 1; done

say "Creating the company_insight database"
createdb -h localhost company_insight 2>/dev/null || echo "(database already exists)"

say "Creating the Python environment"
PY="$(brew --prefix python@3.12)/bin/python3.12"
[ -d .venv ] || "$PY" -m venv .venv
.venv/bin/pip install --upgrade pip -q
.venv/bin/pip install -r requirements.txt -q

if [ ! -f .env ]; then
  say "Writing .env"
  PORT=8003
  HOST="$(scutil --get LocalHostName 2>/dev/null || hostname -s).local"
  IP="$(ipconfig getifaddr en0 2>/dev/null || true)"
  SECRET="$(.venv/bin/python -c 'import secrets;print(secrets.token_urlsafe(50))')"
  HOSTS="localhost,127.0.0.1,$HOST${IP:+,$IP}"
  ORIGINS="http://localhost:$PORT,http://$HOST:$PORT${IP:+,http://$IP:$PORT}"
  sed -e "s|^DJANGO_SECRET_KEY=.*|DJANGO_SECRET_KEY=$SECRET|" \
      -e "s|^DJANGO_ALLOWED_HOSTS=.*|DJANGO_ALLOWED_HOSTS=$HOSTS|" \
      -e "s|^DJANGO_CSRF_TRUSTED_ORIGINS=.*|DJANGO_CSRF_TRUSTED_ORIGINS=$ORIGINS|" \
      -e "s|^POSTGRES_USER=.*|POSTGRES_USER=$(whoami)|" .env.example > .env
fi

say "Setting up tables (shared, then every account)"
.venv/bin/python manage.py migrate_schemas --shared
.venv/bin/python manage.py migrate_schemas --tenant
.venv/bin/python manage.py refresh_default_roles >/dev/null 2>&1 || true
.venv/bin/python manage.py collectstatic --noinput -v0

if ! .venv/bin/python manage.py shell -c "from accounts.models import User; import sys; sys.exit(0 if User.objects.filter(is_superuser=True).exists() else 1)"; then
  say "Create your system administrator login"
  .venv/bin/python manage.py createsuperuser
fi

if ! .venv/bin/python manage.py shell -c "from accounts.models import Account; import sys; sys.exit(0 if Account.objects.exists() else 1)"; then
  say "Creating the first account: Simpology"
  ADMIN="$(.venv/bin/python manage.py shell -c "from accounts.models import User; print(User.objects.filter(is_superuser=True).order_by('id').first().username)")"
  .venv/bin/python manage.py create_account "Simpology" --schema simpology \
      --company "Simpology Solutions (Pty) Ltd" --admin "$ADMIN"
fi

say "Done. Start the app with:  ./scripts/start.sh"
echo "Daily jobs (alerts, clean-up): set EMAIL_HOST etc. in .env, then run ./scripts/install_daily_jobs.sh"
