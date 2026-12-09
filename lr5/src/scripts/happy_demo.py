"""Happy path of the upload saga with the database rows behind it.

    python scripts/happy_demo.py
"""

import time

from common import call, make_png, print_saga, psql, psql_value, quota_used, upload, wait_status

album = call("POST", "/api/gallery/albums", {"title": "Happy path"}, expect=201)
before = quota_used()
image = upload(album["id"], "happy.png", make_png(800, 600, seed=4))
iid = image["id"]
t0 = time.monotonic()
image = wait_status([iid])[0]
print(f"image {iid}: {image['status']} after {time.monotonic() - t0:.1f}s, "
      f"quota used {before} -> {quota_used()} B")
print_saga(iid)

print("\n-- gallery: outbox")
print(psql("gallery", (
    "SELECT id, event_type, event_id, created_at::time(3), published_at::time(3), published_by "
    f"FROM outbox WHERE payload->'data'->>'image_id' = '{iid}'")).rstrip())
print("\n-- gallery: upload_sagas")
print(psql("gallery", (
    "SELECT state, byte_size, started_at::time(3), updated_at::time(3) "
    f"FROM upload_sagas WHERE image_id = '{iid}'")).rstrip())
event_id = psql_value("gallery", "SELECT event_id FROM outbox WHERE event_type = 'image.uploaded' "
                                 f"AND payload->'data'->>'image_id' = '{iid}'")
print("\n-- processing: inbox")
print(psql("processing", "SELECT consumer, event_id, event_type, received_at::time(3), handled_by "
                         f"FROM inbox WHERE event_id = '{event_id}'").rstrip())
print("\n-- processing: outbox")
print(psql("processing", (
    "SELECT id, event_type, created_at::time(3), published_at::time(3), published_by "
    f"FROM outbox WHERE payload->'data'->>'image_id' = '{iid}'")).rstrip())
result_id = psql_value("processing", "SELECT event_id FROM outbox "
                                     f"WHERE payload->'data'->>'image_id' = '{iid}'")
print("\n-- gallery: inbox")
print(psql("gallery", "SELECT consumer, event_id, event_type, received_at::time(3), handled_by "
                      f"FROM inbox WHERE event_id = '{result_id}'").rstrip())
