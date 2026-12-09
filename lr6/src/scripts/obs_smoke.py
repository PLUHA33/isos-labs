"""Smoke test of the observability stack (no LLM: the test alert carries analysis=off).

1. every Prometheus target is up; the key metrics and recording rules have data;
2. a request through the gateway: its X-Trace-Id is found in Loki (gateway and service logs)
   and in Tempo (spans of traefik and gallery-service); container events reach Loki; the
   validator of the model answers passes its fixed cases (no request to Gemini);
3. alert rules are loaded, Alertmanager routes to n8n;
4. a test alert posted to Alertmanager goes to n8n, which opens an issue in Gitea with the facts
   marked deviation or normal and their summary; a repeated notification of the same alert adds
   a comment (no second issue); the resolved alert closes it.

    python scripts/obs_smoke.py
"""

import json
import subprocess
import time
import urllib.error
import uuid
from datetime import UTC, datetime, timedelta

from common import SRC, request
from obs import ALERTMANAGER, N8N, PROMETHEUS, get_json, gitea, issue_for, loki, now, prom, tempo_trace

started = time.monotonic()


def step(text: str) -> None:
    print(f"{now()}  {text}", flush=True)


def poll(what: str, fetch, timeout: float = 120, pause: float = 2):
    deadline = time.monotonic() + timeout
    while True:
        try:
            result = fetch()
        except urllib.error.HTTPError:
            result = None
        if result:
            return result
        if time.monotonic() > deadline:
            raise SystemExit(f"FAILED: {what} within {timeout:.0f} s")
        time.sleep(pause)


# 1. targets and metrics
def targets_up():
    active = get_json(f"{PROMETHEUS}/api/v1/targets")["data"]["activeTargets"]
    return active if active and all(t["health"] == "up" for t in active) else None


targets = poll("all Prometheus targets up", targets_up)
jobs: dict[str, int] = {}
for t in targets:
    jobs[t["labels"]["job"]] = jobs.get(t["labels"]["job"], 0) + 1
step(f"Prometheus: {len(targets)} targets, all up: " + ", ".join(f"{k} {v}" for k, v in sorted(jobs.items())))

status, headers, _ = request("GET", "/api/gallery/albums")
assert status == 200, status
trace_id = headers["x-trace-id"]
step(f"GET /api/gallery/albums -> {status}, X-Trace-Id {trace_id}")

METRICS = [
    'traefik_entrypoint_requests_total{entrypoint="web"}',
    'svitlyna_http_request_duration_seconds_count{service="gallery-service"}',
    'process_resident_memory_bytes{job="services"}',
    'svitlyna_outbox_lag_seconds{service="gallery-service"}',
    'svitlyna_sagas_open{service="gallery-service"}',
    'rabbitmq_queue_messages_ready{queue="processing.image-events"}',
    "gateway:traefik_latency_seconds:p99",
    "service:svitlyna_http_requests:rate1m",
    "service:svitlyna_instances:up",
]
for expr in METRICS:
    rows = poll(f"data for {expr}", lambda e=expr: prom(e), timeout=60)
    step(f"metric {expr}: {len(rows)} series")

for path in ("/api/gallery/metrics", "/api/sharing/metrics"):
    code = request("GET", path, token=None)[0]
    assert code == 404, (path, code)
    step(f"GET {path} through the gateway -> {code} (metrics are not published)")

# 2. logs and trace of the request
lines = poll("log lines with the trace id in Loki",
             lambda: (r := loki(f'{{service=~".+"}} | trace_id="{trace_id}"', minutes=10))
             and {"traefik", "gallery-service"} <= {s["service"] for _, s, _ in r} and r)
step(f"Loki: {len(lines)} lines with trace_id {trace_id} from "
     f"{', '.join(sorted({s['service'] for _, s, _ in lines}))}")
spans = poll("trace in Tempo", lambda: (s := tempo_trace(trace_id))
             and {"traefik", "gallery-service"} <= {svc for svc, _ in s} and s)
step(f"Tempo: trace {trace_id}: {len(spans)} spans, services "
     f"{', '.join(sorted({svc for svc, _ in spans}))}")

events = poll("container start events in Loki",
              lambda: [json.loads(line) for _, _, line in loki('{service="docker-events"}', minutes=60)
                       if '"event": "start"' in line])
step(f"Loki: {len(events)} container start events from docker-events, e.g. "
     f"{events[-1]['event']} {events[-1]['container']}")
checked = subprocess.run(["node", "scripts/check_validator.mjs"], cwd=SRC, capture_output=True, text=True,
                         encoding="utf-8")
assert checked.returncode == 0, checked.stdout + checked.stderr
step("validator of the model answers (node scripts/check_validator.mjs, no request to Gemini): "
     + checked.stdout.strip().splitlines()[-1])

