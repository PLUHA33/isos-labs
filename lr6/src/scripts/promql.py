"""Queries to the HTTP API of Prometheus (http://localhost:9090/api/v1/query).

    python scripts/promql.py                    latency p50/p95/p99, throughput and error ratio of
                                                the coordinator and the shards (recording rules)
    python scripts/promql.py distribution [2m]  requests and messages per instance (window, default 5m)
    python scripts/promql.py lag                outbox, queues, DLQ, open sagas
    python scripts/promql.py '<expr>' ...       any expressions
"""

import json
import math
import sys
import time
import urllib.parse
import urllib.request

PROMETHEUS = "http://localhost:9090"
sys.stdout.reconfigure(encoding="utf-8")


def query(expr: str) -> list[dict]:
    url = f"{PROMETHEUS}/api/v1/query?" + urllib.parse.urlencode({"query": expr})
    with urllib.request.urlopen(url, timeout=10) as r:
        body = json.load(r)
    if body["status"] != "success":
        raise SystemExit(f"{expr}: {body}")
    return body["data"]["result"]


def value(sample: dict) -> float:
    return float(sample["value"][1])


def fmt(v: float, unit: str) -> str:
    if math.isnan(v):
        return "NaN"
    if unit == "s":
        return f"{v * 1000:.1f} ms"
    if unit == "%":
        return f"{v * 100:.2f} %"
    return f"{v:.2f}"


def show(expr: str, labels: tuple[str, ...] = (), unit: str = "") -> None:
    rows = query(expr)
    print(f"  {expr}")
    if not rows:
        print("    (no data)")
    for s in sorted(rows, key=lambda s: tuple(s["metric"].get(lbl, "") for lbl in labels)):
        key = " ".join(f"{lbl}={s['metric'].get(lbl, '')}" for lbl in labels) or "value"
        print(f"    {key:<58} {fmt(value(s), unit)}")


def summary() -> None:
    print("coordinator (Traefik, entrypoint web), window 1m:")
    for q in ("p50", "p95", "p99"):
        show(f"gateway:traefik_latency_seconds:{q}", unit="s")
    show("gateway:traefik_requests:rate1m", unit="")
    show("gateway:traefik_errors:ratio_rate1m", unit="%")
    show("gateway:traefik_client_errors:ratio_rate1m", unit="%")
    print("\nshards by service, window 1m:")
    for q in ("p50", "p95", "p99"):
        show(f"service:svitlyna_http_latency_seconds:{q}", ("service",), "s")
    show("service:svitlyna_http_requests:rate1m", ("service",))
    show("service:svitlyna_http_errors:ratio_rate1m", ("service",), "%")
    show("service:svitlyna_http_client_errors:ratio_rate1m", ("service",), "%")
    print("\nshards by instance, window 1m:")
    show("service_instance:svitlyna_http_latency_seconds:p99", ("service", "instance"), "s")
    show("service_instance:svitlyna_http_requests:rate1m", ("service", "instance"))
    show("service_instance:svitlyna_http_errors:ratio_rate1m", ("service", "instance"), "%")


def distribution(window: str) -> None:
    print("live instances / registered in Consul:")
    show("service:svitlyna_instances:up", ("service",))
    show("service:svitlyna_instances:registered", ("service",))
    print(f"\nrequests per instance in the last {window}:")
    show(f"sum by (service, instance) (increase(svitlyna_http_request_duration_seconds_count[{window}]))",
         ("service", "instance"))
    print(f"\nmessages handled per consumer instance in the last {window}:")
    show(f'sum by (service, instance, queue) (increase(svitlyna_messages_total{{result="ok"}}[{window}]))',
         ("service", "instance", "queue"))
    print(f"\noutbox rows published per instance in the last {window}:")
    show(f"sum by (service, instance) (increase(svitlyna_outbox_published_total[{window}]))", ("service", "instance"))


def lag() -> None:
    show("service:svitlyna_outbox_lag_seconds:max", ("service",), "s")
    show("service:svitlyna_outbox_pending_events:max", ("service",))
    show("queue:rabbitmq_messages:sum", ("queue",))
    show("service:svitlyna_saga_oldest_open_seconds:max", ("service",), "s")
    show("max(svitlyna_sagas_open)")


def main() -> None:
    print(f"Prometheus {PROMETHEUS}, {time.strftime('%Y-%m-%dT%H:%M:%S%z')}")
    args = sys.argv[1:]
    if not args:
        summary()
    elif args[0] == "distribution":
        distribution(args[1] if len(args) > 1 else "5m")
    elif args == ["lag"]:
        lag()
    else:
        for expr in args:
            rows = query(expr)
            print(f"  {expr}")
            for s in rows:
                print(f"    {json.dumps(s['metric'], ensure_ascii=False)} {s['value'][1]}")


if __name__ == "__main__":
    main()
