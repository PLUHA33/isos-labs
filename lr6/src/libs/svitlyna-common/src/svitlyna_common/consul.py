"""Self-registration in Consul and client-side discovery of other services."""

import asyncio
import itertools
import logging
import os
import socket
import time

import httpx

log = logging.getLogger(__name__)

CONSUL_ADDR = os.environ.get("CONSUL_HTTP_ADDR", "http://consul:8500")


def instance_host() -> str:
    # In Docker the hostname is the short container id, unique per instance.
    return socket.gethostname()


def instance_ip() -> str:
    return socket.gethostbyname(socket.gethostname())


class ServiceUnavailable(Exception):
    pass


class Registration:
    """Registers this instance in the Consul catalog with an HTTP health check."""

    def __init__(self, name: str, port: int, tags: list[str] | None = None):
        self.name = name
        self.port = port
        self.tags = tags or []
        self.service_id = f"{name}-{instance_host()}"

    async def register(self, attempts: int = 30) -> None:
        ip = instance_ip()
        body = {
            "ID": self.service_id,
            "Name": self.name,
            "Address": ip,
            "Port": self.port,
            "Tags": self.tags,
            "Meta": {"hostname": instance_host()},
            "Check": {
                "HTTP": f"http://{ip}:{self.port}/health",
                "Interval": "5s",
                "Timeout": "2s",
                # removes instances that died without deregistering; until then a dead
                # instance stays in the catalog as critical, and Prometheus (Consul SD)
                # keeps scraping it, so it shows as up == 0 (the InstanceDown alert)
                "DeregisterCriticalServiceAfter": "10m",
            },
        }
        async with httpx.AsyncClient(base_url=CONSUL_ADDR, timeout=5) as client:
            for attempt in range(1, attempts + 1):
                try:
                    r = await client.put("/v1/agent/service/register", json=body)
                    r.raise_for_status()
                    log.info("registered %s at %s:%s in Consul", self.service_id, ip, self.port)
                    return
                except httpx.HTTPError as exc:
                    log.warning("Consul registration attempt %d failed: %s", attempt, exc)
                    await asyncio.sleep(2)
        raise RuntimeError("could not register in Consul")

    async def deregister(self) -> None:
        async with httpx.AsyncClient(base_url=CONSUL_ADDR, timeout=5) as client:
            try:
                await client.put(f"/v1/agent/service/deregister/{self.service_id}")
                log.info("deregistered %s", self.service_id)
            except httpx.HTTPError as exc:
                log.warning("deregistration failed: %s", exc)


class ServiceClient:
    """HTTP client for another service.

    Healthy instances are taken from Consul (cached for a few seconds),
    requests go round-robin over them. If an instance refuses the connection,
    the next one is tried. `auth` (the caller's own client-credentials token)
    is added to the requests to the service, not to the ones to Consul.
    """

    def __init__(self, service: str, auth: httpx.Auth | None = None, cache_ttl: float = 3.0,
                 timeout: float = 10.0):
        self.service = service
        self.auth = auth
        self.cache_ttl = cache_ttl
        # A killed container does not answer SYN at all, so a short connect
        # timeout lets us move on to the next instance before the caller gives up.
        self._http = httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=1.0))
        self._instances: list[str] = []
        self._fetched_at = 0.0
        self._counter = itertools.count()

    async def instances(self, refresh: bool = False) -> list[str]:
        if refresh or time.monotonic() - self._fetched_at > self.cache_ttl:
            r = await self._http.get(
                f"{CONSUL_ADDR}/v1/health/service/{self.service}", params={"passing": "true"}
            )
            r.raise_for_status()
            self._instances = sorted(
                f"http://{e['Service']['Address']}:{e['Service']['Port']}" for e in r.json()
            )
            self._fetched_at = time.monotonic()
        return self._instances

    async def request(self, method: str, path: str, **kwargs) -> httpx.Response:
        instances = await self.instances()
        if not instances:
            raise ServiceUnavailable(f"no healthy instances of {self.service}")
        start = next(self._counter)
        for i in range(len(instances)):
            base = instances[(start + i) % len(instances)]
            try:
                return await self._http.request(method, base + path, auth=self.auth, **kwargs)
            except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                log.warning("%s at %s is unreachable (%s), trying next", self.service, base, type(exc).__name__)
                await self.instances(refresh=True)
        raise ServiceUnavailable(f"all instances of {self.service} are unreachable")

    async def aclose(self) -> None:
        await self._http.aclose()
