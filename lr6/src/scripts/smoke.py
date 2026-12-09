"""Basic scenario through the gateway with tokens (no LLM).

The test user signs in through the Authorization Code flow with PKCE (oidc.py).
Happy path: upload -> READY, saga COMPLETED, quota reserved -> thumbnail -> public
link opened anonymously -> delete. Failure: a text file named .jpg -> REJECTED,
saga COMPENSATED. Then a few 401/403/404 checks.

Run from lr6/src after `docker compose up -d --build`:  python scripts/smoke.py
"""

import time

from common import (
    BROKEN, ENV, call, make_png, quota_used, request, saga, storage_status, upload, wait_saga,
    wait_status,
)
from oidc import decode, service_token, user_token

started = time.monotonic()
token = user_token()
claims = decode(token)[1]
print(f"signed in as {claims['preferred_username']} (sub {claims['sub']}), scope {claims['scope']!r}")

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

status, headers, thumb = request("GET", f"/api/gallery/images/{image['id']}/content?variant=thumbnail")
assert status == 200 and headers["content-type"] == "image/jpeg", status
print(f"thumbnail through gallery-service: {len(thumb)} bytes, {headers['content-type']}")

link = call("POST", "/api/sharing/links", {"image_id": image["id"], "ttl_hours": 1}, expect=201)
status, headers, shared = request("GET", link["url"], token=None)
assert status == 200 and shared == original, status
print(f"public link {link['url']} opened without a token: {status}, identical to original")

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

print("negative checks:")


def expect(label: str, method: str, path: str, want: int, body=None, token=None) -> None:
    status, headers, raw = request(method, path, body, token=token)
    challenge = headers.get("www-authenticate", "")
    print(f"  {label}: {status}" + (f"  WWW-Authenticate: {challenge}" if challenge else ""))
    assert status == want, (status, raw[:200])


expect("no token, GET /api/gallery/albums", "GET", "/api/gallery/albums", 401)
expect("user token on storage-service (aud)", "GET",
       f"/api/storage/objects/thumbs/{image['thumbnail_key']}", 401, token=token)
expect("only gallery:read, POST /api/gallery/albums", "POST", "/api/gallery/albums", 403,
       {"title": "x"}, token=user_token(scope="openid gallery:read"))
expect(f"{ENV['TEST_USER2']} reads the image of {ENV['TEST_USER']}", "GET",
       f"/api/gallery/images/{image['id']}", 404, token=user_token(ENV["TEST_USER2"]))
expect("svc-processing creates a public link", "POST", "/api/sharing/links", 401,
       {"image_id": image["id"]}, token=service_token("svc-processing"))

call("DELETE", f"/api/gallery/images/{image['id']}", expect=204)
call("DELETE", f"/api/gallery/images/{bad['id']}", expect=204)
time.sleep(1.5)
status, _, _ = request("GET", link["url"], token=None)
assert status in (404, 410), status
assert quota_used() == used0
print(f"after delete the link returns {status}, quota used {quota_used()} B")

print(f"SMOKE OK in {time.monotonic() - started:.1f}s")
