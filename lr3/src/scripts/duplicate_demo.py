"""Idempotency: events published a second time by hand through the RabbitMQ
management API must not produce a second thumbnail or a second quota release.

    python scripts/duplicate_demo.py
"""

import json
import time
import uuid

from common import (
    BROKEN, call, compose, make_png, print_saga, psql_value, quota_used, republish, upload,
    wait_status,
)


def outbox_event(db: str, event_type: str, image_id: str) -> dict:
    return json.loads(psql_value(db, (
        f"SELECT payload FROM outbox WHERE event_type = '{event_type}' "
        f"AND payload->'data'->>'image_id' = '{image_id}' ORDER BY id LIMIT 1")))


def count_logs(service: str, text: str) -> int:
    return sum(text in line for line in compose("logs", "--no-log-prefix", service).splitlines())


album = call("POST", "/api/gallery/albums", {"title": "Duplicates"}, expect=201)

# 1. image.uploaded delivered twice to processing-service
good = wait_status([upload(album["id"], "good.png", make_png(640, 480, seed=9))["id"]])[0]
gid = good["id"]
uploaded = outbox_event("gallery", "image.uploaded", gid)
processed = outbox_event("processing", "image.processed", gid)
thumbs_before = count_logs("storage-service", f"stored thumbs/{gid}.jpg")
print(f"READY image {gid}, thumbnails stored so far: {thumbs_before}")
print(f"republish image.uploaded {uploaded['event_id']}: routed "
      f"{republish('svitlyna.events', 'image.uploaded', uploaded)}")
# 2. image.processed delivered twice to gallery-service
print(f"republish image.processed {processed['event_id']}: routed "
      f"{republish('svitlyna.events', 'image.processed', processed)}")
time.sleep(3)
print(f"thumbnails stored after the duplicate: {count_logs('storage-service', f'stored thumbs/{gid}.jpg')}")
print("inbox rows in processing for this event: " + psql_value(
    "processing", f"SELECT count(*) FROM inbox WHERE event_id = '{uploaded['event_id']}'"))
print("inbox rows in gallery for image.processed: " + psql_value(
    "gallery", f"SELECT count(*) FROM inbox WHERE event_id = '{processed['event_id']}'"))

# 3. the dead letter delivered twice to gallery's compensation handler
bad = wait_status([upload(album["id"], "bad.jpg", BROKEN, content_type="image/jpeg")["id"]])[0]
bid = bad["id"]
dead = outbox_event("gallery", "image.uploaded", bid)
used = quota_used()
print(f"\nREJECTED image {bid}, quota used {used} B")
print(f"republish dead letter {dead['event_id']} into the DLQ: routed "
      f"{republish('amq.default', 'processing.image-events.dlq', dead)}")

# 4. a late image.processed (new event id) for the rejected image
late = {**processed, "event_id": str(uuid.uuid4()),
        "data": {**processed["data"], "image_id": bid, "thumbnail_key": f"{bid}.jpg"}}
print(f"publish late image.processed {late['event_id']} for the REJECTED image: routed "
      f"{republish('svitlyna.events', 'image.processed', late)}")
time.sleep(3)
bad = call("GET", f"/api/gallery/images/{bid}")
print(f"after duplicates: status {bad['status']}, quota used {quota_used()} B")
print_saga(bid)

print()
ids = (uploaded["event_id"], processed["event_id"], dead["event_id"], late["event_id"])
for line in sorted(compose("logs", "--no-log-prefix", "processing-service", "gallery-service").splitlines()):
    if any(i in line for i in ids) and ("skipped" in line or "ignored" in line):
        print(line)
