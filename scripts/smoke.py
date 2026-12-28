"""A running copy of the app, checked from outside the way a person would use it: the sign-in page loads with
its security headers, a code is asked for, read from the server's log and handed in, and the session
reads the firm. Then two-step sign-in is turned on, and from the next run on nothing is served before its code. Standard library only, so it runs anywhere. Used by CI against docker compose; works against any
copy whose codes go to the log (LEDGER_EMAIL_CODES_TO_LOG=1).

    python scripts/smoke.py --base http://localhost:8080 --email you@example.com --logs "docker compose logs app" --authenticator smoke-authenticator.json

The first run signs in without a code, sets an authenticator up and keeps it in the file --authenticator names; a later
run (after a restart, say) signs in with it. Use it only with a made-up person.

Exits 0 when every check passes; otherwise prints which one failed and exits 1.
"""
import argparse
import base64
import hashlib
import hmac
import http.cookiejar
import json
import pathlib
import re
import shlex
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request


def fail(what: str) -> None:
    print(f"FAILED: {what}")
    sys.exit(1)


def app_code(secret: str, step: int) -> str:
    """What an authenticator app shows for this secret during one 30 second step."""
    mac = hmac.new(base64.b32decode(secret + "=" * (-len(secret) % 8)), struct.pack(">Q", step), hashlib.sha1).digest()
    at = mac[-1] & 15
    return f"{(struct.unpack('>I', mac[at:at + 4])[0] & 0x7FFFFFFF) % 1000000:06d}"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True)
    ap.add_argument("--email", required=True)
    ap.add_argument("--staff", help="the staff member's name the session should show")
    ap.add_argument("--logs", required=True, help="a command that prints the server's log")
    ap.add_argument("--authenticator", type=pathlib.Path, required=True, help="file that keeps the made-up person's authenticator between runs")
    a = ap.parse_args()
    base = a.base.rstrip("/")
    jar = http.cookiejar.CookieJar()
    web = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))

    def call(path, form=None, headers=None):
        data = urllib.parse.urlencode(form).encode() if form is not None else None
        req = urllib.request.Request(base + path, data=data, headers={"Origin": base, **(headers or {})} if data else (headers or {}))
        try:
            with web.open(req, timeout=15) as r:
                return r.status, dict(r.headers), r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read().decode("utf-8", "replace")

    status, headers, body = call("/login")
    if status != 200 or "Email me a code" not in body:
        fail(f"the sign-in page (status {status})")
    if "default-src 'self'" not in headers.get("content-security-policy", "") or headers.get("x-frame-options") != "DENY":
        fail("the sign-in page's security headers")
    print("ok  sign-in page with security headers")

    status, _, body = call("/api/books")
    if status != 401:
        fail(f"the API answered without a session (status {status})")
    print("ok  the API needs a session")

    status, _, _ = call("/auth/email/start", {"email": a.email}, {"Origin": "https://another-site.invalid"})
    if status != 403:
        fail(f"a form posted from another site was not refused (status {status})")
    print("ok  forms from another site are refused")

    asked = time.time()
    status, _, body = call("/auth/email/start", {"email": a.email, "next": "/"})
    if status != 200 or "code is on its way" not in body:
        fail(f"asking for a code (status {status})")
    code = None
    for _ in range(20):
        ran = subprocess.run(shlex.split(a.logs), capture_output=True, text=True)
        log = ran.stdout + ran.stderr
        found = re.findall(r"Sign-in code for " + re.escape(a.email.lower()) + r": (\d+)", log)
        if found:
            code = found[-1]
            break
        time.sleep(1)
    if not code:
        fail("no code in the server's log")
    print(f"ok  code written to the log after {time.time() - asked:.1f}s")

    status, _, body = call("/auth/email/check", {"email": a.email, "code": "000000" if code != "000000" else "111111"})
    if status != 400:
        fail(f"a wrong code was not refused (status {status})")
    status, _, body = call("/auth/email/check", {"email": a.email, "code": code, "next": "/"})
    if status != 200:
        fail(f"handing in the right code (status {status})")
    first = not a.authenticator.exists()
    if first:
        if call("/api/books")[0] != 200:
            fail("someone without two-step sign-in did not get in with the emailed code")
        print("ok  signed in without two-step sign-in")
        body = call("/mfa")[2]
        shown = re.search(r"<code>([A-Z2-7 ]+)</code>", body)
        if not shown or "<svg" not in body:
            fail("no authenticator to set up")
        kept = {"secret": shown.group(1).replace(" ", ""), "step": 0}
    else:
        if call("/api/books")[0] != 401 or call("/api/session")[0] != 401:
            fail("the API answered before the authenticator code")
        print("ok  nothing is served before the authenticator code")
        kept = json.loads(a.authenticator.read_text(encoding="utf-8"))
        if "authenticator app" not in body or "<svg" in body:
            fail("the authenticator set up earlier was not asked for")
    while int(time.time()) // 30 <= kept["step"]:       # a code works once: wait for the next one
        time.sleep(1)
    kept["step"] = int(time.time()) // 30
    status, _, body = call("/mfa/enroll" if first else "/mfa/check", {"code": app_code(kept["secret"], kept["step"]), "next": "/"})
    if status != 200 or (first and "recovery codes" not in body):
        fail(f"the authenticator code (status {status})")
    a.authenticator.write_text(json.dumps(kept), encoding="utf-8")
    print("ok  authenticator " + ("set up" if first else "code taken"))
    status, _, body = call("/api/session")
    if status != 200:
        fail(f"the session after signing in (status {status})")
    who = json.loads(body)
    if a.staff and who.get("staff") != a.staff:
        fail("the session is not the staff member who signed in")
    print(f"ok  signed in as {who.get('staff')} of {who.get('firm')}")

    status, _, body = call("/api/books")
    if status != 200:
        fail(f"reading the firm's books (status {status})")
    print("ok  the firm's books read")
    print("All checks passed.")


if __name__ == "__main__":
    main()
