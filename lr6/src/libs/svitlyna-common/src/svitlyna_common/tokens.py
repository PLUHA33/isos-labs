"""Access tokens of confidential clients (OAuth2 client credentials grant) for outgoing calls."""

import asyncio
import logging
import os
import time
from collections.abc import AsyncGenerator

import httpx

log = logging.getLogger("svitlyna.tokens")

TOKEN_URL = os.environ.get(
    "OIDC_TOKEN_URL", "http://localhost:8180/realms/svitlyna/protocol/openid-connect/token"
)
RENEW_MARGIN = 30.0  # seconds before exp when the cached token is renewed


class ClientCredentials(httpx.Auth):
    """httpx auth that adds `Authorization: Bearer` with the client's own token.

    The token is cached until shortly before it expires; on 401 it is fetched
    again once and the request is repeated.
    """

    def __init__(self, client_id: str, client_secret: str, token_url: str = TOKEN_URL):
        self.client_id = client_id
        self._secret = client_secret
        self.token_url = token_url
        self.issued = 0  # tokens fetched so far, for the demos
        self._token: str | None = None
        self._expires_at = 0.0
        self._lock = asyncio.Lock()

    @classmethod
    def from_env(cls) -> "ClientCredentials":
        return cls(os.environ["OIDC_CLIENT_ID"], os.environ["OIDC_CLIENT_SECRET"])

    async def token(self, renew: bool = False) -> str:
        async with self._lock:
            if renew or self._token is None or time.time() > self._expires_at - RENEW_MARGIN:
                async with httpx.AsyncClient(timeout=10) as client:
                    r = await client.post(self.token_url, data={
                        "grant_type": "client_credentials",
                        "client_id": self.client_id,
                        "client_secret": self._secret,
                    })
                r.raise_for_status()
                body = r.json()
                self._token = body["access_token"]
                self._expires_at = time.time() + body["expires_in"]
                self.issued += 1
                log.info("token of %s obtained: scope %r, expires in %s s", self.client_id,
                         body.get("scope"), body["expires_in"])
            return self._token

    async def async_auth_flow(self, request: httpx.Request) -> AsyncGenerator[httpx.Request, httpx.Response]:
        request.headers["Authorization"] = f"Bearer {await self.token()}"
        response = yield request
        if response.status_code == 401:
            request.headers["Authorization"] = f"Bearer {await self.token(renew=True)}"
            yield request
