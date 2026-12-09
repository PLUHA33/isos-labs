"""Helpers for the scripts: HTTP over the gateway and test PNG generation (stdlib only)."""

import json
import struct
import time
import urllib.error
import urllib.request
import uuid
import zlib

GATEWAY = "http://localhost:8080"


def request(method: str, path: str, body=None, headers=None) -> tuple[int, dict, bytes]:
    data = None
    headers = dict(headers or {})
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


def call(method: str, path: str, body=None, expect: int = 200):
    status, headers, raw = request(method, path, body)
    if status != expect:
        raise SystemExit(f"{method} {path}: expected {expect}, got {status}: {raw[:300]!r}")
    return json.loads(raw) if raw and headers.get("content-type", "").startswith("application/json") else raw


def upload(album_id: str, file_name: str, data: bytes, content_type: str = "image/png") -> dict:
    boundary = uuid.uuid4().hex
    body = (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{file_name}\"\r\n"
        f"Content-Type: {content_type}\r\n\r\n"
    ).encode() + data + f"\r\n--{boundary}--\r\n".encode()
    status, _, raw = request(
        "POST", f"/api/gallery/albums/{album_id}/images", body,
        {"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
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
