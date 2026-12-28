"""Two firms on one hosted app: a signed-in person of one firm cannot read or change anything of the other,
by any screen route. (The same for two agents over /mcp is in test_mcp_http.py.) Made-up data only.

The routes are read from the app itself, so a route added later is covered without touching this file.
"""
import re
import uuid

import pytest

from ledger import bank, commands as cmd
from test_signin import SITE, enter_code, sign_in, site  # noqa: F401  (site is a fixture)

BODY = {"dry_run": False, "name": "Made-up name", "type": "Expense", "number": "6999", "kind": "vendor", "date": "2026-03-10",
        "reason": "made-up reason", "memo": "made-up memo", "through": "2026-01-31", "active": False, "account": "1000",
        "lines": [{"account": "6200", "debit": "3.00"}, {"account": "1000", "credit": "3.00"}], "items": [], "line_ids": [],
        "statement_date": "2026-02-28", "ending_balance": "4300.00", "as_of": "2026-01-31", "balance": "5000.00",
        "match_text": "MADE UP", "min_confidence": 0.5, "month": "2026-02", "amount": "3.00"}
SAME_FOR_EVERYONE = {"/api/books/{book}/entry-kinds"}     # a fixed list that reads no book at all
QUERY = {"as_of": "2026-12-31", "start": "2026-01-01", "end": "2026-12-31", "year": "2026", "month": "2026-02", "account": "1000"}


def book_routes(app) -> list[tuple[str, str]]:
    """(method, path template) of every route under a book."""
    out = []
    for r in app.routes:
        path = getattr(r, "path", "")
        if "{book}" in path:
            out += [(m, path) for m in sorted(r.methods or ()) if m in ("GET", "POST")]
    return out


@pytest.fixture
def two(conn, site):  # noqa: F811
    """Both firms get a bank line in the inbox and a rule, so every kind of id exists on the other side."""
    for f in (site["a"], site["b"]):
        bank.import_lines(conn, f["firm"], f["book"], f["staff"], "1000", [{"date": "2026-02-10", "amount": "-41.00", "description": f"MADE UP SUPPLY {f['tag']}"}],
                          source=f"made-up statement {f['tag']}", format="rows", sign="as_is")
        f["line"] = str(conn.execute("select id from bank_line where book_id = %s", (f["book"],)).fetchone()[0])
        f["ledger_line"] = str(conn.execute("select l.id from line l join entry e on e.id = l.entry_id where e.book_id = %s limit 1", (f["book"],)).fetchone()[0])
        f["ids"] = {"entry": f["entries"][0], "account": str(f["accounts"]["Rent"]), "contact": str(f["contact"]), "line": f["line"],
                    "rule": str(uuid.uuid4()), "reconciliation": str(uuid.uuid4()), "kind": "check"}
    return site["a"], site["b"]


def state(conn, f) -> tuple:
    """Everything of a firm that a write could have moved."""
    one = lambda sql: conn.execute(sql, (f["firm"],)).fetchone()[0]     # noqa: E731
    return (one("select count(*) from audit_event where firm_id = %s"),
            one("select count(*) from entry e join book b on b.id = e.book_id where b.firm_id = %s"),
            one("select count(*) from account a join book b on b.id = a.book_id where b.firm_id = %s"),
            one("select count(*) from contact c join book b on b.id = c.book_id where b.firm_id = %s"),
            one("select string_agg(l.status, ',') from bank_line l join book b on b.id = l.book_id where b.firm_id = %s"),
            one("select count(*) from entry e join book b on b.id = e.book_id where b.firm_id = %s and e.voided_at is not null"),
            one("select string_agg(coalesce(closed_through::text, '-'), ',') from book where firm_id = %s"))


def fill(path: str, book: str, ids: dict) -> str:
    return re.sub(r"\{(\w+)(:\w+)?\}", lambda m: book if m.group(1) == "book" else ids.get(m.group(1), str(uuid.uuid4())), path)


def strings(v) -> list[str]:
    if isinstance(v, dict):
        return [s for x in v.values() for s in strings(x)]
    if isinstance(v, list):
        return [s for x in v for s in strings(x)]
    return [v] if isinstance(v, str) else []


