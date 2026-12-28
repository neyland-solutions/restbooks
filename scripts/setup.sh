#!/bin/sh
# One command from a fresh copy of this repository to a running app with your firm and your sign-in:
#
#   scripts/setup.sh --firm "My Bookkeeping" --name "Your Name" --email you@example.com
#
# Needs Docker with Compose. Makes .env from .env.example the first time, with a random database password
# and a random key for authenticator secrets (it never prints them), builds and starts Postgres and the app, waits until both are healthy, then makes
# the firm and its first staff member. Safe to run again: nothing is made twice.
set -eu
cd "$(dirname "$0")/.."

firm="" name="" email=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    --firm) firm="$2"; shift 2 ;;
    --name) name="$2"; shift 2 ;;
    --email) email="$2"; shift 2 ;;
    *) echo "Unknown option: $1"; exit 2 ;;
  esac
done
if [ -z "$firm" ] || [ -z "$name" ] || [ -z "$email" ]; then
  echo 'Usage: scripts/setup.sh --firm "My Bookkeeping" --name "Your Name" --email you@example.com'
  exit 2
fi

command -v docker >/dev/null 2>&1 || { echo "Docker is not installed: https://docs.docker.com/get-docker/"; exit 1; }
docker compose version >/dev/null 2>&1 || { echo "Docker Compose v2 is needed (docker compose ...)."; exit 1; }

settings=".env"
if [ ! -f "$settings" ]; then
  key=$(od -An -N24 -tx1 /dev/urandom | tr -d ' \n')
  sed "s/^POSTGRES_PASSWORD=.*/POSTGRES_PASSWORD=$key/" .env.example > "$settings"
  chmod 600 "$settings"
  echo "Made $settings with a random database password. Keep it; never commit it."
fi
# The key authenticator secrets are encrypted with (two-step sign-in). Added once, also to a settings file from before it.
if ! grep -q '^LEDGER_MFA_KEY=.' "$settings"; then
  key=$(head -c 32 /dev/urandom | base64 | tr '+/' '-_' | tr -d '=\n')
  kept=$(grep -v '^LEDGER_MFA_KEY=' "$settings")
  printf '%s\nLEDGER_MFA_KEY=%s\n' "$kept" "$key" > "$settings"
  echo "Added a key for authenticator secrets to $settings. Keep a copy safe, apart from the database backups."
fi

docker compose up -d --build --wait
docker compose exec -T app python -m ledger setup --firm "$firm" --name "$name" --email "$email"

url=$(grep '^LEDGER_BASE_URL=' "$settings" | cut -d= -f2-)
echo
echo "Ready: ${url:-http://localhost:8080}"
if grep -q '^LEDGER_EMAIL_CODES_TO_LOG=1' "$settings"; then
  echo "Sign in with $email. The code is in the app's log:  docker compose logs app | grep 'Sign-in code'"
fi
echo "Two-step sign-in is off until you turn it on: account menu, top right. Firm settings says who needs it."
