"""Bearer JWT check for FastAPI: RS256 signature by the Keycloak JWKS, iss, exp, aud and scopes.

Every service checks tokens itself (the gateway only routes):

    auth = BearerAuth(audience="gallery-service")
    @app.post("/albums")
    async def create_album(body: AlbumIn, user: Principal = Depends(auth.require_scope("gallery:write"))): ...
"""

import asyncio
import logging
import math
import os
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import httpx
import jwt
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from .observability import set_user

log = logging.getLogger("svitlyna.auth")

ISSUER = os.environ.get("OIDC_ISSUER", "http://localhost:8180/realms/svitlyna")
JWKS_URL = os.environ.get("OIDC_JWKS_URL", ISSUER + "/protocol/openid-connect/certs")
ALGORITHMS = ["RS256"]
JWKS_MIN_REFRESH = 10.0  # seconds between refetches caused by an unknown kid


@dataclass(frozen=True)
class Principal:
    subject: str  # "sub": the owner of albums, images, quota and links
    client_id: str  # "azp": the client the token was issued to
    username: str | None
    scopes: frozenset[str]


def challenge(status: int, error: str | None = None, description: str | None = None,
              scope: str | None = None) -> HTTPException:
    """401/403 with the WWW-Authenticate header of RFC 6750."""
    params = ['realm="svitlyna"']
    if error:
        params.append(f'error="{error}"')
    if description:
        params.append(f'error_description="{description}"')
    if scope:
        params.append(f'scope="{scope}"')
    return HTTPException(status, detail=description or error or "bearer token required",
                         headers={"WWW-Authenticate": "Bearer " + ", ".join(params)})


class Jwks:
    """Signing keys of the issuer by kid. Cached; an unknown kid triggers a refetch
    (key rotation), but not more often than every JWKS_MIN_REFRESH seconds."""

    def __init__(self, url: str = JWKS_URL):
        self.url = url
        self._keys: dict[str, jwt.PyJWK] = {}
        self._fetched_at = -math.inf
        self._lock = asyncio.Lock()

    async def get(self, kid: str) -> jwt.PyJWK | None:
        if kid not in self._keys:
            await self._refresh()
        return self._keys.get(kid)

    async def _refresh(self) -> None:
        async with self._lock:
            if time.monotonic() - self._fetched_at < JWKS_MIN_REFRESH:
                return
            try:
                async with httpx.AsyncClient(timeout=5) as client:
                    r = await client.get(self.url)
                    r.raise_for_status()
            except httpx.HTTPError as exc:
                log.warning("JWKS %s unavailable: %s", self.url, exc)
                raise HTTPException(503, "identity provider is unavailable") from None
            keys = jwt.PyJWKSet.from_dict(r.json()).keys
            self._keys = {k.key_id: k for k in keys if k.public_key_use in (None, "sig")}
            self._fetched_at = time.monotonic()
            log.info("JWKS loaded from %s: kid %s", self.url, ", ".join(self._keys))


bearer = HTTPBearer(auto_error=False)
jwks = Jwks()


class BearerAuth:
    def __init__(self, audience: str, issuer: str = ISSUER):
        self.audience = audience
        self.issuer = issuer

    def invalid(self, description: str) -> HTTPException:
        log.info("401 invalid_token: %s", description)
        return challenge(401, "invalid_token", description)

    async def verify(self, token: str) -> Principal:
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError:
            raise self.invalid("malformed token") from None
        if header.get("alg") not in ALGORITHMS:
            raise self.invalid(f"algorithm {header.get('alg')!r} is not accepted")
        key = await jwks.get(str(header.get("kid", "")))
        if key is None:
            raise self.invalid(f"unknown signing key {header.get('kid')!r}")
        try:
            claims = jwt.decode(
                token, key.key, algorithms=ALGORITHMS, audience=self.audience, issuer=self.issuer,
                options={"require": ["exp", "iat", "iss", "aud", "sub"]},
            )
        except jwt.ExpiredSignatureError:
            raise self.invalid("token has expired") from None
        except jwt.InvalidAudienceError:
            raise self.invalid(f"token is not issued for {self.audience}") from None
        except jwt.InvalidIssuerError:
            raise self.invalid("token is issued by another issuer") from None
        except jwt.InvalidSignatureError:
            raise self.invalid("signature verification failed") from None
        except jwt.PyJWTError as exc:
            raise self.invalid(str(exc)) from None
        return Principal(
            subject=claims["sub"],
            client_id=claims.get("azp", ""),
            username=claims.get("preferred_username"),
            scopes=frozenset(claims.get("scope", "").split()),
        )

    def require_scope(self, scope: str) -> Callable[..., Awaitable[Principal]]:
        """FastAPI dependency: a valid token for this service that carries `scope`."""

        async def dependency(credentials: HTTPAuthorizationCredentials | None = Depends(bearer)) -> Principal:
            if credentials is None:
                raise challenge(401)
            principal = await self.verify(credentials.credentials)
            set_user(principal.subject)
            if scope not in principal.scopes:
                log.info("403 insufficient_scope: client %s (sub %s) has no %s", principal.client_id,
                         principal.subject, scope)
                raise challenge(403, "insufficient_scope", f"scope {scope} is required", scope)
            return principal

        dependency.required_scope = scope  # read by scripts/scopes_demo.py for the endpoint matrix
        return dependency
