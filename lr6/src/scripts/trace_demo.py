"""One request through the whole system by its trace id: an upload of a good image and of
a broken file (3 attempts, DLQ, compensation). For each: trace_id from the X-Trace-Id
response header, every log line with that id from Loki (all services, oldest first) and
the span tree from Tempo.

    python scripts/trace_demo.py [good|broken] ...      default: both
"""

import json
import sys
import time
import urllib.error

from common import BROKEN, call, make_png, upload_request, wait_saga
from obs import loki, now, tempo_trace

KINDS = {"SPAN_KIND_SERVER": "server", "SPAN_KIND_CLIENT": "client", "SPAN_KIND_PRODUCER": "producer",
         "SPAN_KIND_CONSUMER": "consumer", "SPAN_KIND_INTERNAL": "internal"}


def settle(fetch, minimum: int, timeout: float = 120, pause: float = 5):
    """Polls until the result has at least `minimum` entries and stops growing."""
    deadline = time.monotonic() + timeout
    previous = None
    while True:
        try:
            result = fetch()
        except urllib.error.HTTPError as e:  # Loki and Tempo answer 404 for a while after a start
            print(f"  ({e.code} from {e.url.split('?')[0]}, retrying)")
            result = []
        if len(result) >= minimum and previous is not None and len(result) == len(previous):
            return result
        if time.monotonic() > deadline:
            return result
        previous = result
        time.sleep(pause)


def log_line(ts: int, stream: dict, line: str) -> str:
    stamp = time.strftime("%H:%M:%S", time.gmtime(ts / 1e9)) + f".{ts // 10**6 % 1000:03d}"
    try:
        e = json.loads(line)
    except json.JSONDecodeError:
        return f"{stamp} {stream.get('service')}: {line[:150]}"
    if "RequestMethod" in e:  # Traefik access log
        return (f"{stamp} traefik/{stream.get('instance')} access {e['RequestMethod']} {e['RequestPath']} "
                f"-> {e['DownstreamStatus']} {e['Duration'] / 1e6:.1f} ms via {e.get('ServiceName')}")
    extra = f" (sub {e['sub']})" if "sub" in e else ""
    return f"{stamp} {e['service']}/{e['instance']} {e['level']:<7} {e['logger']}: {e['message']}{extra}"


def span_tree(spans: list[tuple[str, dict]]) -> None:
    ids = {s["spanId"] for _, s in spans}
    children: dict[str, list] = {}
    for service, s in spans:
        parent = s.get("parentSpanId", "")
        children.setdefault(parent if parent in ids else "", []).append((service, s))
    t0 = min(int(s["startTimeUnixNano"]) for _, s in spans)

    def walk(parent: str, depth: int) -> None:
        for service, s in sorted(children.get(parent, []), key=lambda x: int(x[1]["startTimeUnixNano"])):
            start = (int(s["startTimeUnixNano"]) - t0) / 1e6
            duration = (int(s["endTimeUnixNano"]) - int(s["startTimeUnixNano"])) / 1e6
            attrs = {a["key"]: next(iter(a["value"].values())) for a in s.get("attributes", [])}
            note = ""
            if "svitlyna.delivery_attempt" in attrs:
                note = f" attempt {attrs['svitlyna.delivery_attempt']}"
            if s.get("status", {}).get("code") == "STATUS_CODE_ERROR":
                note += f" ERROR {s['status'].get('message', '')}"
            target = attrs.get("url.full") or attrs.get("http.url") or attrs.get("db.statement") or attrs.get("db.query.text") or ""
            if target:
                note += f" {target[:60]}"
            print(f"  {start:8.1f} ms {duration:7.1f} ms {'  ' * depth}{service}: {s['name']} "
                  f"({KINDS.get(s.get('kind'), s.get('kind'))}){note}")
            walk(s["spanId"], depth + 1)

    walk("", 0)


def run(kind: str) -> None:
    album = call("POST", "/api/gallery/albums", {"title": f"Trace {kind}"}, expect=201)
    if kind == "good":
        data, name, ctype = make_png(640, 480, seed=7), "trace-good.png", "image/png"
    else:
        data, name, ctype = BROKEN, "trace-broken.jpg", "image/jpeg"
    print(f"=== {kind}: upload {name} ({len(data)} B) at {now()}")
    status, headers, raw = upload_request(album["id"], name, data, ctype)
    image = json.loads(raw)
    trace_id = headers["x-trace-id"]
    print(f"POST /api/gallery/albums/<id>/images -> {status}, image {image['id']}")
    print(f"X-Trace-Id: {trace_id}   X-Instance: {headers.get('x-instance')}")
    saga = wait_saga(image["id"], timeout=30)
    print(f"saga {saga['state']}: " + " -> ".join(step["state"] for step in saga["log"]))

    lines = settle(lambda: loki(f'{{service=~".+"}} | trace_id="{trace_id}"'), minimum=5)
    services = sorted({s.get("service") for _, s, _ in lines})
    print(f"\nLoki: {{service=~\".+\"}} | trace_id=\"{trace_id}\" -> {len(lines)} lines from "
          f"{len(services)} services ({', '.join(services)})")
    for ts, stream, line in lines:
        print("  " + log_line(ts, stream, line))

    spans = settle(lambda: tempo_trace(trace_id), minimum=10)
    by_service: dict[str, int] = {}
    for service, _ in spans:
        by_service[service] = by_service.get(service, 0) + 1
    print(f"\nTempo: trace {trace_id}: {len(spans)} spans, {len(by_service)} services "
          f"({', '.join(f'{k} {v}' for k, v in sorted(by_service.items()))})")
    span_tree(spans)
    print()


for k in sys.argv[1:] or ["good", "broken"]:
    run(k)
