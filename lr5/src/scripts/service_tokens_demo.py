"""Service-to-service calls with the services' own tokens (client credentials).

    python scripts/service_tokens_demo.py
1) the tokens the service clients get: scope and aud are just what each one needs;
2) a burst of uploads, thumbnails and public link views, then the token requests the
   services made meanwhile (svitlyna.tokens log): the token is cached until it expires;
3) the chain sharing -> gallery -> storage of /demo/chain, each hop with its own token.
"""

import json
import time

from common import compose, call, make_png, request, upload, wait_status
from oidc import decode, service_token

CLIENTS = ["svc-gallery", "svc-processing", "svc-sharing"]
SERVICES = ["gallery-service", "processing-service", "sharing-service", "storage-service"]


def logs(since: str, marker: str) -> list[str]:
    out = compose("logs", "--no-log-prefix", "--since", since, *SERVICES)
    return [line for line in out.splitlines() if marker in line]


def main() -> None:
    print("=== 1. tokens of the service clients (payload, signature not shown)")
    for cid in CLIENTS:
        p = decode(service_token(cid))[1]
        print(f"{cid}: " + json.dumps({k: p[k] for k in ("iss", "aud", "azp", "scope", "sub", "iat", "exp")}))

    print("\n=== token requests made by the services since they started")
    for line in logs("2h", "svitlyna.tokens"):
        print("  " + line)

    since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    print(f"\n=== 2. load from {since}: 5 uploads, 5 thumbnails, 5 views of a public link")
    album = call("POST", "/api/gallery/albums", {"title": "Service tokens"}, expect=201)
    ids = [upload(album["id"], f"s{i}.png", make_png(300, 200, seed=i))["id"] for i in range(5)]
    images = wait_status(ids)
    for i in images:
        assert request("GET", f"/api/gallery/images/{i['id']}/content?variant=thumbnail")[0] == 200
    link = call("POST", "/api/sharing/links", {"image_id": ids[0], "ttl_hours": 1}, expect=201)
    views = [request("GET", link["url"], token=None)[0] for _ in range(5)]
    print(f"  {len(images)} images {[i['status'] for i in images]}, link views {views}")
    stored = logs(since, "stored ")
    print(f"  storage-service calls with a service token in this window: {len(stored)} PUT, "
          f"by {sorted({line.rsplit(' for ', 1)[1] for line in stored})}")
    fresh = logs(since, "svitlyna.tokens")
    print(f"  new tokens requested by the services in this window: {len(fresh)}")
    for line in fresh:
        print("  " + line)

    print("\n=== 3. /demo/chain: user -> sharing (share:manage) -> gallery (svc-sharing, gallery:read-any) "
          "-> storage (svc-gallery, storage:read)")
    status, _, raw = request("GET", "/api/sharing/demo/chain?text=user")
    print(f"  {status} {raw.decode()}")


main()
