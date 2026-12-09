"""processing-service: consumes image events and builds thumbnails.

It has no public API; the HTTP app exists only for the Consul health check.
"""

import asyncio
import io
import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from PIL import Image, ImageOps
from svitlyna_common import EventBus, Registration, ServiceClient, instance_host, setup_logging

SERVICE = "processing-service"
THUMB_SIZE = 320  # longer side, px

setup_logging()
log = logging.getLogger(SERVICE)

bus = EventBus(os.environ["RABBITMQ_URL"])
storage = ServiceClient("storage-service")
registration = Registration(SERVICE, port=8000)  # no traefik tags: not exposed


def make_thumbnail(original: bytes, rotation: int) -> tuple[bytes, int, int]:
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


async def handle(event: dict) -> None:
    kind, data = event["type"], event["data"]
    image_id = data["image_id"]
    thumb_key = f"{image_id}.jpg"

    if kind == "image.deleted":
        await storage.request("DELETE", f"/objects/thumbs/{thumb_key}")
        log.info("removed thumbnail of deleted image %s", image_id)
        return
    if kind == "image.updated" and "rotation" not in data["changed"]:
        log.info("image %s updated (%s), thumbnail unchanged", image_id, ", ".join(data["changed"]))
        return

    r = await storage.request("GET", f"/objects/originals/{data['storage_key']}")
    r.raise_for_status()
    thumb, width, height = await asyncio.to_thread(make_thumbnail, r.content, data["rotation"])
    r = await storage.request(
        "PUT", f"/objects/thumbs/{thumb_key}", content=thumb, headers={"content-type": "image/jpeg"}
    )
    r.raise_for_status()

    await bus.publish(
        "image.processed",
        {
            "image_id": image_id,
            "thumbnail_key": thumb_key,
            "width": width,
            "height": height,
            "rotation": data["rotation"],
            "processed_by": instance_host(),
        },
    )
    log.info("thumbnail for %s done (%s, %dx%d)", image_id, kind, width, height)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await bus.connect()
    await bus.consume(
        "processing.image-events", ["image.uploaded", "image.updated", "image.deleted"], handle
    )
    await registration.register()
    yield
    await registration.deregister()
    await bus.close()
    await storage.aclose()


app = FastAPI(title=SERVICE, lifespan=lifespan)


@app.get("/health")
async def health():
    return {"status": "ok"}
