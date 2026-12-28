import base64
import os

import pytest

# Tests never reach a hosted database or run as the hosted app by accident: whatever the shell that started
# them has set, the hosting settings are gone before any test module imports the web app (which builds
# itself from the environment when it sees a hosted database address).
for _name in ("LEDGER_DATABASE_URL", "LEDGER_NEON_AUTH_URL", "LEDGER_BASE_URL", "LEDGER_MCP_HTTP", "CRON_SECRET", "VERCEL",
              "LEDGER_SMTP_HOST", "LEDGER_SMTP_FROM", "LEDGER_SMTP_USER", "LEDGER_SMTP_PORT", "LEDGER_SMTP_SECURITY",
              "LEDGER_EMAIL_CODES_TO_LOG", "LEDGER_OIDC_ISSUER", "LEDGER_OIDC_CLIENT_ID", "LEDGER_OIDC_LABEL",
              "LEDGER_SMTP_PASSWORD", "LEDGER_OIDC_CLIENT_SECRET",
              "PLAID_CLIENT_ID", "PLAID_" + "SECRET", "PLAID_ENV", "LEDGER_FEED_KEY"):   # never a real Plaid account
    os.environ.pop(_name, None)
# Every hosted sign-in ends with an authenticator code, so the hosted app needs a key: a made-up one.
MFA_KEY = base64.urlsafe_b64encode(b"made-up-mfa-key-for-tests-000001").decode()
os.environ["LEDGER_MFA_KEY"] = MFA_KEY


@pytest.fixture(scope="session")
def conn(tmp_path_factory):
    """A throwaway Postgres with the schema applied. Made-up data only: no client data in tests."""
    mp = pytest.MonkeyPatch()
    mp.delenv("LEDGER_DATABASE_URL", raising=False)
    mp.setenv("LEDGER_DEV_HOME", str(tmp_path_factory.mktemp("ledger")))
    from ledger import db
    c = db.connect()
    db.migrate(c, reset=True)
    yield c
    c.close()
    mp.undo()


@pytest.fixture
def firm(conn):
    """A fresh firm and staff member per test, so tests do not see each other's books."""
    import uuid
    from ledger import commands as cmd
    firm_id = cmd.create_firm(conn, f"Test firm {uuid.uuid4().hex[:8]}")
    actor_id = cmd.add_actor(conn, firm_id, "staff", "Test Preparer")
    return firm_id, actor_id


@pytest.fixture
def books(conn, firm):
    """A calendar-year book with a small chart of accounts."""
    from ledger import commands as cmd
    firm_id, actor = firm
    b = cmd.create_book(conn, firm_id, actor, "Sample Dental PLLC")
    for name, typ, num in [("Checking", "Bank", "1000"), ("Card", "Credit Card", "2100"),
                           ("Loan", "Long Term Liability", "2500"), ("Owner Capital", "Equity", "3000"),
                           ("Patient Revenue", "Income", "4000"), ("Supplies", "Expense", "6100"),
                           ("Payroll Expenses", "Expense", "6500"), ("Interest Income", "Other Income", "7000")]:
        cmd.add_account(conn, firm_id, b, actor, name, typ, number=num)
    cmd.add_account(conn, firm_id, b, actor, "Wages", "Expense", parent="Payroll Expenses", number="6510")
    return firm_id, b, actor