def leaked(r, other, sent=()) -> bool:
    """Does the answer carry anything of the other firm? Its names all end in its tag. What the request
    itself said (a refusal may quote it back) is not a leak."""
    text = r.text
    for s in sorted(strings(sent) if not isinstance(sent, str) else [sent], key=len, reverse=True):
        text = text.replace(s, "")
    return other["tag"] in text or other["firm_name"] in text


def test_there_are_routes_to_check(site):  # noqa: F811
    routes = book_routes(site["app"])
    assert len(routes) >= 50 and ("GET", "/api/books/{book}/entries/{entry}") in routes and ("POST", "/api/books/{book}/bank/post") in routes


def test_without_a_session_every_route_of_the_app_is_shut(conn, site, two):  # noqa: F811
    """Every route the app has, by every method, with a real book and real ids in the address and no session:
    nothing but the sign-in page, sign-out and the static files answers, and nothing changes. A request that
    looks like this site's own page (its Origin) with another browser's write token gets no further."""
    a, _ = two
    http, token = site["new_browser"](), sign_in(site, "a")["x-ledger-token"]
    before = state(conn, a)
    open_to_all = {("GET", "/login"): 200, ("HEAD", "/login"): 200, ("POST", "/logout"): 200}
    checked = 0
    for r in site["app"].routes:
        path = getattr(r, "path", None)
        if not path or path == "/static":
            continue
        for method in ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"):
            answer = http.request(method, fill(path, a["book"], a["ids"]), params=QUERY, headers={"origin": SITE, "x-ledger-token": token},
                                  **({} if method in ("GET", "HEAD", "OPTIONS") else {"json": BODY}))
            if (method, path) in open_to_all:
                assert answer.status_code == open_to_all[(method, path)], (method, path)
            elif path in ("/login", "/auth/neon", "/logout", "/internal/upkeep"):
                assert answer.status_code in (400, 401, 405), (method, path, answer.status_code)     # no sign-in token, no secret, wrong method
            elif path == "/plaid/webhook":      # closed while the server has no Plaid keys
                assert answer.status_code == (404 if method == "POST" else 405), (method, path, answer.status_code)
            elif path == "/mcp":
                assert answer.status_code == 401 and not answer.content, (method, path)
            elif path.startswith("/.well-known/"):      # a connector's public metadata: addresses, no book data
                assert answer.status_code == (200 if method in ("GET", "HEAD") else 405), (method, path, answer.status_code)
            elif path in ("/oauth/register", "/oauth/token", "/oauth/revoke"):     # posted by programs; nothing here without a code or token
                assert answer.status_code in ((200, 400, 401) if method == "POST" else (405,)), (method, path, answer.status_code)
            elif path == "/download/{token}":   # a tool's one-time link: the link is the key; a made-up one finds nothing
                assert answer.status_code == (404 if method in ("GET", "HEAD") else 405) and b"%PDF" not in answer.content, (method, path)
            elif path in ("/oauth/authorize", "/oauth/allow"):  # signed-in routes: to the sign-in page, or refused
                if method in ("GET", "HEAD"):
                    assert answer.status_code == 303 and answer.headers["location"].startswith("/login?next="), (method, path)
                else:
                    assert answer.status_code == 401, (method, path, answer.status_code)
            elif path in ("/mfa", "/mfa/check", "/mfa/enroll", "/mfa/off", "/mfa/leave"):    # nobody is signing in here: to the sign-in page
                assert answer.status_code in (303, 405) and answer.headers.get("location", "/login").startswith(("/login", "/mfa")), (method, path, answer.status_code)
            elif path == "/bank-link/{id}" and method in ("GET", "HEAD"):
                assert answer.status_code == 303 and answer.headers["location"].startswith("/login?next=%2Fbank-link%2F"), (method, path)
            elif path == "/" and method in ("GET", "HEAD"):
                assert answer.status_code == 303 and answer.headers["location"].startswith("/login?next=%2F%3F"), (method, path)
            else:
                assert answer.status_code == 401 and (method == "HEAD" or answer.json()["signed_out"] is True), (method, path, answer.status_code)
            assert not leaked(answer, a), (method, path)
            assert "set-cookie" not in answer.headers or (path in ("/logout", "/mfa/leave") and '=""' in answer.headers["set-cookie"]), (method, path)   # only sign-out, clearing it
            checked += 1
    # Nothing moved. The one new audit row is the refusal of the empty sign-in token.
    assert checked >= 7 * 60 and state(conn, a)[1:] == before[1:]
    new = [r[0] for r in conn.execute("select action from audit_event where firm_id = %s order by id desc limit %s", (a["firm"], state(conn, a)[0] - before[0]))]
    assert new == ["signin.refused"]
    assert http.get("/static/app.js").status_code == 200 and http.get("/static/index.html").status_code == 200     # the client's files hold no book data


