"""storage-service: binary objects (originals and thumbnails) in MinIO."""

import hashlib
import io
import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from minio import Minio
from minio.error import S3Error
from svitlyna_common import Registration, add_instance_header, instance_host, setup_logging

SERVICE = "storage-service"
BUCKETS = ("originals", "thumbs")

setup_logging()
log = logging.getLogger(SERVICE)

minio = Minio(
    os.environ["MINIO_ENDPOINT"],
    access_key=os.environ["MINIO_ACCESS_KEY"],
    secret_key=os.environ["MINIO_SECRET_KEY"],
    secure=False,
)
registration = Registration(
    SERVICE,
    port=8000,
    tags=[
        "traefik.enable=true",
        # only reading objects is exposed to the browser (thumbnails)
        "traefik.http.routers.storage.rule=PathPrefix(`/api/storage/objects`) && Method(`GET`)",
        "traefik.http.routers.storage.middlewares=storage-strip",
        "traefik.http.middlewares.storage-strip.stripprefix.prefixes=/api/storage",
    ],
)


def ensure_buckets() -> None:
    for bucket in BUCKETS:
        try:
            if not minio.bucket_exists(bucket):
                minio.make_bucket(bucket)
        except S3Error as exc:
            # another instance may have created it at the same moment
            if exc.code not in ("BucketAlreadyOwnedByYou", "BucketAlreadyExists"):
                raise


@asynccontextmanager
async def lifespan(app: FastAPI):
    await run_in_threadpool(ensure_buckets)
    await registration.register()
    yield
    await registration.deregister()


app = FastAPI(title=SERVICE, lifespan=lifespan)
add_instance_header(app, SERVICE)


def check_bucket(bucket: str) -> None:
    if bucket not in BUCKETS:
        raise HTTPException(404, f"unknown bucket {bucket}")


@app.get("/health")
def health():
    return {"status": "ok"}


@app.put("/objects/{bucket}/{key:path}", status_code=201)
async def put_object(bucket: str, key: str, request: Request):
    check_bucket(bucket)
    data = await request.body()
    content_type = request.headers.get("content-type", "application/octet-stream")
    await run_in_threadpool(
        minio.put_object, bucket, key, io.BytesIO(data), len(data), content_type=content_type
    )
    log.info("stored %s/%s (%d bytes)", bucket, key, len(data))
    return {"bucket": bucket, "key": key, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}


@app.get("/objects/{bucket}/{key:path}")
def get_object(bucket: str, key: str):
    check_bucket(bucket)
    try:
        obj = minio.get_object(bucket, key)
    except S3Error as exc:
        if exc.code == "NoSuchKey":
            raise HTTPException(404, "object not found")
        raise
    try:
        data = obj.read()
        content_type = obj.headers.get("Content-Type", "application/octet-stream")
    finally:
        obj.close()
        obj.release_conn()
    return Response(data, media_type=content_type, headers={"Cache-Control": "no-cache"})


@app.delete("/objects/{bucket}/{key:path}", status_code=204)
def delete_object(bucket: str, key: str):
    check_bucket(bucket)
    minio.remove_object(bucket, key)
    log.info("deleted %s/%s", bucket, key)


@app.get("/demo/chain")
def demo_chain(text: str = ""):
    # last hop of the demo chain sharing -> gallery -> storage
    return {"text": f"{text} -> {SERVICE}@{instance_host()}"}
