"""SeaStock's Keycloak: checking portal access tokens, and the admin API that sets passwords.

Passwords go straight to Keycloak and are never stored or logged here.
"""

import logging
from functools import lru_cache

import httpx
import jwt

from ..config import settings
from ..core import Problem, not_configured

log = logging.getLogger("seastock")

# Asymmetric only, so a token can never be signed with a shared secret.
ALGORITHMS = ["RS256", "RS384", "RS512", "ES256", "ES384", "PS256"]
TIMEOUT = httpx.Timeout(10.0)


def unauthorized(title: str = "Sign-in required") -> Problem:
    return Problem(401, "unauthorized", title)


def unavailable() -> Problem:
    return Problem(502, "identity-unavailable", "The sign-in service did not answer")


class TokenVerifier:
    """Checks a Keycloak access token: signature (the realm's published keys), issuer, audience, expiry."""

    def __init__(self, issuer: str, audience: str):
        self.issuer, self.audience = issuer, audience
        self.keys = jwt.PyJWKClient(f"{issuer}/protocol/openid-connect/certs", cache_keys=True, lifespan=300, timeout=10)

    def claims(self, token: str) -> dict:
        try:
            key = self.keys.get_signing_key_from_jwt(token).key
        except jwt.PyJWKClientConnectionError as error:
            log.warning("Keycloak keys could not be fetched: %s", error)
            raise unavailable() from error
        except (jwt.PyJWKClientError, jwt.InvalidTokenError) as error:
            raise unauthorized() from error
        try:
            return jwt.decode(token, key, algorithms=ALGORITHMS, audience=self.audience, issuer=self.issuer,
                              leeway=30, options={"require": ["exp", "iat", "iss", "aud"]})
        except jwt.InvalidTokenError as error:
            raise unauthorized() from error


@lru_cache
def _verifier(issuer: str, audience: str) -> TokenVerifier:
    return TokenVerifier(issuer, audience)


def provide_verifier() -> TokenVerifier:
    s = settings()
    if not (s.keycloak_issuer and s.keycloak_audience):
        raise not_configured("identity")
    return _verifier(s.keycloak_issuer, s.keycloak_audience)


def split_name(full_name: str) -> tuple[str, str]:
    """Keycloak keeps a first and a last name; SeaStock keeps one full name."""
    first, _, last = full_name.strip().rpartition(" ")
    return (first, last) if first else (last, last)


class KeycloakAdmin:
    """The few admin calls SeaStock needs, made with a service account (client credentials)."""

    def __init__(self, base_url: str, realm: str, client_id: str, client_secret: str, http: httpx.Client | None = None):
        self.base, self.realm = base_url.rstrip("/"), realm
        self.client_id, self.client_secret = client_id, client_secret
        self.http = http or httpx.Client(timeout=TIMEOUT)

    def _call(self, method: str, path: str, **kwargs) -> httpx.Response:
        try:
            token = self.http.post(
                f"{self.base}/realms/{self.realm}/protocol/openid-connect/token",
                data={"grant_type": "client_credentials", "client_id": self.client_id, "client_secret": self.client_secret},
            )
            token.raise_for_status()
            return self.http.request(method, f"{self.base}/admin/realms/{self.realm}{path}",
                                     headers={"Authorization": f"Bearer {token.json()['access_token']}"}, **kwargs)
        except (httpx.HTTPError, KeyError, ValueError) as error:
            log.warning("Keycloak admin call failed: %s", error)
            raise unavailable() from error

    def find_user(self, username: str) -> str | None:
        found = self._call("GET", "/users", params={"username": username, "exact": "true"})
        if found.status_code != 200:
            self._fail(found)
        users = found.json()
        return users[0]["id"] if users else None

    def ensure_user(self, username: str, first_name: str, last_name: str, email: str | None = None) -> str:
        """The Keycloak user with this username, created (enabled, e-mail verified) if missing."""
        existing = self.find_user(username)
        if existing:
            return existing
        body = {"username": username, "enabled": True, "firstName": first_name, "lastName": last_name}
        if email:
            body |= {"email": email, "emailVerified": True}
        created = self._call("POST", "/users", json=body)
        if created.status_code == 409:  # made by a parallel request in the meantime
            return self.find_user(username) or self._fail(created)
        if created.status_code != 201:
            self._fail(created)
        return created.headers["Location"].rstrip("/").rsplit("/", 1)[-1]

    def set_password(self, user_id: str, password: str) -> None:
        done = self._call("PUT", f"/users/{user_id}/reset-password",
                          json={"type": "password", "value": password, "temporary": False})
        if done.status_code == 400:
            raise Problem(400, "password-policy", "The password does not meet the password rules", _error_text(done))
        if done.status_code != 204:
            self._fail(done)

    @staticmethod
    def _fail(response: httpx.Response):
        log.warning("Keycloak answered %s: %s", response.status_code, response.text[:300])
        raise unavailable()


def _error_text(response: httpx.Response) -> str | None:
    try:
        body = response.json()
    except ValueError:
        return None
    return body.get("error_description") or body.get("errorMessage") or body.get("error")


def provide_keycloak() -> KeycloakAdmin:
    s = settings()
    if not (s.keycloak_url and s.keycloak_realm and s.keycloak_admin_client_id and s.keycloak_admin_client_secret):
        raise not_configured("identity")
    return KeycloakAdmin(s.keycloak_url, s.keycloak_realm, s.keycloak_admin_client_id, s.keycloak_admin_client_secret)
