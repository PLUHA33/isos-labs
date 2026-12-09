"""Helpers for the scripts: HTTP over the gateway and test PNG generation (stdlib only).

Requests carry the access token of the test user (TEST_USER in .env, signed in through
the Authorization Code flow, see oidc.py) unless another token or None is given.
"""

import json
import struct
import sys
import time
import urllib.error
import urllib.request
import uuid
import zlib

GATEWAY = "http://localhost:8080"
USER = "<test user>"  # default of the token arguments
sys.stdout.reconfigure(encoding="utf-8")


def bearer(token: str | None) -> str | None:
    if token == USER:
        from oidc import user_token
        return user_token()
    return token


def request(method: str, path: str, body=None, headers=None, token: str | None = USER) -> tuple[int, dict, bytes]:
    data = None
    headers = dict(headers or {})
    if token := bearer(token):
        headers["Authorization"] = f"Bearer {token}"
    if isinstance(body, (dict, list)):
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    elif isinstance(body, bytes):
        data = body
    req = urllib.request.Request(GATEWAY + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, {k.lower(): v for k, v in r.headers.items()}, r.read()
    except urllib.error.HTTPError as e:
        return e.code, {k.lower(): v for k, v in e.headers.items()}, e.read()


def call(method: str, path: str, body=None, expect: int = 200, token: str | None = USER):
    status, headers, raw = request(method, path, body, token=token)
    if status != expect:
        raise SystemExit(f"{method} {path}: expected {expect}, got {status}: {raw[:300]!r}")
    return json.loads(raw) if raw and headers.get("content-type", "").startswith("application/json") else raw


def upload_request(album_id: str, file_name: str, data: bytes, content_type: str = "image/png",
                   token: str | None = USER) -> tuple[int, dict, bytes]:
    boundary = uuid.uuid4().hex
    body = (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{file_name}\"\r\n"
        f"Content-Type: {content_type}\r\n\r\n"
    ).encode() + data + f"\r\n--{boundary}--\r\n".encode()
    return request("POST", f"/api/gallery/albums/{album_id}/images", body,
                   {"Content-Type": f"multipart/form-data; boundary={boundary}"}, token=token)


def upload(album_id: str, file_name: str, data: bytes, content_type: str = "image/png",
           token: str | None = USER) -> dict:
    status, _, raw = upload_request(album_id, file_name, data, content_type, token)
    if status != 202:
        raise SystemExit(f"upload failed: {status} {raw[:300]!r}")
    return json.loads(raw)


def make_png(width: int, height: int, seed: int = 0) -> bytes:
    """A colour gradient PNG, different for every seed."""
    rows = bytearray()
    for y in range(height):
        rows.append(0)  # filter type: none
        for x in range(width):
            rows += bytes(((x * 255 // width + seed * 40) % 256,
                           (y * 255 // height + seed * 70) % 256,
                           (seed * 50 + 120) % 256))

    def chunk(tag: bytes, payload: bytes) -> bytes:
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", zlib.crc32(tag + payload))

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(bytes(rows))) + chunk(b"IEND", b"")


def wait_ready(image_ids: list[str], timeout: float = 60) -> list[dict]:
    deadline = time.monotonic() + timeout
    while True:
        images = [call("GET", f"/api/gallery/images/{i}") for i in image_ids]
        if all(i["status"] == "READY" for i in images):
            return images
        if time.monotonic() > deadline:
            raise SystemExit(f"not READY after {timeout}s: {[i['status'] for i in images]}")
        time.sleep(0.5)


# --- additions for the saga scenarios -------------------------------------------

import base64
import pathlib
import subprocess

SRC = pathlib.Path(__file__).resolve().parent.parent
ENV = dict(
    line.split("=", 1) for line in (SRC / ".env").read_text().splitlines()
    if line and not line.startswith("#")
)
BROKEN = b"this is a text file, not a JPEG\n" * 4


def wait_status(image_ids: list[str], statuses=("READY", "REJECTED"), timeout: float = 90) -> list[dict]:
    """Polls until every image is in one of the final statuses."""
    deadline = time.monotonic() + timeout
    while True:
        images = [call("GET", f"/api/gallery/images/{i}") for i in image_ids]
        if all(i["status"] in statuses for i in images):
            return images
        if time.monotonic() > deadline:
            raise SystemExit(f"timeout after {timeout}s: {[i['status'] for i in images]}")
        time.sleep(0.5)


def quota_used() -> int:
    return call("GET", "/api/gallery/quota")["used_bytes"]


def saga(image_id: str) -> dict:
    return call("GET", f"/api/gallery/images/{image_id}/saga")


def wait_saga(image_id: str, states=("COMPLETED", "COMPENSATED", "CANCELLED"), timeout: float = 10) -> dict:
    """Polls the saga until it reaches a final state: the image becomes REJECTED
    a few milliseconds before the compensation removes the original."""
    deadline = time.monotonic() + timeout
    while True:
        s = saga(image_id)
        if s["state"] in states or time.monotonic() > deadline:
            return s
        time.sleep(0.1)


def print_saga(image_id: str) -> None:
    s = saga(image_id)
    print(f"saga {image_id}: {s['state']}")
    for step in s["log"]:
        print(f"  {step['at'][11:23]} {step['state']:<13} [{step['by']}] {step['detail']}")


def storage_status(bucket: str, key: str) -> int:
    """HTTP status of GET for an object in storage (read-only route of the gateway),
    with the token of the test client svc-inspect (storage:read only)."""
    from oidc import service_token
    return request("GET", f"/api/storage/objects/{bucket}/{key}", token=service_token("svc-inspect"))[0]


def compose(*args: str) -> str:
    """Runs `docker compose ...` in src/ and returns its output."""
    r = subprocess.run(["docker", "compose", *args], cwd=SRC, capture_output=True,
                       text=True, encoding="utf-8")
    return r.stdout + r.stderr


def rabbit(method: str, path: str, body=None):
    """RabbitMQ management HTTP API with the local test credentials from .env."""
    auth = base64.b64encode(f"{ENV['RABBITMQ_USER']}:{ENV['RABBITMQ_PASSWORD']}".encode()).decode()
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        "http://localhost:15672/api" + path, data=data, method=method,
        headers={"Authorization": f"Basic {auth}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read() or b"null")


def psql(db: str, sql: str) -> str:
    """Runs SQL in the service database through `docker compose exec`."""
    return compose("exec", "-T", "postgres", "psql", "-U", db, "-d", db, "-c", sql)


def psql_value(db: str, sql: str) -> str:
    """A single value from SQL (unaligned, tuples only)."""
    return compose("exec", "-T", "postgres", "psql", "-U", db, "-d", db, "-tAc", sql).strip()


def republish(exchange: str, routing_key: str, envelope: dict) -> bool:
    """Publishes an envelope by hand through the management API (as a duplicate)."""
    r = rabbit("POST", f"/exchanges/%2F/{exchange}/publish", {
        "routing_key": routing_key,
        "payload": json.dumps(envelope),
        "payload_encoding": "string",
        "properties": {"message_id": envelope["event_id"], "type": envelope["type"],
                       "delivery_mode": 2, "content_type": "application/json"},
    })
    return r["routed"]


def wait_service(path: str = "/api/gallery/health", timeout: float = 60) -> float:
    """Waits until the gateway routes to the service again (it re-registers in Consul)."""
    t0 = time.monotonic()
    while request("GET", path)[0] != 200:
        if time.monotonic() - t0 > timeout:
            raise SystemExit(f"{path} is not reachable after {timeout}s")
        time.sleep(0.5)
    return time.monotonic() - t0
