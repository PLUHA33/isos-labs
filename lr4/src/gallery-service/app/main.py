"""gallery-service: albums, image metadata, image status, quota and the upload saga."""

import logging
import os
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Response, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import select
from svitlyna_common import (
    EventBus,
    OutboxRelay,
    Registration,
    ServiceClient,
    ServiceUnavailable,
    add_event,
    add_instance_header,
    instance_host,
    setup_logging,
)

from .db import OWNER, Album, Image, SagaLog, UploadSaga, UserQuota, create_schema, make_engine, outbox
from .saga import PROCESSING_QUEUE, RESULTS_QUEUE, QuotaExceeded, UploadSagas, journal

SERVICE = "gallery-service"
ALLOWED_TYPES = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}
MAX_SIZE = 20 * 1024 * 1024

setup_logging()
log = logging.getLogger(SERVICE)

QUOTA_LIMIT = int(os.environ.get("QUOTA_LIMIT_MB", "50")) * 1024 * 1024

engine, Session = make_engine(os.environ["DATABASE_URL"])
bus = EventBus(os.environ["RABBITMQ_URL"])
storage = ServiceClient("storage-service")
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
        "traefik.http.routers.gallery.rule=PathPrefix(`/api/gallery`)",
        "traefik.http.routers.gallery.middlewares=gallery-strip",
        "traefik.http.middlewares.gallery-strip.stripprefix.prefixes=/api/gallery",
    ],
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await create_schema(engine, QUOTA_LIMIT)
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
add_instance_header(app, SERVICE)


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


async def get_image(session, image_id: uuid.UUID, lock: bool = False) -> Image:
    image = await session.get(Image, image_id, with_for_update=lock)
    if image is None:
        raise HTTPException(404, "image not found")
    return image


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/quota")
async def read_quota():
    async with Session() as session:
        q = await session.get(UserQuota, OWNER)
        return {"owner": q.owner_id, "limit_bytes": q.limit_bytes, "used_bytes": q.used_bytes}


@app.get("/albums")
async def list_albums():
    async with Session() as session:
        rows = await session.scalars(select(Album).order_by(Album.created_at))
        return [album_out(a) for a in rows]


@app.post("/albums", status_code=201)
async def create_album(body: AlbumIn):
    async with Session() as session:
        album = Album(title=body.title)
        session.add(album)
        await session.commit()
    return album_out(album)


@app.get("/albums/{album_id}/images")
async def list_images(album_id: uuid.UUID):
    async with Session() as session:
        rows = await session.scalars(
            select(Image).where(Image.album_id == album_id).order_by(Image.created_at)
        )
        return [image_out(i) for i in rows]


@app.post("/albums/{album_id}/images", status_code=202)
async def upload_image(album_id: uuid.UUID, file: UploadFile):
    # only a shallow check of the declared type; the content is checked by processing
    if file.content_type not in ALLOWED_TYPES:
        raise HTTPException(415, "only JPEG, PNG and WebP are accepted")
    data = await file.read()
    if len(data) > MAX_SIZE:
        raise HTTPException(413, "file is larger than 20 MB")

    async with Session() as session:
        if await session.get(Album, album_id) is None:
            raise HTTPException(404, "album not found")
        quota = await session.get(UserQuota, OWNER)
        if quota.used_bytes + len(data) > quota.limit_bytes:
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
        id=image_id, album_id=album_id, file_name=file.filename or key,
        content_type=file.content_type, byte_size=len(data), storage_key=key,
        status="PENDING", rotation=0,
    )
    try:
        # quota, image, saga journal and outbox row: one local transaction
        async with Session() as session, session.begin():
            await sagas.start(session, image, event_data(image))
    except Exception as exc:
        await storage.request("DELETE", f"/objects/originals/{key}")
        if isinstance(exc, QuotaExceeded):
            raise HTTPException(413, "quota exceeded") from None
        raise
    relay.wake()
    return image_out(image)


@app.get("/images/{image_id}/saga")
async def read_saga(image_id: uuid.UUID):
    async with Session() as session:
        saga = await session.get(UploadSaga, image_id)
        if saga is None:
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
async def read_image(image_id: uuid.UUID):
    async with Session() as session:
        return image_out(await get_image(session, image_id))


@app.patch("/images/{image_id}")
async def update_image(image_id: uuid.UUID, body: ImagePatch):
    changed = []
    async with Session() as session, session.begin():
        image = await get_image(session, image_id, lock=True)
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
async def reprocess_image(image_id: uuid.UUID):
    """Rebuilds the thumbnail of a processed image (event image.updated, changed=["reprocess"])."""
    async with Session() as session, session.begin():
        image = await get_image(session, image_id, lock=True)
        if image.status != "READY":
            raise HTTPException(409, f"only READY images can be reprocessed, image is {image.status}")
        image.status = "PENDING"
        await add_event(session, outbox, "image.updated", event_data(image, changed=["reprocess"]))
    relay.wake()
    return image_out(image)


@app.delete("/images/{image_id}", status_code=204)
async def delete_image(image_id: uuid.UUID):
    async with Session() as session, session.begin():
        saga = await session.get(UploadSaga, image_id, with_for_update=True)
        image = await get_image(session, image_id, lock=True)
        if image.status != "REJECTED":  # a rejected image has returned its quota already
            quota = await session.get(UserQuota, OWNER, with_for_update=True)
            quota.used_bytes -= image.byte_size
        if saga is not None and saga.state == "STARTED":
            saga.state = "CANCELLED"
            journal(session, image_id, "CANCELLED", "image deleted by the user, quota released")
        await session.delete(image)
        await add_event(session, outbox, "image.deleted", event_data(image))

    relay.wake()
    r = await storage.request("DELETE", f"/objects/originals/{image.storage_key}")
    r.raise_for_status()


@app.get("/images/{image_id}/content")
async def image_content(image_id: uuid.UUID, variant: str = "original"):
    async with Session() as session:
        image = await get_image(session, image_id)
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
    return Response(r.content, media_type=r.headers["content-type"])


@app.get("/demo/chain")
async def demo_chain(text: str = ""):
    text = f"{text} -> {SERVICE}@{instance_host()}"
    r = await storage.request("GET", "/demo/chain", params={"text": text})
    r.raise_for_status()
    return r.json()
