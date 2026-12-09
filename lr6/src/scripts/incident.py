"""Real incidents with a timeline: the fault is introduced, alerts go pending and firing in
Prometheus, Alertmanager calls the n8n webhook, n8n opens an issue in Gitea; the fault is
removed, the alert resolves, n8n comments and closes the issue.

    python scripts/incident.py node-down    one of two processing-service instances is killed (SIGKILL)
    python scripts/incident.py latency      gallery-service recreated with FAULT_DELAY_MS=1500, under load
    python scripts/incident.py lag          RabbitMQ stopped under load, the outbox grows

Every step polls (Prometheus, Alertmanager, Gitea, n8n) until its condition or a timeout. A fault
under load is introduced only after the load really runs (requests per second on the gateway),
and the incident stops with the error of load.py if the load exits before the end.
"""

import json
import os
import re
import subprocess
import sys
import tempfile
import time

from common import SRC, compose
from obs import N8n, am_alerts, issues, now, prom_alerts, prom_value

POLL = 2.0
# the load counts as running once the gateway sees this many requests per second (rate over 1 min);
# load.py with 4 workers gives 200-290 req/s, its preparation (albums, seed images) only a few
LOAD_READY_RPS = 50
LOAD_READY_TIMEOUT = 150


def log(text: str) -> None:
    print(f"{now()}  {text}", flush=True)


class Watch:
    """Prints every change of the alerts, issues and n8n executions it sees."""

    def __init__(self, alertnames: set[str]):
        self.names = alertnames
        self.prom: dict[str, str] = {}
        self.am: set[str] = set()
        self.issues: dict[int, tuple[str, int]] = {}
        self.baseline = max((i["number"] for i in issues()), default=0)
        self.n8n = N8n()
        self.executions = {e["id"] for e in self.n8n.executions()}
        self.load: subprocess.Popen | None = None  # a background load that must keep running

    @staticmethod
    def key(labels: dict) -> str:
        extra = " ".join(f"{k}={labels[k]}" for k in ("service", "instance", "queue") if k in labels)
        return f"{labels['alertname']} {extra}".strip()

    def poll(self) -> None:
        if self.load is not None and self.load.poll() is not None:
            raise SystemExit(f"{now()}  FAILED: the background load exited with code {self.load.returncode}: "
                             f"{load_errors(self.load)}")
        current = {}
        for a in prom_alerts():
            if a["labels"]["alertname"] in self.names:
                current[self.key(a["labels"])] = (a["state"], a.get("activeAt", ""), a.get("value", ""))
        for k, (state, active, value) in current.items():
            if self.prom.get(k) != state:
                log(f"Prometheus: {k} -> {state} (activeAt {active[:23]}, value {float(value):.3f})")
                self.prom[k] = state
        for k in set(self.prom) - set(current):
            log(f"Prometheus: {k} -> inactive (resolved)")
            del self.prom[k]

        am = {self.key(a["labels"]) for a in am_alerts() if a["labels"]["alertname"] in self.names}
        for k in am - self.am:
            log(f"Alertmanager: {k} active")
        for k in self.am - am:
            log(f"Alertmanager: {k} resolved")
        self.am = am

        for e in sorted(self.n8n.executions(), key=lambda e: int(e["id"])):
            if e["id"] not in self.executions and e.get("stoppedAt"):
                self.executions.add(e["id"])
                log(f"n8n: execution {e['id']} {e['status']} (webhook received {e['startedAt']}, "
                    f"finished {e['stoppedAt']})")

        for i in issues():
            if i["number"] <= self.baseline:
                continue
            state = (i["state"], i["comments"])
            if self.issues.get(i["number"]) != state:
                if i["number"] not in self.issues:
                    log(f"Gitea: issue #{i['number']} opened at {i['created_at']}: {i['title']} "
                        f"labels {[lbl['name'] for lbl in i['labels']]}")
                if i["comments"] != self.issues.get(i["number"], ("", 0))[1]:
                    log(f"Gitea: issue #{i['number']} has {i['comments']} comment(s)")
                if i["state"] == "closed":
                    log(f"Gitea: issue #{i['number']} closed at {i['closed_at']}")
                self.issues[i["number"]] = state

    def firing(self, name: str) -> bool:
        return any(k.startswith(name + " ") or k == name for k, s in self.prom.items() if s == "firing")

    def active(self, name: str) -> bool:
        return any(k.split()[0] == name for k in self.prom)

    def opened(self, name: str) -> bool:
        return any(i["title"].startswith(name + ":") for i in issues() if i["number"] > self.baseline)

    def closed(self, name: str) -> bool:
        ours = [i for i in issues() if i["number"] > self.baseline and i["title"].startswith(name + ":")]
        return bool(ours) and all(i["state"] == "closed" for i in ours)

    def until(self, what: str, condition, timeout: float) -> None:
        log(f"waiting: {what} (up to {timeout:.0f} s)")
        deadline = time.monotonic() + timeout
        while True:
            self.poll()
            if condition():
                return
            if time.monotonic() > deadline:
                raise SystemExit(f"{now()}  TIMEOUT: {what}")
            time.sleep(POLL)


