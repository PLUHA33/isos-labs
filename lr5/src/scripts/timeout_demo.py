"""Saga timeout: processing-service is stopped, gallery rolls the saga back by itself.
Then processing is started again and the late delivery must not change REJECTED.

    python scripts/timeout_demo.py
"""

import time

from common import (
    call, compose, make_png, print_saga, quota_used, saga, storage_status, upload, wait_status,
)

album = call("POST", "/api/gallery/albums", {"title": "Timeout demo"}, expect=201)

print("$ docker compose stop processing-service")
print(compose("stop", "processing-service").strip())

before = quota_used()
image = upload(album["id"], "nobody-processes-me.png", make_png(800, 600, seed=7))
image_id, key = image["id"], image["id"] + ".png"
t0 = time.monotonic()
print(f"\nuploaded image {image_id}: {image['status']}, {image['byte_size']} B")
print(f"quota used: before {before} B, after upload {quota_used()} B")

image = wait_status([image_id], timeout=120)[0]
print(f"\nstatus {image['status']} after {time.monotonic() - t0:.1f}s: {image['reject_reason']}")
print(f"quota used after compensation: {quota_used()} B")
print(f"original in storage: GET originals/{key} -> {storage_status('originals', key)}")

print("\n$ docker compose start processing-service")
print(compose("start", "processing-service").strip())
time.sleep(25)  # the waiting message is delivered and handled (or dead-lettered)
image = call("GET", f"/api/gallery/images/{image_id}")
print(f"\n25 s after processing-service is back: status {image['status']}, "
      f"quota used {quota_used()} B")
print_saga(image_id)
logs = [line for line in compose("logs", "--no-log-prefix", "processing-service",
                                 "gallery-service").splitlines()
        if image_id in line or (image.get("id") and "dead letter" in line and image_id in line)]
print("\n".join(sorted(logs)))
