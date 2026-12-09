"""Consumer failure: a text file named .jpg -> 3 attempts -> DLQ -> compensation.

    python scripts/failure_demo.py [--hold]

With --hold gallery-service is stopped right after the upload, so the
dead-lettered message stays in the DLQ and can be inspected; then gallery is
started again and compensates the saga.
"""

import sys
import time

from common import (
    BROKEN, call, compose, print_saga, psql, quota_used, rabbit, storage_status, upload,
    wait_service, wait_status,
)

DLQ = "processing.image-events.dlq"
hold = "--hold" in sys.argv

album = call("POST", "/api/gallery/albums", {"title": "Broken files"}, expect=201)
before = quota_used()
print(f"quota used before upload: {before} B")

image = upload(album["id"], "not-a-photo.jpg", BROKEN, content_type="image/jpeg")
image_id, key = image["id"], image["id"] + ".jpg"
print(f"uploaded {len(BROKEN)} B as image/jpeg -> {image['status']}, image {image_id}")
print(f"quota used after upload:  {quota_used()} B")
print(f"original in storage: GET originals/{key} -> {storage_status('originals', key)}")
t0 = time.monotonic()

if hold:
    print("\n$ docker compose stop gallery-service")
    print(compose("stop", "gallery-service").strip())
    for _ in range(60):
        q = rabbit("GET", f"/queues/%2F/{DLQ}")
        if q.get("messages_ready", 0) >= 1:
            break
        time.sleep(0.5)
    print(f"\nDLQ {DLQ}: ready {q['messages_ready']}, consumers {q['consumers']}")
    msg = rabbit("POST", f"/queues/%2F/{DLQ}/get",
                 {"count": 1, "ackmode": "ack_requeue_true", "encoding": "auto"})[0]
    props = msg["properties"]
    h = props["headers"]
    print(f"message {props['message_id']} type {props['type']}, routing key {msg['routing_key']}")
    print(f"  x-first-death-queue  {h.get('x-first-death-queue')}")
    print(f"  x-first-death-reason {h.get('x-first-death-reason')}")
    for d in h.get("x-death", []):
        print(f"  x-death: queue {d['queue']}, reason {d['reason']}, count {d['count']}, "
              f"routing keys {d['routing-keys']}")
    print(psql("gallery", f"SELECT status, byte_size FROM images WHERE id = '{image_id}'").rstrip())
    print(psql("gallery", "SELECT used_bytes FROM user_quota").rstrip())
    print("\n$ docker compose start gallery-service")
    print(compose("start", "gallery-service").strip())
    print(f"gateway routes to gallery-service again after {wait_service():.1f}s")

image = wait_status([image_id], timeout=120)[0]
print(f"\nstatus {image['status']} after {time.monotonic() - t0:.1f}s: {image['reject_reason']}")
print(f"quota used after compensation: {quota_used()} B")
print(f"original in storage: GET originals/{key} -> {storage_status('originals', key)}")
print_saga(image_id)
time.sleep(6)  # management statistics are refreshed every 5 s
q = rabbit("GET", f"/queues/%2F/{DLQ}")
print(f"DLQ {DLQ}: ready {q['messages_ready']}, unacked {q['messages_unacknowledged']}")
