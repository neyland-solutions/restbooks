"""The container's health check: the sign-in page answers. The app answers only at LEDGER_BASE_URL's host,
so the request says that host."""
import os
import sys
import urllib.request
from urllib.parse import urlsplit

host = urlsplit(os.environ.get("LEDGER_BASE_URL", "")).netloc or "localhost"
try:
    with urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:8000/login", headers={"Host": host}), timeout=4) as r:
        sys.exit(0 if r.status == 200 else 1)
except Exception:
    sys.exit(1)