# 3. rules and routing
groups = get_json(f"{PROMETHEUS}/api/v1/rules")["data"]["groups"]
alerting = [r["name"] for g in groups for r in g["rules"] if r["type"] == "alerting"]
recording = [r["name"] for g in groups for r in g["rules"] if r["type"] == "recording"]
step(f"rules: {len(recording)} recording, {len(alerting)} alerting ({', '.join(alerting)})")
am_status = get_json(f"{ALERTMANAGER}/api/v2/status")
receivers = [r["name"] for r in get_json(f"{ALERTMANAGER}/api/v2/receivers")]
assert "receiver: n8n" in am_status["config"]["original"] and receivers == ["n8n"], receivers
step(f"Alertmanager {am_status['versionInfo']['version']}: cluster {am_status['cluster']['status']}, "
     f"receivers {receivers} (webhook URL is masked by the API)")

# 4. test alert through Alertmanager -> n8n -> Gitea
name = f"ObsSmoke{uuid.uuid4().hex[:6]}"
labels = {"alertname": name, "service": "gallery-service", "severity": "warning", "analysis": "off"}
start = datetime.now(UTC)
alert = {"labels": labels,
         "annotations": {"summary": "test alert of obs_smoke.py", "description": "Posted to Alertmanager by "
                         "scripts/obs_smoke.py; checks the webhook, deduplication and closing.",
                         "value": "1"},
         "startsAt": start.isoformat(), "endsAt": (start + timedelta(minutes=10)).isoformat(),
         "generatorURL": f"{PROMETHEUS}/alerts"}
get_json(f"{ALERTMANAGER}/api/v2/alerts", {"Content-Type": "application/json"}, json.dumps([alert]).encode(), "POST")
step(f"POST {ALERTMANAGER}/api/v2/alerts: {name} firing")
am = poll("alert in Alertmanager", lambda: [a for a in get_json(f"{ALERTMANAGER}/api/v2/alerts")
                                            if a["labels"]["alertname"] == name])[0]
fingerprint = am["fingerprint"]
issue = poll("issue in Gitea", lambda: issue_for(fingerprint), timeout=90)
step(f"Gitea: issue #{issue['number']} '{issue['title']}' opened at {issue['created_at']}, "
     f"labels {[lbl['name'] for lbl in issue['labels']]}")
assert "Аналіз моделлю не додано" in issue["body"], "the test alert must not reach the model"
marks = {m: issue["body"].count(f"; {m}]") for m in ("відхилення", "норма", "підсумок")}
assert marks["підсумок"] == 1 and marks["норма"] > 0, marks
summary = next(line for line in issue["body"].splitlines() if "; підсумок]" in line)
step(f"facts of the issue: {marks['відхилення']} deviation, {marks['норма']} normal; {summary.split('] ', 1)[1]}")

payload = {"version": "4", "status": "firing", "receiver": "n8n", "groupLabels": {"alertname": name},
           "alerts": [{"status": "firing", "labels": labels, "annotations": alert["annotations"],
                       "startsAt": am["startsAt"], "endsAt": am["endsAt"], "generatorURL": alert["generatorURL"],
                       "fingerprint": fingerprint}]}
get_json(f"{N8N}/webhook/alertmanager", {"Content-Type": "application/json"}, json.dumps(payload).encode(), "POST")
step("repeated firing notification of the same alert sent to the n8n webhook")
poll("comment on the same issue", lambda: gitea(f"/repos/{issue['repository']['full_name']}/issues/"
                                                f"{issue['number']}")["comments"] >= 1, timeout=60)
same = [i for i in gitea(f"/repos/{issue['repository']['full_name']}/issues?state=all&type=issues&limit=50")
        if f"fingerprint: {fingerprint}" in (i["body"] or "")]
assert len(same) == 1, f"{len(same)} issues for one fingerprint"
step(f"deduplication: still 1 issue for fingerprint {fingerprint}, #{issue['number']} got a comment")

alert["endsAt"] = datetime.now(UTC).isoformat()
get_json(f"{ALERTMANAGER}/api/v2/alerts", {"Content-Type": "application/json"}, json.dumps([alert]).encode(), "POST")
step(f"POST {ALERTMANAGER}/api/v2/alerts: {name} with endsAt now (resolved)")
closed = poll("issue closed", lambda: (i := issue_for(fingerprint)) and i["state"] == "closed" and i, timeout=120)
step(f"Gitea: issue #{closed['number']} closed at {closed['closed_at']}, {closed['comments']} comments, "
     f"labels {[lbl['name'] for lbl in closed['labels']]}")

print(f"OBS SMOKE OK in {time.monotonic() - started:.1f}s")
