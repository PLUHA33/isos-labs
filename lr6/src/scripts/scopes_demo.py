"""OAuth scopes per service: the two matrices from the running system and the difference in practice.

    python scripts/scopes_demo.py
1) endpoint -> service -> required scope, read from the FastAPI routes inside each container;
2) client -> scopes, read from the realm through the Keycloak admin REST API;
3) client scope -> audience (mapper of the scope);
4) requests that show the difference: a token with gallery:read only, a scope the web
   client may not ask for, service clients outside their scopes.
"""

import json
import subprocess

from common import SRC, call, request, upload, wait_status, make_png
from oidc import AuthError, admin, authorize, decode, service_token, user_token

SERVICES = {"gallery-service": "/api/gallery", "sharing-service": "/api/sharing", "storage-service": "/api/storage"}
CLIENTS = ["svitlyna-web", "svc-gallery", "svc-processing", "svc-sharing", "svc-mcp", "svc-agents",
           "svc-assistant", "svc-inspect", "test-short-lived"]

ROUTES = """
import json
from fastapi.routing import APIRoute
from app.main import app
rows = []
for r in app.routes:
    if not isinstance(r, APIRoute):
        continue
    scopes = [d.call.required_scope for d in r.dependant.dependencies if hasattr(d.call, "required_scope")]
    for m in sorted(r.methods):
        rows.append([m, r.path, scopes[0] if scopes else None])
print(json.dumps(rows))
"""


def endpoint_matrix() -> None:
    print("=== 1. endpoint, service, required scope (from the routes of the running containers)")
    print(f"{'method':<7}{'path through the gateway':<52}{'service':<17}scope")
    for service, prefix in SERVICES.items():
        out = subprocess.run(["docker", "compose", "exec", "-T", service, "python", "-c", ROUTES],
                             cwd=SRC, capture_output=True, text=True, check=True).stdout
        for method, path, scope in json.loads(out.strip().splitlines()[-1]):
            public = "/s/" in path
            shown = path if public else prefix + path
            print(f"{method:<7}{shown:<52}{service:<17}{scope or ('none, public link' if public else 'none, open')}")
    print("storage-service is routed by the gateway for GET only; PUT and DELETE are reachable "
          "only inside the compose network")


def client_matrix() -> None:
    print("\n=== 2. client, granted scopes (Keycloak admin REST API, realm svitlyna)")
    clients = {c["clientId"]: c for c in admin("/clients")}
    for cid in CLIENTS:
        c = clients[cid]
        default = sorted(s["name"] for s in admin(f"/clients/{c['id']}/default-client-scopes"))
        optional = sorted(s["name"] for s in admin(f"/clients/{c['id']}/optional-client-scopes"))
        flows = [name for name, on in (("authorization code", c["standardFlowEnabled"]),
                                        ("implicit", c["implicitFlowEnabled"]),
                                        ("password", c["directAccessGrantsEnabled"]),
                                        ("client credentials", c["serviceAccountsEnabled"])) if on]
        print(f"{cid}: {'public' if c['publicClient'] else 'confidential'}, flows: {', '.join(flows)}")
        print(f"    default scopes:  {', '.join(default)}")
        print(f"    optional scopes: {', '.join(optional) or '-'}")
        attrs = c.get("attributes", {})
        if c["publicClient"]:
            print(f"    redirectUris {c['redirectUris']}, webOrigins {c['webOrigins']}, "
                  f"pkce {attrs.get('pkce.code.challenge.method')}, "
                  f"post logout {attrs.get('post.logout.redirect.uris')}")
        if attrs.get("access.token.lifespan"):
            print(f"    access.token.lifespan {attrs['access.token.lifespan']} s")


def scope_audiences() -> None:
    print("\n=== 3. client scope, audience added by its mapper")
    for s in sorted(admin("/client-scopes"), key=lambda s: s["name"]):
        auds = [m["config"].get("included.custom.audience") for m in s.get("protocolMappers", [])
                if m["protocolMapper"] == "oidc-audience-mapper"]
        if auds:
            print(f"  {s['name']:<18} aud {', '.join(auds):<17} {s.get('description', '')}")


def show(label: str, method: str, path: str, token: str, body=None) -> int:
    status, h, raw = request(method, path, body, token=token)
    if h.get("content-type", "").startswith("image/"):
        extra = f"{h['content-type']}, {len(raw)} bytes"
    else:
        extra = h.get("www-authenticate") or raw.decode()[:90]
    print(f"  {label}\n    {method} {path} -> {status}  {extra}")
    return status


def practice() -> None:
    print("\n=== 4. in practice")
    full = user_token()
    read_only = user_token(scope="openid gallery:read")
    p = decode(read_only)[1]
    print(f"alice, token requested with scope 'openid gallery:read': scope {p['scope']!r}, aud {p['aud']!r}")
    show("read", "GET", "/api/gallery/albums", read_only)
    show("write", "POST", "/api/gallery/albums", read_only, {"title": "not allowed"})
    album = call("POST", "/api/gallery/albums", {"title": "Scopes demo"}, expect=201)
    image = wait_status([upload(album["id"], "scopes.png", make_png(200, 150, seed=3))["id"]])[0]
    show("share (token not addressed to sharing-service)", "POST", "/api/sharing/links", read_only,
         {"image_id": image["id"]})
    show("same with the full token of the page", "POST", "/api/sharing/links", full, {"image_id": image["id"]})

    print("\nweb client asks for a scope it does not have (storage:write):")
    try:
        authorize(scope="openid gallery:read storage:write", say=lambda line: print("  " + line))
    except AuthError as exc:
        print(f"  refused by Keycloak: {exc.args[0]['error']}: {exc.args[0]['error_description']}")

    print("\nservice clients outside their scopes:")
    for cid in ("svc-processing", "svc-sharing", "svc-mcp", "svc-inspect"):
        p = decode(service_token(cid))[1]
        print(f"  {cid}: scope {p['scope']!r}, aud {p['aud']!r}")
    show("svc-processing creates a public link", "POST", "/api/sharing/links",
         service_token("svc-processing"), {"image_id": image["id"]})
    show("svc-sharing lists albums (needs gallery:read, has gallery:read-any)", "GET", "/api/gallery/albums",
         service_token("svc-sharing"))
    show("svc-sharing reads any image by id (what /s/<token> needs)", "GET",
         f"/api/gallery/internal/images/{image['id']}", service_token("svc-sharing"))
    show("alice calls the same internal endpoint", "GET", f"/api/gallery/internal/images/{image['id']}", full)
    mcp = service_token("svc-mcp")
    mcp_album = call("POST", "/api/gallery/albums", {"title": "MCP scopes"}, expect=201, token=mcp)
    mcp_image = upload(mcp_album["id"], "mcp.png", make_png(120, 90, seed=5), token=mcp)
    show("svc-mcp deletes its own image (no gallery:delete)", "DELETE",
         f"/api/gallery/images/{mcp_image['id']}", mcp)
    show("svc-inspect reads a thumbnail from storage (storage:read)", "GET",
         f"/api/storage/objects/thumbs/{image['thumbnail_key']}", service_token("svc-inspect"))
    show("alice reads the same object from storage (her token has no storage scope)", "GET",
         f"/api/storage/objects/thumbs/{image['thumbnail_key']}", full)


def main() -> None:
    endpoint_matrix()
    client_matrix()
    scope_audiences()
    practice()


main()
