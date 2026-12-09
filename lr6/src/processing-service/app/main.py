"""processing-service: consumes image events and builds thumbnails.

Every event is recorded in the inbox in the same transaction as the outbox
row with the result, so a redelivered event is recognised and skipped.
It has no public API; the HTTP app serves only the Consul health check and /metrics.
"""

import asyncio
import io
import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from PIL import Image, ImageOps
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase
from svitlyna_common import (
    ClientCredentials,
    EventBus,
    OutboxRelay,
    Registration,
    ServiceClient,
    add_event,
    claim,
    inbox_table,
    instance_host,
    instrument,
    outbox_table,
)

SERVICE = "processing-service"
QUEUE = "processing.image-events"
THUMB_SIZE = 320  # longer side, px
REBUILD_ON = {"rotation", "reprocess"}  # image.updated changes that need a new thumbnail

log = logging.getLogger(SERVICE)


class Base(DeclarativeBase):
    pass


inbox = inbox_table(Base.metadata)
outbox = outbox_table(Base.metadata)

engine = create_async_engine(os.environ["DATABASE_URL"], pool_pre_ping=True)
Session = async_sessionmaker(engine, expire_on_commit=False)
bus = EventBus(os.environ["RABBITMQ_URL"])
relay = OutboxRelay(Session, outbox, bus)
storage = ServiceClient("storage-service", auth=ClientCredentials.from_env())
registration = Registration(SERVICE, port=8000)  # no traefik tags: not exposed


def make_thumbnail(original: bytes, rotation: int) -> tuple[bytes, int, int]:
    # raises PIL.UnidentifiedImageError / OSError on a file that is not an image
    with Image.open(io.BytesIO(original)) as img:
        img = ImageOps.exif_transpose(img)
        width, height = img.size
        if rotation:
            img = img.rotate(-rotation, expand=True)  # PIL rotates counter-clockwise
        img = img.convert("RGB")
        img.thumbnail((THUMB_SIZE, THUMB_SIZE))
        out = io.BytesIO()
        img.save(out, "JPEG", quality=85)
    return out.getvalue(), width, height


async def handle(event: dict, headers: dict) -> None:
    kind, data = event["type"], event["data"]
    image_id = data["image_id"]
    thumb_key = f"{image_id}.jpg"

    async with Session() as session, session.begin():
        if not await claim(session, inbox, QUEUE, event):
            log.info("duplicate %s %s skipped (inbox)", kind, event["event_id"])
            return

        if kind == "image.deleted":
            await storage.request("DELETE", f"/objects/thumbs/{thumb_key}")
            log.info("removed thumbnail of deleted image %s", image_id)
            return
        if kind == "image.updated" and not REBUILD_ON & set(data["changed"]):
            log.info("image %s updated (%s), thumbnail unchanged", image_id, ", ".join(data["changed"]))
            return

        r = await storage.request("GET", f"/objects/originals/{data['storage_key']}")
        if r.status_code == 404:
            # the saga was compensated (timeout) or the image deleted while the event waited
            # in the queue: retrying cannot help, the event is done
            log.warning("original of %s is gone, %s %s skipped", image_id, kind, event["event_id"])
            return
        r.raise_for_status()
        thumb, width, height = await asyncio.to_thread(make_thumbnail, r.content, data["rotation"])
        r = await storage.request(
            "PUT", f"/objects/thumbs/{thumb_key}", content=thumb, headers={"content-type": "image/jpeg"}
        )
        r.raise_for_status()

        # the result leaves through the outbox, committed together with the inbox row
        await add_event(session, outbox, "image.processed", {
            "image_id": image_id,
            "thumbnail_key": thumb_key,
            "width": width,
            "height": height,
            "rotation": data["rotation"],
            "processed_by": instance_host(),
        })
    relay.wake()
    log.info("thumbnail for %s done (%s, %dx%d)", image_id, kind, width, height)


async def create_schema() -> None:
    async with engine.begin() as conn:
        await conn.execute(text("SELECT pg_advisory_xact_lock(1002)"))
        await conn.run_sync(Base.metadata.create_all)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await create_schema()
    await bus.connect()
    await bus.consume(QUEUE, ["image.uploaded", "image.updated", "image.deleted"], handle)
    relay.start()
    await registration.register()
    yield
    await registration.deregister()
    await relay.stop()
    await bus.close()
    await storage.aclose()
    await engine.dispose()


app = FastAPI(title=SERVICE, lifespan=lifespan)
instrument(app, SERVICE)


@app.get("/health")
async def health():
    return {"status": "ok"}
