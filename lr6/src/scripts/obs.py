"""Helpers of the observability scripts (stdlib only): Prometheus, Alertmanager, Loki and
Tempo (through the datasource proxy of Grafana, Loki and Tempo are not published), Gitea
and n8n. Local test credentials come from src/.env.
"""

import base64
import http.cookiejar
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime

from common import ENV

PROMETHEUS = "http://localhost:9090"
ALERTMANAGER = "http://localhost:9093"
GRAFANA = "http://localhost:3000"
GITEA = "http://localhost:3001"
N8N = "http://localhost:5678"
REPO = f"{ENV['GITEA_ADMIN_USER']}/incidents"


def now() -> str:
    """Wall-clock time for timelines (UTC, milliseconds)."""
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def get_json(url: str, headers: dict | None = None, data: bytes | None = None, method: str | None = None,
             opener=None):
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    with (opener or urllib.request.build_opener()).open(req, timeout=20) as r:
        raw = r.read()
    return json.loads(raw) if raw else None


def basic(user: str, password: str) -> dict:
    return {"Authorization": "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()}


# --- Prometheus and Alertmanager ------------------------------------------------------

def prom(expr: str) -> list[dict]:
    url = f"{PROMETHEUS}/api/v1/query?" + urllib.parse.urlencode({"query": expr})
    return get_json(url)["data"]["result"]


def prom_value(expr: str) -> float | None:
    rows = prom(expr)
    return float(rows[0]["value"][1]) if rows else None


def prom_alerts() -> list[dict]:
    """Alerts of the rules: state pending or firing, with activeAt."""
    return get_json(f"{PROMETHEUS}/api/v1/alerts")["data"]["alerts"]


def am_alerts() -> list[dict]:
    return get_json(f"{ALERTMANAGER}/api/v2/alerts")


# --- Loki and Tempo through Grafana ---------------------------------------------------

def grafana(path: str):
    return get_json(GRAFANA + path, basic(ENV["GRAFANA_ADMIN_USER"], ENV["GRAFANA_ADMIN_PASSWORD"]))


def loki(query: str, minutes: int = 30, limit: int = 1000) -> list[tuple[int, dict, str]]:
    """(timestamp ns, stream labels, line), oldest first."""
    end = time.time_ns()
    params = urllib.parse.urlencode({"query": query, "start": end - minutes * 60 * 10**9, "end": end,
                                     "limit": limit, "direction": "forward"})
    body = grafana(f"/api/datasources/proxy/uid/loki/loki/api/v1/query_range?{params}")
    rows = [(int(ts), s["stream"], line) for s in body["data"]["result"] for ts, line in s["values"]]
    return sorted(rows, key=lambda r: r[0])


def tempo_trace(trace_id: str) -> list[tuple[str, dict]]:
    """(service.name, span) of every span of the trace; empty if Tempo does not have it yet."""
    try:
        body = grafana(f"/api/datasources/proxy/uid/tempo/api/traces/{trace_id}")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return []
        raise
    spans = []
    for rs in body.get("batches", []):
        attrs = {a["key"]: a["value"].get("stringValue") for a in rs["resource"]["attributes"]}
        for ss in rs.get("scopeSpans", []):
            spans += [(attrs.get("service.name", "?"), s) for s in ss["spans"]]
    return spans


# --- Gitea ----------------------------------------------------------------------------

def gitea(path: str, method: str = "GET", body: dict | None = None):
    headers = basic(ENV["GITEA_ADMIN_USER"], ENV["GITEA_ADMIN_PASSWORD"])
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode()
    return get_json(f"{GITEA}/api/v1{path}", headers, data, method)


def issues(state: str = "all") -> list[dict]:
    return gitea(f"/repos/{REPO}/issues?state={state}&type=issues&limit=50")


def issue_for(fingerprint: str) -> dict | None:
    return next((i for i in issues() if f"fingerprint: {fingerprint}" in (i["body"] or "")), None)


# --- n8n (REST API of the editor, signed in as the owner) -----------------------------

class N8n:
    def __init__(self):
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        get_json(f"{N8N}/rest/login", {"Content-Type": "application/json"},
                 json.dumps({"emailOrLdapLoginId": ENV["N8N_OWNER_EMAIL"],
                             "password": ENV["N8N_OWNER_PASSWORD"]}).encode(), "POST", self.opener)

    def get(self, path: str):
        return get_json(f"{N8N}/rest{path}", opener=self.opener)["data"]

    def executions(self, limit: int = 100) -> list[dict]:
        params = urllib.parse.urlencode({"limit": limit, "filter": json.dumps({"workflowId": "svitlynaIncident"})})
        return self.get(f"/executions?{params}")["results"]

    def execution(self, execution_id: str) -> dict:
        return self.get(f"/executions/{execution_id}")
