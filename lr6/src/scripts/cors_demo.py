"""CORS for http://cad.kpi.ua: the same requests straight to the service inside its
container and through the gateway (Traefik), headers printed as they are.

    python scripts/cors_demo.py
Preflight (OPTIONS) goes without a token, as a browser sends it. The real site of the
department is not contacted: the Origin header is just a value in the request.
"""

import json
import subprocess

from common import SRC, request
from oidc import user_token

ALLOWED = "http://cad.kpi.ua"
FOREIGN = "https://evil.example"
SHOWN = ("access-control-", "vary", "www-authenticate", "x-instance", "content-type")

# runs inside the service container: one request to 127.0.0.1:8000, the answer as JSON
IN_CONTAINER = """
import json, sys, urllib.request, urllib.error
spec = json.load(sys.stdin)
req = urllib.request.Request("http://127.0.0.1:8000" + spec["path"], method=spec["method"], headers=spec["headers"])
try:
    r = urllib.request.urlopen(req, timeout=10)
except urllib.error.HTTPError as e:
    r = e
print(json.dumps({"status": r.status, "headers": list(r.headers.items())}))
"""


def direct(service: str, method: str, path: str, headers: dict) -> tuple[int, list]:
    out = subprocess.run(
        ["docker", "compose", "exec", "-T", service, "python", "-c", IN_CONTAINER], cwd=SRC,
        input=json.dumps({"method": method, "path": path, "headers": headers}),
        capture_output=True, text=True, check=True,
    ).stdout
    answer = json.loads(out)
    return answer["status"], answer["headers"]


def via_gateway(method: str, path: str, headers: dict) -> tuple[int, list]:
    status, h, _ = request(method, path, headers=headers, token=None)
    return status, list(h.items())


def relevant(headers: list) -> list[tuple[str, str]]:
    return sorted((k.lower(), v) for k, v in headers if k.lower().startswith(SHOWN))


def compare(title: str, service: str, prefix: str, method: str, path: str, headers: dict) -> bool:
    shown = {k: (v[:12] + "...(token)" if k == "Authorization" else v) for k, v in headers.items()}
    print(f"\n--- {title}\n{method} {path}  {json.dumps(shown)}")
    s1, h1 = direct(service, method, path, headers)
    s2, h2 = via_gateway(method, prefix + path, headers)
    for label, status, h in ((f"direct {service}:8000", s1, h1), (f"gateway localhost:8080{prefix}", s2, h2)):
        print(f"  {label}: {status}")
        for k, v in relevant(h):
            print(f"    {k}: {v}")
    same = s1 == s2 and relevant(h1) == relevant(h2)
    print(f"  status and CORS headers identical: {same}")
    return same


def main() -> None:
    token = user_token()
    preflight = {"Access-Control-Request-Method": "GET", "Access-Control-Request-Headers": "authorization"}
    results = []
    for service, prefix in (("gallery-service", "/api/gallery"), ("sharing-service", "/api/sharing")):
        path = "/albums" if service == "gallery-service" else "/links?image_id=00000000-0000-0000-0000-000000000000"
        for origin in (ALLOWED, FOREIGN):
            results.append(compare(f"{service}: preflight from {origin}, no token", service, prefix,
                                   "OPTIONS", path, {"Origin": origin, **preflight}))
            results.append(compare(f"{service}: GET from {origin} with a token", service, prefix,
                                   "GET", path, {"Origin": origin, "Authorization": f"Bearer {token}"}))
    results.append(compare("gallery-service: GET from http://cad.kpi.ua without a token (401 keeps CORS)",
                           "gallery-service", "/api/gallery", "GET", "/albums", {"Origin": ALLOWED}))
    results.append(compare("gallery-service: preflight for PUT (method not allowed)", "gallery-service",
                           "/api/gallery", "OPTIONS", "/albums",
                           {"Origin": ALLOWED, "Access-Control-Request-Method": "PUT"}))
    print(f"\n{sum(results)}/{len(results)} cases: the gateway passed status and CORS headers unchanged")


main()
