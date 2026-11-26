"""A fake OpenID Connect provider, for the tests: the app talks to it over
HTTP (an httpx transport), and people sign in there with `approve`."""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit

import httpx
import jwt
import jwt.algorithms
from cryptography.hazmat.primitives.asymmetric import rsa

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
JWK = {
    **json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(KEY.public_key())),
    "kid": "k1",
    "use": "sig",
    "alg": "RS256",
}


@dataclass
class Person:
    """Someone with an account at the provider. `verified`: what it says of
    their email; None, nothing."""

    sub: str
    email: str | None
    verified: bool | None = True


@dataclass
class FakeProvider:
    issuer: str = "https://login.example.org"
    client_id: str = "analytics"
    client_secret: str = "provider-secret"
    down: bool = False
    # Each code, with the authorization request it answers and who signed in.
    codes: dict[str, tuple[dict[str, str], Person]] = field(default_factory=dict)

    def client(self) -> httpx.AsyncClient:
        """The app's way to the provider."""
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handle))

    def approve(self, authorization_url: str, person: Person) -> str:
        """The person signs in, in the browser the app sent here: where it
        is sent back to."""
        url = urlsplit(authorization_url)
        assert f"{url.scheme}://{url.netloc}{url.path}" == f"{self.issuer}/authorize"
        asked = dict(parse_qsl(url.query))
        assert asked["client_id"] == self.client_id
        code = secrets.token_urlsafe()
        self.codes[code] = asked, person
        query = urlencode({"code": code, "state": asked["state"]})
        return f"{asked['redirect_uri']}?{query}"

    def handle(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            msg = "the provider is down"
            raise httpx.ConnectError(msg)
        match request.url.path:
            case "/.well-known/openid-configuration":
                return httpx.Response(200, json=self.discovery())
            case "/jwks":
                return httpx.Response(200, json={"keys": [JWK]})
            case "/token":
                return self.token(parse_qs(request.content.decode()))
        return httpx.Response(404)

    def discovery(self) -> dict[str, str]:
        return {
            "issuer": self.issuer,
            "authorization_endpoint": f"{self.issuer}/authorize",
            "token_endpoint": f"{self.issuer}/token",
            "jwks_uri": f"{self.issuer}/jwks",
        }

    def token(self, form: dict[str, list[str]]) -> httpx.Response:
        """The tokens of a code, once: to the client it was issued to, for
        the address and the PKCE challenge of its request."""
        asked, person = self.codes.pop(form["code"][0], ({}, None))
        digest = hashlib.sha256(form["code_verifier"][0].encode()).digest()
        challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
        if person is None or (
            form["client_id"][0],
            form["client_secret"][0],
            form["redirect_uri"][0],
            challenge,
        ) != (
            self.client_id,
            self.client_secret,
            asked["redirect_uri"],
            asked["code_challenge"],
        ):
            return httpx.Response(400, json={"error": "invalid_grant"})
        tokens = {
            "access_token": "the-access-token",
            "refresh_token": "the-refresh-token",
            "expires_in": 3600,
            "id_token": self.id_token(asked["nonce"], person),
        }
        return httpx.Response(200, json=tokens)

    def id_token(self, nonce: str, person: Person) -> str:
        now = int(time.time())
        claims: dict[str, Any] = {
            "iss": self.issuer,
            "aud": self.client_id,
            "sub": person.sub,
            "iat": now,
            "exp": now + 300,
            "nonce": nonce,
            "email": person.email,
            "email_verified": person.verified,
        }
        said = {name: value for name, value in claims.items() if value is not None}
        return jwt.encode(said, KEY, algorithm="RS256", headers={"kid": "k1"})
