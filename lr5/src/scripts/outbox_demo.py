"""Outbox with the broker down: the upload succeeds, the event waits in the outbox.

    python scripts/outbox_demo.py
"""

import time

from common import call, compose, make_png, psql, upload, wait_status

OUTBOX_SQL = ("SELECT id, event_type, payload->'data'->>'image_id' AS image_id, created_at::time(3), "
              "published_at::time(3), published_by FROM outbox WHERE payload->'data'->>'image_id' = '{}'")

album = call("POST", "/api/gallery/albums", {"title": "Outbox demo"}, expect=201)

print("$ docker compose stop rabbitmq")
print(compose("stop", "rabbitmq").strip())

t0 = time.monotonic()
image = upload(album["id"], "while-broker-down.png", make_png(640, 480, seed=5))
print(f"\nupload with RabbitMQ stopped: 202, image {image['id']} {image['status']} "
      f"({time.monotonic() - t0:.2f}s)")
time.sleep(3)
print(psql("gallery", OUTBOX_SQL.format(image["id"])).rstrip())
logs = [line for line in compose("logs", "--no-log-prefix", "gallery-service").splitlines()
        if "outbox:" in line or "Connection" in line]
print("\n".join(logs[-3:]))

print("\n$ docker compose start rabbitmq")
print(compose("start", "rabbitmq").strip())
t1 = time.monotonic()
image = wait_status([image["id"]], timeout=120)[0]
print(f"\nstatus {image['status']} {time.monotonic() - t1:.1f}s after `docker compose start`, "
      f"processed by {image['processed_by']}")
print(psql("gallery", OUTBOX_SQL.format(image["id"])).rstrip())
