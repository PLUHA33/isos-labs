"""Several gallery instances: every outbox row is published exactly once.

The broker is stopped while N images are uploaded, so N unpublished rows pile
up in the outbox; after the start all relays reconnect at the same moment and
compete for the backlog (FOR UPDATE SKIP LOCKED).

    docker compose up -d --scale gallery-service=3 --scale processing-service=3
    python scripts/relay_scale_demo.py [N]
"""

import sys
import time

from common import call, compose, make_png, psql, psql_value, rabbit, upload, wait_status

N = int(sys.argv[1]) if len(sys.argv) > 1 else 30
QUEUE = "processing.image-events"


def queue_published() -> int:
    return rabbit("GET", f"/queues/%2F/{QUEUE}").get("message_stats", {}).get("publish", 0)


print("gallery-service instances: " + ", ".join(
    line.split()[0] for line in compose("ps", "--format", "{{.Name}}", "gallery-service").split()))
first_id = int(psql_value("gallery", "SELECT coalesce(max(id), 0) FROM outbox")) + 1
started = psql_value("processing", "SELECT now()")

print("$ docker compose stop rabbitmq")
print(compose("stop", "rabbitmq").strip())
album = call("POST", "/api/gallery/albums", {"title": "Relay demo"}, expect=201)
ids = []
for i in range(N):
    img = upload(album["id"], f"relay-{i + 1:02d}.png", make_png(320, 240, seed=i))
    ids.append(img["id"])
print(f"uploaded {N} images with the broker down")
print(psql("gallery", f"SELECT count(*) AS unpublished FROM outbox WHERE id >= {first_id} "
                      "AND published_at IS NULL").rstrip())

print("$ docker compose start rabbitmq")
print(compose("start", "rabbitmq").strip())
images = wait_status(ids, timeout=180)
print(f"statuses: { {s: sum(i['status'] == s for i in images) for s in ('READY', 'REJECTED')} }")
time.sleep(8)

print(psql("gallery", "SELECT published_by, count(*) AS rows, min(published_at)::time(3) AS first, "
                      f"max(published_at)::time(3) AS last FROM outbox WHERE id >= {first_id} "
                      "GROUP BY published_by ORDER BY published_by").rstrip())
# statistics of the management plugin start from zero after the broker restart,
# so this is the number of messages routed into the queue since `start`
print(f"messages routed into {QUEUE} since the broker start: {queue_published()}")
print(psql("processing", "SELECT count(*) AS inbox_rows, count(DISTINCT event_id) AS distinct_events "
                         f"FROM inbox WHERE event_type = 'image.uploaded' AND received_at >= '{started}'").rstrip())
dups = sum("duplicate" in line for line in
           compose("logs", "--no-log-prefix", "--since", started.replace(" ", "T"),
                   "processing-service").splitlines())
print(f"'duplicate ... skipped' lines in processing-service logs: {dups}")
