"""gallery-service: albums, image metadata, image status, quota and the upload saga.

The owner of albums, images and quota is the subject ("sub") of the access token.
A resource of another user answers 404, the same as a missing one.
"""

import logging
import os
import uuid
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Response, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import select
from svitlyna_common import (
    ClientCredentials,
    EventBus,
    OutboxRelay,
    Registration,
    ServiceClient,
    ServiceUnavailable,
    add_cors,
    add_event,
    instance_host,
    instrument,
)

from svitlyna_common.auth import BearerAuth, Principal
from svitlyna_common.metrics import UPLOADED_BYTES, UPLOADS

from .db import Album, Image, SagaLog, UploadSaga, create_schema, make_engine, outbox, quota_of
from .saga import PROCESSING_QUEUE, RESULTS_QUEUE, QuotaExceeded, UploadSagas, finished, journal

SERVICE = "gallery-service"
ALLOWED_TYPES = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}
MAX_SIZE = 20 * 1024 * 1024

log = logging.getLogger(SERVICE)

QUOTA_LIMIT = int(os.environ.get("QUOTA_LIMIT_MB", "50")) * 1024 * 1024

engine, Session = make_engine(os.environ["DATABASE_URL"])
bus = EventBus(os.environ["RABBITMQ_URL"])
storage = ServiceClient("storage-service", auth=ClientCredentials.from_env())
relay = OutboxRelay(Session, outbox, bus)
sagas = UploadSagas(
    Session, storage,
    timeout=float(os.environ.get("SAGA_TIMEOUT_SECONDS", "30")),
    scan_interval=float(os.environ.get("SAGA_SCAN_INTERVAL_SECONDS", "5")),
)
registration = Registration(
    SERVICE,
    port=8000,
    tags=[
        "traefik.enable=true",
        # /metrics is for Prometheus inside the compose network only
        "traefik.http.routers.gallery.rule=PathPrefix(`/api/gallery`) && !Path(`/api/gallery/metrics`)",
        "traefik.http.routers.gallery.middlewares=gallery-strip",
        "traefik.http.middlewares.gallery-strip.stripprefix.prefixes=/api/gallery",
    ],
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await create_schema(engine)
    await bus.connect()
    await bus.consume(RESULTS_QUEUE, ["image.processed"], sagas.on_image_processed)
    await bus.consume_dlq(PROCESSING_QUEUE, sagas.on_dead_letter)
    relay.start()
    sagas.start_scanner()
    await registration.register()
    yield
    await registration.deregister()
    await sagas.stop_scanner()
    await relay.stop()
    await bus.close()
    await storage.aclose()
    await engine.dispose()


app = FastAPI(title=SERVICE, lifespan=lifespan)
instrument(app, SERVICE)
add_cors(app)

auth = BearerAuth(audience=SERVICE)
Reader = Annotated[Principal, Depends(auth.require_scope("gallery:read"))]
Writer = Annotated[Principal, Depends(auth.require_scope("gallery:write"))]
Deleter = Annotated[Principal, Depends(auth.require_scope("gallery:delete"))]
# sharing-service reads any image by id: it checks the owner or the public link itself
AnyReader = Annotated[Principal, Depends(auth.require_scope("gallery:read-any"))]


@app.exception_handler(ServiceUnavailable)
async def service_unavailable(request, exc):
    return Response(str(exc), status_code=503)


class AlbumIn(BaseModel):
    title: str = Field(min_length=1, max_length=100)


class ImagePatch(BaseModel):
    rotation: int | None = Field(default=None, description="0, 90, 180 or 270")
    file_name: str | None = Field(default=None, min_length=1, max_length=255)


def album_out(a: Album) -> dict:
    return {"id": str(a.id), "title": a.title, "created_at": a.created_at.isoformat()}


def image_out(i: Image) -> dict:
    return {
        "id": str(i.id),
        "album_id": str(i.album_id),
        "file_name": i.file_name,
        "content_type": i.content_type,
        "byte_size": i.byte_size,
        "status": i.status,
        "reject_reason": i.reject_reason,
        "rotation": i.rotation,
        "width": i.width,
        "height": i.height,
        "thumbnail_key": i.thumbnail_key,
        "processed_by": i.processed_by,
        "updated_at": i.updated_at.isoformat(),
    }


def event_data(i: Image, **extra) -> dict:
    return {
        "image_id": str(i.id),
        "album_id": str(i.album_id),
        "storage_key": i.storage_key,
        "content_type": i.content_type,
        "rotation": i.rotation,
        **extra,
    }


async def get_image(session, image_id: uuid.UUID, owner: Principal | None, lock: bool = False) -> Image:
    """The image if it exists and belongs to `owner` (None: any owner)."""
    image = await session.get(Image, image_id, with_for_update=lock)
    if image is None or (owner is not None and image.owner_id != owner.subject):
        raise HTTPException(404, "image not found")
    return image


async def get_album(session, album_id: uuid.UUID, owner: Principal) -> Album:
    album = await session.get(Album, album_id)
    if album is None or album.owner_id != owner.subject:
        raise HTTPException(404, "album not found")
    return album


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/quota")
async def read_quota(user: Reader):
    async with Session() as session, session.begin():
        q = await quota_of(session, user.subject, QUOTA_LIMIT)
        return {"owner": q.owner_id, "limit_bytes": q.limit_bytes, "used_bytes": q.used_bytes}


@app.get("/albums")
async def list_albums(user: Reader):
    async with Session() as session:
        rows = await session.scalars(
            select(Album).where(Album.owner_id == user.subject).order_by(Album.created_at)
        )
        return [album_out(a) for a in rows]


@app.post("/albums", status_code=201)
async def create_album(body: AlbumIn, user: Writer):
    async with Session() as session:
        album = Album(title=body.title, owner_id=user.subject)
        session.add(album)
        await session.commit()
    return album_out(album)


@app.get("/albums/{album_id}/images")
async def list_images(album_id: uuid.UUID, user: Reader):
    async with Session() as session:
        await get_album(session, album_id, user)
        rows = await session.scalars(
            select(Image).where(Image.album_id == album_id).order_by(Image.created_at)
        )
        return [image_out(i) for i in rows]


@app.post("/albums/{album_id}/images", status_code=202)
async def upload_image(album_id: uuid.UUID, file: UploadFile, user: Writer):
    # only a shallow check of the declared type; the content is checked by processing
    if file.content_type not in ALLOWED_TYPES:
        UPLOADS.labels("unsupported_type").inc()
        raise HTTPException(415, "only JPEG, PNG and WebP are accepted")
    data = await file.read()
    if len(data) > MAX_SIZE:
        UPLOADS.labels("too_large").inc()
        raise HTTPException(413, "file is larger than 20 MB")

    async with Session() as session, session.begin():
        await get_album(session, album_id, user)
        quota = await quota_of(session, user.subject, QUOTA_LIMIT)
        if quota.used_bytes + len(data) > quota.limit_bytes:
            UPLOADS.labels("quota_exceeded").inc()
            raise HTTPException(413, "quota exceeded")

    image_id = uuid.uuid4()
    key = f"{image_id}{ALLOWED_TYPES[file.content_type]}"
    # the original must be stored before the event can reach processing
    r = await storage.request(
        "PUT", f"/objects/originals/{key}", content=data,
        headers={"content-type": file.content_type},
    )
    r.raise_for_status()

    image = Image(
        id=image_id, album_id=album_id, owner_id=user.subject, file_name=file.filename or key,
        content_type=file.content_type, byte_size=len(data), storage_key=key,
        status="PENDING", rotation=0,
    )
    try:
        # quota, image, saga journal and outbox row: one local transaction
        async with Session() as session, session.begin():
            quota = await quota_of(session, user.subject, QUOTA_LIMIT, lock=True)
            await sagas.start(session, image, quota, event_data(image))
    except Exception as exc:
        await storage.request("DELETE", f"/objects/originals/{key}")
        if isinstance(exc, QuotaExceeded):
            UPLOADS.labels("quota_exceeded").inc()
            raise HTTPException(413, "quota exceeded") from None
        raise
    relay.wake()
    UPLOADS.labels("accepted").inc()
    UPLOADED_BYTES.inc(len(data))
    return image_out(image)


@app.get("/images/{image_id}/saga")
async def read_saga(image_id: uuid.UUID, user: Reader):
    async with Session() as session:
        saga = await session.get(UploadSaga, image_id)
        if saga is None or saga.owner_id != user.subject:
            raise HTTPException(404, "saga not found")
        steps = await session.scalars(
            select(SagaLog).where(SagaLog.image_id == image_id).order_by(SagaLog.id)
        )
        return {
            "image_id": str(image_id),
            "state": saga.state,
            "reason": saga.reason,
            "log": [{"state": s.state, "at": s.at.isoformat(), "by": s.by, "detail": s.detail}
                    for s in steps],
        }


@app.get("/images/{image_id}")
async def read_image(image_id: uuid.UUID, user: Reader):
    async with Session() as session:
        return image_out(await get_image(session, image_id, user))


@app.patch("/images/{image_id}")
async def update_image(image_id: uuid.UUID, body: ImagePatch, user: Writer):
    changed = []
    async with Session() as session, session.begin():
        image = await get_image(session, image_id, user, lock=True)
        if image.status == "REJECTED":
            raise HTTPException(409, "image is rejected")
        if body.rotation is not None and body.rotation != image.rotation:
            if body.rotation not in (0, 90, 180, 270):
                raise HTTPException(422, "rotation must be 0, 90, 180 or 270")
            image.rotation = body.rotation
            image.status = "PENDING"  # thumbnail has to be rebuilt
            changed.append("rotation")
        if body.file_name is not None and body.file_name != image.file_name:
            image.file_name = body.file_name
            changed.append("file_name")
        if changed:
            await add_event(session, outbox, "image.updated", event_data(image, changed=changed))
    relay.wake()
    return image_out(image)


@app.post("/images/{image_id}/reprocess", status_code=202)
async def reprocess_image(image_id: uuid.UUID, user: Writer):
    """Rebuilds the thumbnail of a processed image (event image.updated, changed=["reprocess"])."""
    async with Session() as session, session.begin():
        image = await get_image(session, image_id, user, lock=True)
        if image.status != "READY":
            raise HTTPException(409, f"only READY images can be reprocessed, image is {image.status}")
        image.status = "PENDING"
        await add_event(session, outbox, "image.updated", event_data(image, changed=["reprocess"]))
    relay.wake()
    return image_out(image)


@app.delete("/images/{image_id}", status_code=204)
async def delete_image(image_id: uuid.UUID, user: Deleter):
    async with Session() as session, session.begin():
        image = await get_image(session, image_id, user, lock=True)
        saga = await session.get(UploadSaga, image_id, with_for_update=True)
        if image.status != "REJECTED":  # a rejected image has returned its quota already
            quota = await quota_of(session, image.owner_id, QUOTA_LIMIT, lock=True)
            quota.used_bytes -= image.byte_size
        if saga is not None and saga.state == "STARTED":
            saga.state = "CANCELLED"
            finished(saga)
            journal(session, image_id, "CANCELLED", "image deleted by the user, quota released")
        await session.delete(image)
        await add_event(session, outbox, "image.deleted", event_data(image))

    relay.wake()
    r = await storage.request("DELETE", f"/objects/originals/{image.storage_key}")
    r.raise_for_status()


async def content(image: Image, variant: str) -> Response:
    if image.status != "READY":
        raise HTTPException(409, "image is not processed yet")
    if variant == "original":
        path = f"/objects/originals/{image.storage_key}"
    elif variant == "thumbnail":
        path = f"/objects/thumbs/{image.thumbnail_key}"
    else:
        raise HTTPException(422, "variant must be original or thumbnail")

    r = await storage.request("GET", path)
    r.raise_for_status()
    return Response(r.content, media_type=r.headers["content-type"], headers={"Cache-Control": "private"})


@app.get("/images/{image_id}/content")
async def image_content(image_id: uuid.UUID, user: Reader, variant: str = "original"):
    async with Session() as session:
        image = await get_image(session, image_id, user)
    return await content(image, variant)


@app.get("/internal/images/{image_id}")
async def internal_read_image(image_id: uuid.UUID, caller: AnyReader):
    """Status and owner of any image, for sharing-service."""
    async with Session() as session:
        image = await get_image(session, image_id, None)
    return {**image_out(image), "owner_id": image.owner_id}


@app.get("/internal/images/{image_id}/content")
async def internal_image_content(image_id: uuid.UUID, caller: AnyReader):
    """Original of any READY image, for public links of sharing-service."""
    async with Session() as session:
        image = await get_image(session, image_id, None)
    return await content(image, "original")


@app.get("/demo/chain")
async def demo_chain(caller: AnyReader, text: str = ""):
    text = f"{text} -> {SERVICE}@{instance_host()}"
    r = await storage.request("GET", "/demo/chain", params={"text": text})
    r.raise_for_status()
    return r.json()