def snapshot(names: set[str]) -> None:
    """The alerts of this incident as the HTTP APIs of Prometheus and Alertmanager return them."""
    log("snapshot GET http://localhost:9090/api/v1/alerts")
    for a in prom_alerts():
        if a["labels"]["alertname"] in names:
            print(f"{'':26}{a['state']:<8} {json.dumps(a['labels'], ensure_ascii=False)} "
                  f"activeAt={a.get('activeAt')} value={a.get('value')}")
    log("snapshot GET http://localhost:9093/api/v2/alerts")
    for a in am_alerts():
        if a["labels"]["alertname"] in names:
            print(f"{'':26}{a['status']['state']:<8} {a['labels']['alertname']} fingerprint={a['fingerprint']} "
                  f"startsAt={a['startsAt']} receivers={[r['name'] for r in a['receivers']]} "
                  f"summary={a['annotations'].get('summary')!r}")


def run(*args: str, env: dict | None = None) -> None:
    log("$ " + " ".join(args))
    r = subprocess.run(args, cwd=SRC, capture_output=True, text=True, encoding="utf-8",
                       env={**os.environ, **(env or {})})
    for line in (r.stdout + r.stderr).strip().splitlines():
        if not re.search(r"Container \S+ (Running|Waiting|Healthy)\s*$", line):  # progress of --wait
            print(f"{'':26}{line.strip()}")


def background_load(seconds: int, watch: Watch) -> subprocess.Popen:
    """Starts load.py without broken files (ordinary traffic of a healthy system) and waits until
    it really runs: the gateway sees LOAD_READY_RPS requests per second. load.py first prepares
    albums and waits for its seed images to become READY, which takes longer while the outbox of
    an earlier incident is drained."""
    log(f"background load: python scripts/load.py {seconds} 4 --no-broken")
    errors = tempfile.TemporaryFile("w+", encoding="utf-8")
    load = subprocess.Popen([sys.executable, "scripts/load.py", str(seconds), "4", "--no-broken"], cwd=SRC,
                            stdout=subprocess.DEVNULL, stderr=errors)
    load.errors = errors
    watch.load = load
    watch.until(f"the load runs: gateway:traefik_requests:rate1m above {LOAD_READY_RPS} req/s",
                lambda: (prom_value("gateway:traefik_requests:rate1m") or 0) > LOAD_READY_RPS, LOAD_READY_TIMEOUT)
    log("load runs: %.0f req/s on the gateway" % prom_value("gateway:traefik_requests:rate1m"))
    return load


def load_errors(load: subprocess.Popen) -> str:
    load.errors.seek(0)
    lines = [line.strip() for line in load.errors.read().splitlines() if line.strip()]
    return " | ".join(lines[-3:]) or "no output on stderr"


def stop_load(load: subprocess.Popen | None, watch: Watch) -> None:
    watch.load = None
    if load is None:
        return
    load.terminate()
    load.wait()
    load.errors.close()
    log("background load stopped")


