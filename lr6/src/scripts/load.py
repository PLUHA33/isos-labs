"""Load through the gateway with tokens of the test users: reads, uploads, public links and
a share of requests that fail on purpose (404, 401, 415, 422 and broken files that end in
the DLQ and a compensated saga).

    python scripts/load.py [seconds] [workers] [--no-broken]      defaults: 120 s, 4 workers

--no-broken leaves the broken files out of the mix: the background load of the incidents
(scripts/incident.py) models the ordinary traffic of a healthy system, where uploads that are
not images do not happen; their retries, dead letters and compensations are shown on their own
by this script without the flag and by scripts/trace_demo.py.

Prints the client-side counts by operation and status; the server-side latency, throughput
and error rate are taken from Prometheus (scripts/promql.py).
"""

import json
import random
import sys
import threading
import time
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from common import BROKEN, ENV, call, make_png, request, upload, upload_request
from oidc import user_token

ARGS = [a for a in sys.argv[1:] if not a.startswith("--")]
SECONDS = float(ARGS[0]) if ARGS else 120
WORKERS = int(ARGS[1]) if len(ARGS) > 1 else 4
NO_BROKEN = "--no-broken" in sys.argv


class User:
    """Album with a few READY images, prepared before the load starts."""

    def __init__(self, name: str):
        self.name = name
        album = call("POST", "/api/gallery/albums", {"title": f"Load {time.strftime('%H:%M:%S')}"},
                     expect=201, token=self.token)
        self.album = album["id"]
        self.images = [upload(self.album, f"seed-{seed}.png", make_png(320, 240, seed), token=self.token)["id"]
                       for seed in range(3)]
        deadline = time.monotonic() + 60
        while any(call("GET", f"/api/gallery/images/{i}", token=self.token)["status"] != "READY"
                  for i in self.images):
            if time.monotonic() > deadline:
                raise SystemExit("seed images are not READY after 60 s")
            time.sleep(0.5)
        self.links: list[str] = []
        self.uploaded: list[str] = list(self.images)
        self.lock = threading.Lock()

    @property
    def token(self) -> str:
        """Access tokens live 5 min; oidc.user_token signs in again shortly before expiry."""
        return user_token(self.name)


def op_list_albums(u: User):
    return request("GET", "/api/gallery/albums", token=u.token)[0]


def op_list_images(u: User):
    return request("GET", f"/api/gallery/albums/{u.album}/images", token=u.token)[0]


def op_read_image(u: User):
    return request("GET", f"/api/gallery/images/{random.choice(u.images)}", token=u.token)[0]


def op_thumbnail(u: User):
    return request("GET", f"/api/gallery/images/{random.choice(u.images)}/content?variant=thumbnail",
                   token=u.token)[0]


def op_quota(u: User):
    return request("GET", "/api/gallery/quota", token=u.token)[0]


def remember(u: User, response: tuple[int, dict, bytes]) -> int:
    if response[0] == 202:
        with u.lock:
            u.uploaded.append(json.loads(response[2])["id"])
    return response[0]


def op_upload(u: User):
    seed = random.randrange(1000)
    return remember(u, upload_request(u.album, f"load-{seed}.png", make_png(160, 120, seed), token=u.token))


def op_share(u: User):
    status, _, raw = request("POST", "/api/sharing/links",
                             {"image_id": random.choice(u.images), "ttl_hours": 1}, token=u.token)
    if status == 201:
        with u.lock:
            u.links.append(json.loads(raw)["url"])
    return status


def op_open_link(u: User):
    with u.lock:
        url = random.choice(u.links) if u.links else None
    if url is None:
        return op_share(u)
    return request("GET", url, token=None)[0]


def op_missing_image(u: User):  # 404
    return request("GET", f"/api/gallery/images/{uuid.uuid4()}", token=u.token)[0]


def op_no_token(u: User):  # 401
    return request("GET", "/api/gallery/albums", token=None)[0]


def op_wrong_type(u: User):  # 415
    return upload_request(u.album, "notes.txt", b"plain text", content_type="text/plain", token=u.token)[0]


def op_bad_ttl(u: User):  # 422
    return request("POST", "/api/sharing/links", {"image_id": random.choice(u.images), "ttl_hours": 0},
                   token=u.token)[0]


def op_broken_file(u: User):  # 202, then 3 attempts in processing, DLQ and compensation
    return remember(u, upload_request(u.album, "broken.jpg", BROKEN, content_type="image/jpeg", token=u.token))


OPERATIONS = [  # (function, weight)
    (op_list_albums, 18), (op_list_images, 16), (op_read_image, 14), (op_thumbnail, 12), (op_quota, 6),
    # one processing instance makes about 10 thumbnails/s, and a broken file holds it for ~2 s
    # of retry pauses, so uploads stay a small share of the mix
    (op_upload, 2), (op_share, 3), (op_open_link, 7),
    (op_missing_image, 6), (op_no_token, 4), (op_wrong_type, 2), (op_bad_ttl, 2), (op_broken_file, 0.05),
]
if NO_BROKEN:
    OPERATIONS = [(fn, w) for fn, w in OPERATIONS if fn is not op_broken_file]


def worker(users: list[User], deadline: float, counts: Counter, lock: threading.Lock) -> None:
    functions, weights = zip(*OPERATIONS)
    while time.monotonic() < deadline:
        fn = random.choices(functions, weights)[0]
        try:
            status = fn(random.choice(users))
        except Exception as exc:  # connection errors count too
            status = type(exc).__name__
        with lock:
            counts[(fn.__name__.removeprefix("op_"), status)] += 1


def main() -> None:
    users = [User(ENV["TEST_USER"]), User(ENV["TEST_USER2"])]
    print(f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} load start: {SECONDS:.0f} s, {WORKERS} workers, "
          f"users {ENV['TEST_USER']} and {ENV['TEST_USER2']}" + (", no broken files" if NO_BROKEN else ""),
          flush=True)
    counts: Counter = Counter()
    lock = threading.Lock()
    started = time.monotonic()
    deadline = started + SECONDS
    with ThreadPoolExecutor(WORKERS) as pool:
        for _ in range(WORKERS):
            pool.submit(worker, users, deadline, counts, lock)
    elapsed = time.monotonic() - started
    total = sum(counts.values())
    print(f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} load end: {total} requests in {elapsed:.0f} s "
          f"({total / elapsed:.1f} req/s on the client)")
    for (name, status), n in sorted(counts.items(), key=lambda kv: (kv[0][0], str(kv[0][1]))):
        print(f"  {name:<14} {status!s:<6} {n}")
    # the quota of the test users is 50 MB: images of this run are deleted again
    jobs = [(u, image_id) for u in users for image_id in u.uploaded]
    with ThreadPoolExecutor(WORKERS) as pool:
        deleted = Counter(pool.map(
            lambda job: request("DELETE", f"/api/gallery/images/{job[1]}", token=job[0].token)[0], jobs))
    print(f"cleanup: DELETE of {len(jobs)} uploaded images -> {dict(deleted)}")


if __name__ == "__main__":
    main()
