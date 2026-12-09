"""Basic scenario through the gateway.

Happy path: upload -> READY, saga COMPLETED, quota reserved -> public link -> delete.
Failure: a text file named .jpg -> REJECTED, saga COMPENSATED, quota returned.

Run from lr3/src after `docker compose up -d --build`:  python scripts/smoke.py
"""

import time

from common import (
    BROKEN, call, make_png, quota_used, request, saga, storage_status, upload, wait_saga,
    wait_status,
)

started = time.monotonic()

album = call("POST", "/api/gallery/albums", {"title": "Smoke test"}, expect=201)
print(f"album created: {album['id']}")
used0 = quota_used()

original = make_png(800, 600, seed=1)
image = upload(album["id"], "smoke.png", original)
print(f"uploaded {len(original)} bytes, image {image['id']} status {image['status']}")

t0 = time.monotonic()
image = wait_status([image["id"]])[0]
assert image["status"] == "READY", image
print(f"status READY after {time.monotonic() - t0:.1f}s, {image['width']}x{image['height']}, "
      f"processed by {image['processed_by']}")
s = saga(image["id"])
assert s["state"] == "COMPLETED", s
print(f"saga {s['state']}: " + " -> ".join(step["state"] for step in s["log"]))
assert quota_used() == used0 + len(original)
print(f"quota used {used0} -> {quota_used()} B")

status, headers, thumb = request("GET", f"/api/storage/objects/thumbs/{image['thumbnail_key']}")
assert status == 200 and headers["content-type"] == "image/jpeg", status
print(f"thumbnail: {len(thumb)} bytes, {headers['content-type']}")

link = call("POST", "/api/sharing/links", {"image_id": image["id"], "ttl_hours": 1}, expect=201)
status, headers, shared = request("GET", link["url"])
assert status == 200 and shared == original, status
print(f"public link {link['url']} opened: {status}, identical to original")

bad = upload(album["id"], "broken.jpg", BROKEN, content_type="image/jpeg")
t0 = time.monotonic()
bad = wait_status([bad["id"]])[0]
assert bad["status"] == "REJECTED", bad
s = wait_saga(bad["id"])
assert s["state"] == "COMPENSATED", s
assert storage_status("originals", bad["id"] + ".jpg") == 404
print(f"broken file: REJECTED after {time.monotonic() - t0:.1f}s ({bad['reject_reason']}), "
      f"saga " + " -> ".join(step["state"] for step in s["log"]) + ", original removed")
assert quota_used() == used0 + len(original), quota_used()
print(f"quota used after compensation: {quota_used()} B")

call("DELETE", f"/api/gallery/images/{image['id']}", expect=204)
call("DELETE", f"/api/gallery/images/{bad['id']}", expect=204)
time.sleep(1.5)
status, _, _ = request("GET", link["url"])
assert status in (404, 410), status
assert quota_used() == used0
print(f"after delete the link returns {status}, quota used {quota_used()} B")

print(f"SMOKE OK in {time.monotonic() - started:.1f}s")