def node_down() -> None:
    watch = Watch({"InstanceDown", "ServiceDown"})
    run("docker", "compose", "up", "-d", "--no-build", "--wait", "--scale", "processing-service=2")
    watch.until("both processing instances are up in Prometheus",
                lambda: prom_value('sum(up{service="processing-service"})') == 2, 90)
    victim = compose("ps", "-q", "processing-service").split()[-1]
    hostname = victim[:12]
    log(f"FAULT: kill processing-service instance {hostname} (SIGKILL, no deregistration in Consul)")
    run("docker", "kill", victim)
    watch.until("InstanceDown firing", lambda: watch.firing("InstanceDown"), 180)
    watch.until("issue for InstanceDown in Gitea", lambda: watch.opened("InstanceDown"), 180)
    snapshot(watch.names)
    log("RECOVERY: start the killed container again")
    run("docker", "start", victim)
    watch.until("InstanceDown resolved and its issue closed",
                lambda: not watch.active("InstanceDown") and watch.closed("InstanceDown"), 300)
    run("docker", "compose", "up", "-d", "--no-build", "--wait", "--scale", "processing-service=1")
    watch.poll()


def latency() -> None:
    names = {"GatewayHighLatency", "ServiceHighLatency"}
    watch = Watch(names)
    load = None
    try:
        load = background_load(1800, watch)
        log("FAULT: recreate gallery-service with FAULT_DELAY_MS=1500 (every API request +1.5 s)")
        run("docker", "compose", "up", "-d", "--no-deps", "--no-build", "--wait", "gallery-service",
            env={"GALLERY_FAULT_DELAY_MS": "1500"})
        watch.until("GatewayHighLatency firing", lambda: watch.firing("GatewayHighLatency"), 300)
        watch.until("issue for GatewayHighLatency in Gitea", lambda: watch.opened("GatewayHighLatency"), 180)
        snapshot(names)
        log("p99 now: gateway %.3f s, gallery-service %.3f s" % (
            prom_value("gateway:traefik_latency_seconds:p99") or 0,
            prom_value('service:svitlyna_http_latency_seconds:p99{service="gallery-service"}') or 0))
        log("RECOVERY: recreate gallery-service without the delay")
        run("docker", "compose", "up", "-d", "--no-deps", "--no-build", "--wait", "gallery-service",
            env={"GALLERY_FAULT_DELAY_MS": "0"})
        watch.until("latency alerts resolved and their issues closed",
                    lambda: not any(watch.active(n) for n in names)
                    and all(watch.closed(n) for n in names if watch.opened(n)), 420)
    finally:
        stop_load(load, watch)
    watch.poll()


def lag() -> None:
    watch = Watch({"OutboxLag", "InfrastructureDown", "DeadLettersWaiting"})
    load = None
    try:
        load = background_load(1800, watch)
        log("FAULT: stop RabbitMQ while uploads go on")
        run("docker", "compose", "stop", "rabbitmq")
        watch.until("OutboxLag firing", lambda: watch.firing("OutboxLag"), 300)
        watch.until("issue for OutboxLag in Gitea", lambda: watch.opened("OutboxLag"), 180)
        snapshot(watch.names)
        log("outbox now: %d unpublished rows, oldest %.0f s" % (
            prom_value('service:svitlyna_outbox_pending_events:max{service="gallery-service"}') or 0,
            prom_value('service:svitlyna_outbox_lag_seconds:max{service="gallery-service"}') or 0))
        log("RECOVERY: start RabbitMQ")
        run("docker", "compose", "start", "rabbitmq")
        watch.until("OutboxLag resolved and its issue closed",
                    lambda: not watch.active("OutboxLag") and watch.closed("OutboxLag"), 420)
        log("outbox after recovery: %d unpublished rows, oldest %.1f s" % (
            prom_value('service:svitlyna_outbox_pending_events:max{service="gallery-service"}') or 0,
            prom_value('service:svitlyna_outbox_lag_seconds:max{service="gallery-service"}') or 0))
        watch.until("every alert of this incident resolved and its issue closed",
                    lambda: not any(watch.active(n) for n in watch.names)
                    and all(watch.closed(n) for n in watch.names if watch.opened(n)), 300)
    finally:
        stop_load(load, watch)
    watch.poll()


SCENARIOS = {"node-down": node_down, "latency": latency, "lag": lag}

if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in SCENARIOS:
        raise SystemExit(__doc__)
    log(f"incident {sys.argv[1]}: start")
    SCENARIOS[sys.argv[1]]()
    log(f"incident {sys.argv[1]}: done")