def signed_in_with_a_code(site, person) -> dict:  # noqa: F811
    """Past two-step sign-in, so the bank link routes get as far as asking whose book it is."""
    sign_in(site, "a")
    enter_code(site["browser"], person["user"]["email"])
    return {"origin": SITE, "x-ledger-token": site["browser"].get("/api/session").json()["token"]}


def test_the_other_firms_book_is_not_there_by_any_route(conn, site, two):  # noqa: F811
    a, b = two
    http, ok = site["browser"], signed_in_with_a_code(site, a)
    before = state(conn, a), state(conn, b)
    for ref in (b["book"], b["book_name"]):                 # by id and by name
        for method, path in book_routes(site["app"]):
            url = fill(path, ref, b["ids"])
            r = http.get(url, params=QUERY) if method == "GET" else http.post(url, json=BODY, headers=ok)
            if path in SAME_FOR_EVERYONE:
                assert r.json() == site["browser"].get(fill(path, a["book"], a["ids"])).json()
                continue
            assert r.status_code in (400, 404), (method, url, r.status_code, r.text[:200])
            assert not leaked(r, b, ref) and b["book"] not in r.text.replace(ref, ""), (method, url, r.text[:300])
    assert (state(conn, a), state(conn, b)) == before
    # The list of books, the search in it and the session say nothing of the other firm.
    assert [x["name"] for x in http.get("/api/books").json()] == [a["book_name"]]
    assert http.get("/api/books", params={"text": "Bittern"}).json() == []
    me = http.get("/api/session").json()
    assert me["firm"] == a["firm_name"] and me["hosted"] is True and not leaked(http.get("/api/session"), b)


