"""Basic scenario through the gateway: upload -> thumbnail -> public link.

Run from lr2/src after `docker compose up -d --build`:  python scripts/smoke.py
"""

import time

from common import call, make_png, request, upload, wait_ready

started = time.monotonic()

album = call("POST", "/api/gallery/albums", {"title": "Smoke test"}, expect=201)
print(f"album created: {album['id']}")

original = make_png(800, 600, seed=1)
image = upload(album["id"], "smoke.png", original)
print(f"uploaded {len(original)} bytes, image {image['id']} status {image['status']}")

t0 = time.monotonic()
image = wait_ready([image["id"]])[0]
print(f"status READY after {time.monotonic() - t0:.1f}s, {image['width']}x{image['height']}, "
      f"processed by {image['processed_by']}")

status, headers, thumb = request("GET", f"/api/storage/objects/thumbs/{image['thumbnail_key']}")
assert status == 200 and headers["content-type"] == "image/jpeg", status
print(f"thumbnail: {len(thumb)} bytes, {headers['content-type']}")

link = call("POST", "/api/sharing/links", {"image_id": image["id"], "ttl_hours": 1}, expect=201)
print(f"share link: {link['url']} (status {link['status']})")

status, headers, shared = request("GET", link["url"])
assert status == 200, status
assert shared == original, "shared bytes differ from the original"
print(f"public link opened: {status}, {len(shared)} bytes, identical to original; "
      f"served by {headers['x-instance']} via {headers['x-upstream-instance']}")

chain = call("GET", "/api/sharing/demo/chain?text=client")
print(f"demo chain: {chain['text']}")

call("DELETE", f"/api/gallery/images/{image['id']}", expect=204)
time.sleep(1.5)
status, _, _ = request("GET", link["url"])
print(f"after delete the link returns {status}")
assert status in (404, 410), status

print(f"SMOKE OK in {time.monotonic() - started:.1f}s")
