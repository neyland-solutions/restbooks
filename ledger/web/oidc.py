"""OpenID Connect, the provider side of sign-in: Google, Microsoft, Authentik, Keycloak or any provider
that publishes /.well-known/openid-configuration. No database in here; the pending sign-in is kept by
ledger/signin.py and the routes are in auth.py.

The flow is the authorization code flow with PKCE, run by this server (no script in the browser):

1. /auth/oidc/start makes a state, a nonce and a PKCE verifier, keeps them (the state hashed) and sends
   the browser to the provider. The state also goes in a short-lived cookie, so the answer must come back
   to the same browser that set out.
2. /auth/oidc/callback takes the code the provider sends back, swaps it at the provider's token endpoint
   (with this site's client credentials and the PKCE verifier) for an ID token, and checks that token
   here: signature by a key the provider publishes, issuer, audience (our client id), times, the nonce,
   and that the provider says the email is verified. Only then is a staff member looked for
   (signin.match_staff): by the provider's stable id once linked, by email the first time.

Signatures and claims are checked by PyJWT; nothing here does its own crypto. Tokens, codes and the client
credentials are never logged or put in an error message.
"""
import base64
import hashlib
import secrets
import threading
from urllib.parse import urlencode, urlsplit

import httpx
import jwt

from .neonauth import KEY_REFETCH_SECONDS, LEEWAY_SECONDS, MAX_TOKEN_CHARS, KeySet, SignInError

ALGORITHMS = ("RS256", "RS384", "RS512", "PS256", "ES256", "ES384", "EdDSA")    # never 'none' or a shared-key HS*
CALLBACK_PATH = "/auth/oidc/callback"
SCOPES = "openid email profile"


def _signing_key(k: dict) -> bool:
    return k.get("kty") in ("RSA", "EC", "OKP") and k.get("alg", "RS256") in ALGORITHMS


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _usable(url) -> bool:
    """An endpoint the provider names must be https, or http on this machine (a trial provider)."""
    try:
        parts = urlsplit(str(url or ""))
    except ValueError:
        return False
    return bool(parts.hostname) and (parts.scheme == "https" or (parts.scheme == "http" and parts.hostname in ("localhost", "127.0.0.1")))


class Provider:
    """One OpenID provider and this site's client at it. http is an httpx.Client; tests pass one wired to a fake."""

    def __init__(self, issuer: str, client_id: str, client_key: str, base_url: str, http: httpx.Client | None = None):
        self.issuer = issuer.rstrip("/")
        self.client_id, self._client_key = client_id, client_key
        self.redirect_uri = base_url.rstrip("/") + CALLBACK_PATH
        self.http = http or httpx.Client(timeout=10, follow_redirects=False)
        self._lock = threading.Lock()
        self._config = None
        self._keys = KeySet(self._jwks, refetch_seconds=KEY_REFETCH_SECONDS, accept=_signing_key)

    def __repr__(self):
        return f"Provider({self.issuer!r}, client {self.client_id!r})"

    def _get(self, url: str, what: str) -> dict:
        try:
            r = self.http.get(url)
            r.raise_for_status()
            doc = r.json()
        except (httpx.HTTPError, ValueError) as e:
            raise SignInError("provider_unreachable", f"{what}: {type(e).__name__}") from None
        if not isinstance(doc, dict):
            raise SignInError("provider_unreachable", f"{what}: not a JSON object")
        return doc

    def config(self) -> dict:
        """The provider's published settings, fetched once and kept. Its issuer must be the one configured:
        a provider that says it is somebody else is not used."""
        with self._lock:
            if self._config is None:
                doc = self._get(self.issuer + "/.well-known/openid-configuration", "settings")
                if (doc.get("issuer") or "").rstrip("/") != self.issuer:
                    raise SignInError("provider_unreachable", "settings name a different issuer")
                for name in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
                    if not _usable(doc.get(name)):
                        raise SignInError("provider_unreachable", f"settings lack an https {name}")
                self._config = doc
            return self._config

    def _jwks(self) -> dict:
        return self._get(self.config()["jwks_uri"], "keys")

    def start(self) -> tuple[str, str, str, str]:
        """(address to send the browser to, state, nonce, PKCE verifier). The caller keeps the last three."""
        state, nonce, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(32), secrets.token_urlsafe(48)
        challenge = _b64(hashlib.sha256(verifier.encode()).digest())
        query = {"response_type": "code", "client_id": self.client_id, "redirect_uri": self.redirect_uri, "scope": SCOPES,
                 "state": state, "nonce": nonce, "code_challenge": challenge, "code_challenge_method": "S256"}
        endpoint = self.config()["authorization_endpoint"]
        return endpoint + ("&" if "?" in endpoint else "?") + urlencode(query), state, nonce, verifier

    def finish(self, code: str, nonce: str, verifier: str) -> tuple[str, str | None]:
        """Swap the code for an ID token and check it. Returns (the provider's id for the person, email).
        Raises SignInError."""
        if not isinstance(code, str) or not code or len(code) > 2048:
            raise SignInError("invalid_token", "no code")
        form = {"grant_type": "authorization_code", "code": code, "redirect_uri": self.redirect_uri, "client_id": self.client_id,
                "code_verifier": verifier}
        form["client_" + "secret"] = self._client_key
        try:
            r = self.http.post(self.config()["token_endpoint"], data=form, headers={"Accept": "application/json"})
            body = r.json() if r.status_code == 200 else None
        except (httpx.HTTPError, ValueError) as e:
            raise SignInError("provider_unreachable", f"token: {type(e).__name__}") from None
        token = body.get("id_token") if isinstance(body, dict) else None
        if not isinstance(token, str):
            raise SignInError("invalid_token", "the provider did not give an ID token")
        claims = self.verify(token, nonce)
        email = claims.get("email") if isinstance(claims.get("email"), str) and "@" in claims["email"] else None
        if claims.get("email_verified") not in (True, "true"):
            raise SignInError("unverified_email", "the provider does not say the email is verified")
        return str(claims["sub"]), email

    def verify(self, token: str, nonce: str) -> dict:
        """The ID token's claims, once its signature, issuer, audience, times and nonce all check out."""
        if not isinstance(token, str) or not token or len(token) > MAX_TOKEN_CHARS:
            raise SignInError("invalid_token", "not a signed token")
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError:
            raise SignInError("invalid_token", "not a signed token") from None
        alg, kid = header.get("alg"), header.get("kid")
        if alg not in ALGORITHMS or not isinstance(kid, str) or not kid:
            raise SignInError("invalid_token", "signing algorithm or key id not accepted")
        key = self._keys.get(kid)
        try:
            claims = jwt.decode(token, key=key.key, algorithms=[alg], audience=self.client_id, issuer=self.config()["issuer"],
                                leeway=LEEWAY_SECONDS, options={"require": ["exp", "iat", "iss", "aud", "sub"]})
        except jwt.ExpiredSignatureError:
            raise SignInError("invalid_token", "expired") from None
        except jwt.InvalidAudienceError:
            raise SignInError("invalid_token", "issued for a different application") from None
        except jwt.InvalidIssuerError:
            raise SignInError("invalid_token", "issued by a different provider") from None
        except jwt.InvalidSignatureError:
            raise SignInError("invalid_token", "bad signature") from None
        except jwt.PyJWTError as e:
            raise SignInError("invalid_token", type(e).__name__) from None
        if not isinstance(claims.get("nonce"), str) or not secrets.compare_digest(claims["nonce"], nonce or ""):
            raise SignInError("invalid_token", "nonce does not match")
        return claims