def test_the_other_firms_rows_are_not_reachable_through_your_own_book(conn, site, two):  # noqa: F811
    """A's own book in the address, B's ids everywhere else: in the path, and inside the body."""
    a, b = two
    http, ok = site["browser"], signed_in_with_a_code(site, a)
    before = state(conn, a), state(conn, b)
    for method, path in book_routes(site["app"]):
        if path.count("{") < 2 or "{kind}" in path:
            continue                                        # nothing but the book in it
        url = fill(path, a["book"], b["ids"])
        r = http.get(url, params=QUERY) if method == "GET" else http.post(url, json=BODY, headers=ok)
        assert r.status_code in (400, 404), (method, url, r.status_code, r.text[:200])
        assert not leaked(r, b), (method, url, r.text[:300])
    book = f"/api/books/{a['book']}"
    theirs = b["ids"]
    in_the_body = [
        ("/entries", {"date": "2026-03-10", "dry_run": False, "lines": [{"account": theirs["account"], "debit": "3.00"}, {"account": "1000", "credit": "3.00"}]}),
        ("/entries", {"date": "2026-03-10", "dry_run": False, "contact": b["staff_name"].replace("Preparer", "Landlord") + " " + b["tag"],
                      "lines": [{"account": "6200", "debit": "3.00", "contact": f"{b['label']} Landlord {b['tag']}"}, {"account": "1000", "credit": "3.00"}]}),
        ("/accounts", {"name": "Under theirs", "type": "Expense", "parent": theirs["account"], "dry_run": False}),
        ("/bank/post", {"dry_run": False, "items": [{"line_id": theirs["line"], "account": "6200"}]}),
        ("/bank/exclude", {"dry_run": False, "line_ids": [theirs["line"]], "reason": "made-up reason"}),
        ("/bank/rules", {"dry_run": False, "match_text": "MADE UP", "account": theirs["account"]}),
        (f"/bank/lines/{a['line']}/match", {"dry_run": False, "ledger_line_id": b["ledger_line"]}),
        (f"/bank/lines/{a['line']}/match", {"dry_run": False, "with_line_ids": [theirs["line"]]}),
        ("/recon/clear", {"dry_run": False, "account": "1000", "line_ids": [b["ledger_line"]]}),
        ("/recon/baseline", {"dry_run": False, "account": "1000", "as_of": "2026-01-31", "balance": "5000.00", "outstanding_line_ids": [b["ledger_line"]]}),
        ("/recon/start", {"dry_run": False, "account": theirs["account"], "statement_date": "2026-02-28", "ending_balance": "1.00"}),
    ]
    for path, body in in_the_body:
        r = http.post(book + path, json=body, headers=ok)
        assert r.status_code in (400, 404), (path, body, r.status_code, r.text[:300])
        assert not leaked(r, b, body), (path, r.text[:300])
    for path, query in (("/entries", {"account": theirs["account"]}), ("/register", {"account": theirs["account"]}),
                        ("/reports/general-ledger", {"start": "2026-01-01", "end": "2026-12-31", "account": theirs["account"]}),
                        ("/recon/status", {"account": theirs["account"]}), ("/bank/lines", {"account": theirs["account"]})):
        r = http.get(book + path, params=query)
        assert r.status_code in (400, 404) and not leaked(r, b), (path, r.status_code, r.text[:300])
    for path, query in (("/entries", {"text": b["tag"]}), ("/contacts", {"text": b["tag"]}), ("/accounts", {"text": b["tag"]}), ("/audit", {})):
        r = http.get(book + path, params=query)
        assert r.status_code == 200 and not leaked(r, b), (path, r.text[:300])
    assert (state(conn, a), state(conn, b)) == before


def test_each_side_sees_its_own_and_the_same_address_means_different_things(conn, site, two):  # noqa: F811
    a, b = two
    one, other = site["browser"], site["new_browser"]()
    ok_a, ok_b = sign_in(site, "a", one), sign_in(site, "b", other)
    for http, mine, theirs in ((one, a, b), (other, b, a)):
        entry = http.get(f"/api/books/{mine['book']}/entries/{mine['entries'][1]}")
        assert entry.status_code == 200 and mine["tag"] in entry.text and not leaked(entry, theirs)
        tb = http.get(f"/api/books/{mine['book']}/reports/trial-balance", params={"as_of": "2026-12-31"})
        assert tb.status_code == 200 and not leaked(tb, theirs)
    # One browser's write token is no use with the other's session, in either firm's book.
    new = {"name": "Crossed", "type": "Expense", "number": "6998", "dry_run": False}
    assert one.post(f"/api/books/{a['book']}/accounts", json=new, headers=ok_b).status_code == 403
    assert other.post(f"/api/books/{a['book']}/accounts", json=new, headers=ok_b).status_code in (400, 404)
    assert one.post(f"/api/books/{a['book']}/accounts", json=new, headers=ok_a).status_code == 200
    who = conn.execute("select e.actor_id, e.firm_id from audit_event e where e.book_id = %s order by e.id desc limit 1", (a["book"],)).fetchone()
    assert who == (a["staff"], a["firm"])
    # A staff member moved to nowhere: turning them off ends what their browser can do at once.
    cli = cmd.add_actor(conn, b["firm"], "system", "cli")
    cmd.set_staff_signin(conn, b["firm"], cli, "Spare Admin", email=f"spare.{b['tag']}@made-up.invalid", role="admin")   # the firm keeps an admin
    cmd.set_staff_signin(conn, b["firm"], cli, b["staff_name"], active=False)
    assert other.get("/api/books").status_code == 401 and one.get("/api/books").status_code == 200
