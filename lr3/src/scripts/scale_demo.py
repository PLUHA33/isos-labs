"""Shows how requests and messages are spread over scaled instances.

    docker compose up -d --scale sharing-service=2 --scale gallery-service=3 \
        --scale storage-service=2 --scale processing-service=3
    python scripts/scale_demo.py [requests] [images]
"""

import json
import sys
import urllib.request
from collections import Counter

from common import call, make_png, upload, wait_ready

CONSUL = "http://localhost:8500"
N_REQUESTS = int(sys.argv[1]) if len(sys.argv) > 1 else 30
N_IMAGES = int(sys.argv[2]) if len(sys.argv) > 2 else 30


def healthy_instances(service: str) -> list[str]:
    with urllib.request.urlopen(f"{CONSUL}/v1/health/service/{service}?passing=true") as r:
        entries = json.load(r)
    return sorted(f"{e['Service']['Meta']['hostname']} ({e['Service']['Address']})" for e in entries)


print("Healthy instances in Consul:")
for service in ("sharing-service", "gallery-service", "storage-service", "processing-service"):
    print(f"  {service}: {', '.join(healthy_instances(service))}")

# 1. Synchronous chain: gateway -> sharing -> gallery -> storage
print(f"\n{N_REQUESTS} requests to GET /api/sharing/demo/chain")
counters = {name: Counter() for name in ("sharing-service", "gallery-service", "storage-service")}
for i in range(N_REQUESTS):
    text = call("GET", f"/api/sharing/demo/chain?text=req{i + 1:02d}")["text"]
    if i < 3:
        print(f"  {text}")
    for hop in text.split(" -> ")[1:]:
        service, host = hop.split("@")
        counters[service][host] += 1
for service, counter in counters.items():
    print(f"  {service}: " + ", ".join(f"{h}={n}" for h, n in sorted(counter.items())))

# 2. Asynchronous: images uploaded at once, thumbnails built by competing consumers
print(f"\nUploading {N_IMAGES} images")
album = call("POST", "/api/gallery/albums", {"title": "Scale demo"}, expect=201)
ids = [upload(album["id"], f"scale-{i + 1:02d}.png", make_png(640, 480, seed=i))["id"] for i in range(N_IMAGES)]
images = wait_ready(ids, timeout=120)
by_consumer = Counter(i["processed_by"] for i in images)
print("  thumbnails per processing-service instance: "
      + ", ".join(f"{h}={n}" for h, n in sorted(by_consumer.items())))
