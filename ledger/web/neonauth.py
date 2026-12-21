"""Neon Auth (Managed Better Auth), the provider side of sign-in: checking the short-lived JWT the browser
brings back after signing in with Google or with a code sent to the person's email. No database in here.
Ported from practice management (pm/web/neonauth.py, with the two helpers it took from pm/web/oidc.py).

The browser talks to Neon Auth through Neon's own client (static/neon-auth.bundle.js) and then hands this
server one JWT. What Neon documents about that token (docs/auth/guides/plugins/jwt):

- signed with EdDSA (Ed25519); the public keys are at <auth URL>/.well-known/jwks.json
- 'iss' and 'aud' are both the ORIGIN of the auth URL (scheme and host, no path)
- it expires 15 minutes after it was issued
- it carries 'sub' (the id of the row in neon_auth.user), 'email' and 'emailVerified', and nothing about
  how the person signed in

So the token proves which Neon Auth user this is, not that anyone proved the address: Neon Auth can be set
to let anyone make an account with an email and a password. That last part is checked in the database
(signin.neon_verified_identity) before any staff member is matched.

Signatures and claims are checked by PyJWT (with cryptography); nothing here does its own crypto. Tokens
are never logged or put in an error message.
"""
import threading
import time
from urllib.parse import urlsplit

import httpx
import jwt

ALGORITHM = "EdDSA"           # the only one accepted, whatever the token's header says
MAX_TOKEN_CHARS = 4096        # a real one is well under 1,000
KEY_REFETCH_SECONDS = 60      # an unknown key id fetches the keys again at most this often
LEEWAY_SECONDS = 120


class SignInError(Exception):
    """Sign-in could not be completed. reason is a short code for the audit trail."""

    def __init__(self, reason: str, detail: str = ""):
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason, self.detail = reason, detail


def origin(url: str) -> str:
    """Scheme and host of an address, the way a browser writes an origin. An address that cannot be read
    (a port that is not a number, a broken bracket) gives "", which is no site's origin: the Origin and
    Referer headers of a request come through here, and whatever a client puts in them must end in a
    plain refusal, never in an error."""
    try:
        parts = urlsplit(url or "")
        port = parts.port
    except ValueError:
        return ""
    return f"{parts.scheme.lower()}://{(parts.hostname or '').lower()}" + (f":{port}" if port else "")


def _ed25519(key: dict) -> bool:
    return key.get("kty") == "OKP" and key.get("crv") == "Ed25519" and key.get("alg", ALGORITHM) == ALGORITHM


class KeySet:
    """Neon Auth's published signing keys, by key id. fetch returns the JWKS document. Keys are cached; a
    key id not in the cache makes one fresh fetch (keys rotate), at most every refetch_seconds: anyone can
    hand in a token, and a stream of made-up key ids must not become a stream of requests to Neon Auth."""

    def __init__(self, fetch, refetch_seconds: float = 0, accept=None):
        self._fetch, self._wait = fetch, refetch_seconds
        self._accept = accept or _ed25519        # which published keys are taken; Neon Auth signs with Ed25519 only
        self._lock = threading.RLock()
        self._keys = None           # kid -> jwt.PyJWK
        self._fetched_at = 0.0

    def _load(self) -> None:
        found = {}
        doc = self._fetch()
        for k in (doc.get("keys") if isinstance(doc, dict) else None) or []:
            try:
                if isinstance(k, dict) and k.get("use", "sig") == "sig" and k.get("kid") and self._accept(k):
                    found[k["kid"]] = jwt.PyJWK.from_dict(k)
            except jwt.PyJWTError:
                continue    # a key this library cannot use; skip it
        self._keys, self._fetched_at = found, time.monotonic()

    def get(self, kid: str):
        with self._lock:
            if self._keys is None:
                self._load()
            elif kid not in self._keys and time.monotonic() - self._fetched_at >= self._wait:
                # The wait starts when the fetch is tried, not when it works: while Neon Auth cannot be
                # reached, made-up key ids must not each become a request that hangs until it times out.
                self._fetched_at = time.monotonic()
                self._load()
            key = self._keys.get(kid)
        if key is None:
            raise SignInError("invalid_token", "signed with a key the provider does not publish")
        return key


class Verifier:
    """One Neon Auth instance, named by its base URL. http is an httpx.Client; tests pass one wired to a fake."""

    def __init__(self, base_url: str, http: httpx.Client | None = None):
        self.base_url = base_url.rstrip("/")
        self.issuer = origin(self.base_url)                 # also the audience
        self.jwks_url = self.base_url + "/.well-known/jwks.json"
        self.http = http or httpx.Client(timeout=10, follow_redirects=False)
        self._keys = KeySet(self._jwks, refetch_seconds=KEY_REFETCH_SECONDS)

    def __repr__(self):
        return f"Verifier({self.base_url!r})"

    def _jwks(self) -> dict:
        try:
            r = self.http.get(self.jwks_url)
            r.raise_for_status()
            return r.json()
        except (httpx.HTTPError, ValueError) as e:
            raise SignInError("provider_unreachable", f"keys: {type(e).__name__}") from None

    def verify(self, token: str) -> dict:
        """The token's claims, once its signature (Ed25519, a key Neon Auth publishes), issuer, audience
        and times all check out. Raises SignInError('invalid_token', cause)."""
        if not isinstance(token, str) or not token or len(token) > MAX_TOKEN_CHARS:
            raise SignInError("invalid_token", "not a signed token")
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError:
            raise SignInError("invalid_token", "not a signed token") from None
        if header.get("alg") != ALGORITHM or not isinstance(header.get("kid"), str) or not header["kid"]:
            raise SignInError("invalid_token", "signing algorithm or key id not accepted")
        key = self._keys.get(header["kid"])
        try:
            return jwt.decode(token, key=key.key, algorithms=[ALGORITHM], audience=self.issuer, issuer=self.issuer,
                              leeway=LEEWAY_SECONDS, options={"require": ["exp", "iat", "iss", "aud", "sub"]})
        except jwt.ExpiredSignatureError:
            raise SignInError("invalid_token", "expired") from None
        except jwt.ImmatureSignatureError:
            raise SignInError("invalid_token", "not valid yet") from None
        except jwt.InvalidAudienceError:
            raise SignInError("invalid_token", "issued for a different application") from None
        except jwt.InvalidIssuerError:
            raise SignInError("invalid_token", "issued by a different provider") from None
        except jwt.InvalidSignatureError:
            raise SignInError("invalid_token", "bad signature") from None
        except jwt.PyJWTError as e:
            raise SignInError("invalid_token", type(e).__name__) from None


def identity(claims: dict) -> tuple[str, str | None, str | None]:
    """(Neon Auth user id, email, why it is refused or None) from verified claims. The token must itself
    say the address is verified and the user is not banned; that is necessary, and it is not enough (see
    signin.neon_verified_identity)."""
    subject = str(claims["sub"])
    email = claims.get("email") if isinstance(claims.get("email"), str) and "@" in claims["email"] else None
    if claims.get("emailVerified") is not True:
        return subject, email, "unverified_email"
    if claims.get("banned"):
        return subject, email, "banned_account"
    return subject, email, None
