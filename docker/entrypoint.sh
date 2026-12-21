#!/bin/sh
# Start the app: bring the database's schema up to date, then serve. Any other command runs as given,
# for example: docker compose run --rm app python -m ledger staff --firm "My Firm"
set -e
if [ "$#" -gt 0 ]; then
  exec "$@"
fi
python -m ledger migrate
# The app reads the visitor's address itself (LEDGER_PROXY_HOPS), so the web server's own proxy handling is off.
exec uvicorn ledger.web.app:app --host 0.0.0.0 --port 8000 --no-proxy-headers --no-server-header
