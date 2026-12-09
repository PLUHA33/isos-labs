"""gallery-service: albums, image metadata and image status."""

import logging
import os
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Response, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import select
from svitlyna_common import (
    EventBus,
    Registration,
    ServiceClient,
    ServiceUnavailable,
    add_instance_header,
    instance_host,
    setup_logging,
)

from .db import Album, Image, create_schema, make_engine

SERVICE = "gallery-service"
ALLOWED_TYPES = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}
MAX_SIZE = 20 * 1024 * 1024

setup_logging()
log = logging.getLogger(SERVICE)

engine, Session = make_engine(os.environ["DATABASE_URL"])
bus = EventBus(os.environ["RABBITMQ_URL"])
storage = ServiceClient("storage-service")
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


async def on_image_processed(event: dict) -> None:
    data = event["data"]
    async with Session() as session:
        image = await session.get(Image, uuid.UUID(data["image_id"]))
        if image is None:
            log.info("processed image %s no longer exists", data["image_id"])
            return
        if image.rotation != data["rotation"]:
            # result for an older rotation, a newer job is on its way
            return
        image.status = "READY"
        image.width, image.height = data["width"], data["height"]
        image.thumbnail_key = data["thumbnail_key"]
        image.processed_by = data["processed_by"]
        await session.commit()
    log.info("image %s is READY (processed by %s)", data["image_id"], data["processed_by"])


@asynccontextmanager
async def lifespan(app: FastAPI):
    await create_schema(engine)
    await bus.connect()
    await bus.consume("gallery.image-results", ["image.processed"], on_image_processed)
    await registration.register()
    yield
    await registration.deregister()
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


async def get_image(session, image_id: uuid.UUID) -> Image:
    image = await session.get(Image, image_id)
    if image is None:
        raise HTTPException(404, "image not found")
    return image


@app.get("/health")
async def health():
    return {"status": "ok"}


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
    if file.content_type not in ALLOWED_TYPES:
        raise HTTPException(415, "only JPEG, PNG and WebP are accepted")
    data = await file.read()
    if len(data) > MAX_SIZE:
        raise HTTPException(413, "file is larger than 20 MB")

    async with Session() as session:
        if await session.get(Album, album_id) is None:
            raise HTTPException(404, "album not found")
        image_id = uuid.uuid4()
        key = f"{image_id}{ALLOWED_TYPES[file.content_type]}"

        # the original must be stored before the catalog record exists
        r = await storage.request(
            "PUT", f"/objects/originals/{key}", content=data,
            headers={"content-type": file.content_type},
        )
        r.raise_for_status()

        image = Image(
            id=image_id, album_id=album_id, file_name=file.filename or key,
            content_type=file.content_type, byte_size=len(data), storage_key=key,
        )
        session.add(image)
        await session.commit()

    await bus.publish("image.uploaded", event_data(image))
    return image_out(image)


@app.get("/images/{image_id}")
async def read_image(image_id: uuid.UUID):
    async with Session() as session:
        return image_out(await get_image(session, image_id))


@app.patch("/images/{image_id}")
async def update_image(image_id: uuid.UUID, body: ImagePatch):
    changed = []
    async with Session() as session:
        image = await get_image(session, image_id)
        if body.rotation is not None and body.rotation != image.rotation:
            if body.rotation not in (0, 90, 180, 270):
                raise HTTPException(422, "rotation must be 0, 90, 180 or 270")
            image.rotation = body.rotation
            image.status = "PENDING"  # thumbnail has to be rebuilt
            changed.append("rotation")
        if body.file_name is not None and body.file_name != image.file_name:
            image.file_name = body.file_name
            changed.append("file_name")
        await session.commit()

    if changed:
        await bus.publish("image.updated", event_data(image, changed=changed))
    return image_out(image)


@app.delete("/images/{image_id}", status_code=204)
async def delete_image(image_id: uuid.UUID):
    async with Session() as session:
        image = await get_image(session, image_id)
        await session.delete(image)
        await session.commit()

    r = await storage.request("DELETE", f"/objects/originals/{image.storage_key}")
    r.raise_for_status()
    await bus.publish("image.deleted", event_data(image))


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
