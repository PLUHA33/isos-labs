"""sharing-service: public links to images.

Links are managed by their owner (scope share:manage); /s/<token> is anonymous by design.
Calls to gallery-service use the service's own token (gallery:read-any), not the
user's: the owner check is done here against the "sub" of the user's token.
"""

import logging
import os
import secrets
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from svitlyna_common import (
    ClientCredentials,
    EventBus,
    Registration,
    ServiceClient,
    ServiceUnavailable,
    add_cors,
    instance_host,
    instrument,
)

from svitlyna_common.auth import BearerAuth, Principal

from .db import ShareLink, create_schema, make_engine, now

SERVICE = "sharing-service"

log = logging.getLogger(SERVICE)

engine, Session = make_engine(os.environ["DATABASE_URL"])
bus = EventBus(os.environ["RABBITMQ_URL"])
gallery = ServiceClient("gallery-service", auth=ClientCredentials.from_env())
registration = Registration(
    SERVICE,
    port=8000,
    tags=[
        "traefik.enable=true",
        # management API under /api/sharing, public links under /s/<token>
        # /metrics is for Prometheus inside the compose network only
        "traefik.http.routers.sharing.rule=(PathPrefix(`/api/sharing`) || PathPrefix(`/s/`)) && !Path(`/api/sharing/metrics`)",
        "traefik.http.routers.sharing.middlewares=sharing-strip",
        "traefik.http.middlewares.sharing-strip.stripprefix.prefixes=/api/sharing",
    ],
)


@dataclass
class ImageRef:
    """What sharing needs to know about a gallery image (anti-corruption layer)."""

    image_id: uuid.UUID
    owner_id: str
    ready: bool


async def fetch_image_ref(image_id: uuid.UUID) -> ImageRef | None:
    r = await gallery.request("GET", f"/internal/images/{image_id}")
    if r.status_code == 404:
        return None
    r.raise_for_status()
    body = r.json()
    return ImageRef(image_id=uuid.UUID(body["id"]), owner_id=body["owner_id"], ready=body["status"] == "READY")


async def on_image_deleted(event: dict, headers: dict) -> None:
    image_id = uuid.UUID(event["data"]["image_id"])
    async with Session() as session:
        result = await session.execute(
            update(ShareLink)
            .where(ShareLink.image_id == image_id, ShareLink.revoked_at.is_(None))
            .values(revoked_at=now())
        )
        await session.commit()
    log.info("image %s deleted, revoked %d link(s)", image_id, result.rowcount)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await create_schema(engine)
    await bus.connect()
    await bus.consume("sharing.image-deleted", ["image.deleted"], on_image_deleted)
    await registration.register()
    yield
    await registration.deregister()
    await bus.close()
    await gallery.aclose()
    await engine.dispose()


app = FastAPI(title=SERVICE, lifespan=lifespan)
instrument(app, SERVICE)
add_cors(app)

auth = BearerAuth(audience=SERVICE)
Manager = Annotated[Principal, Depends(auth.require_scope("share:manage"))]


@app.exception_handler(ServiceUnavailable)
async def service_unavailable(request, exc):
    return Response(str(exc), status_code=503)


class LinkIn(BaseModel):
    image_id: uuid.UUID
    ttl_hours: int = Field(default=24, ge=1, le=24 * 30)


def link_out(link: ShareLink) -> dict:
    return {
        "token": link.token,
        "url": f"/s/{link.token}",
        "image_id": str(link.image_id),
        "status": link.status(),
        "expires_at": link.expires_at.isoformat(),
        "views": link.views,
    }


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.post("/links", status_code=201)
async def create_link(body: LinkIn, user: Manager):
    ref = await fetch_image_ref(body.image_id)
    if ref is None or ref.owner_id != user.subject:
        raise HTTPException(404, "image not found")
    if not ref.ready:
        raise HTTPException(409, "only READY images can be shared")
    link = ShareLink(
        token=secrets.token_urlsafe(16),
        image_id=ref.image_id,
        owner_id=user.subject,
        expires_at=now() + timedelta(hours=body.ttl_hours),
    )
    async with Session() as session:
        session.add(link)
        await session.commit()
    return link_out(link)


@app.get("/links")
async def list_links(image_id: uuid.UUID, user: Manager):
    async with Session() as session:
        rows = await session.scalars(
            select(ShareLink)
            .where(ShareLink.image_id == image_id, ShareLink.owner_id == user.subject)
            .order_by(ShareLink.created_at)
        )
        return [link_out(link) for link in rows]


@app.delete("/links/{token}", status_code=204)
async def revoke_link(token: str, user: Manager):
    async with Session() as session:
        link = await session.get(ShareLink, token)
        if link is None or link.owner_id != user.subject:
            raise HTTPException(404, "link not found")
        if link.revoked_at is None:
            link.revoked_at = now()
            await session.commit()


@app.get("/s/{token}")
async def open_link(token: str):
    async with Session() as session:
        link = await session.get(ShareLink, token)
        if link is None:
            raise HTTPException(404, "link not found")
        if link.status() != "ACTIVE":
            raise HTTPException(410, f"link is {link.status().lower()}")

        # sharing -> gallery -> storage
        r = await gallery.request("GET", f"/internal/images/{link.image_id}/content")
        if r.status_code == 404:
            raise HTTPException(404, "image not found")
        r.raise_for_status()

        link.views += 1
        await session.commit()
    return Response(
        r.content,
        media_type=r.headers["content-type"],
        headers={"X-Upstream-Instance": r.headers.get("x-instance", "")},
    )


@app.get("/demo/chain")
async def demo_chain(user: Manager, text: str = ""):
    text = f"{text} -> {SERVICE}@{instance_host()}"
    r = await gallery.request("GET", "/demo/chain", params={"text": text})
    r.raise_for_status()
    return r.json()
