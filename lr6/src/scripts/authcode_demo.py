"""Authorization Code flow with PKCE, step by step, as the page of the gallery does it.

    python scripts/authcode_demo.py
1) OIDC discovery seen from the host and from inside the compose network (issuer);
2) the flow with the test user through the Keycloak login form (no password grant);
3) decoded header and payload of the access token and the ID token (signature not checked);
4) the access token used against the API, refresh token grant, refusals of a reused code
   and of a wrong code_verifier.
"""

import json
import subprocess
import urllib.request

from common import SRC, request
from oidc import TOKEN_URL, WEB_CLIENT, authorize, decode, exchange, login, post_form, realm_url, short

DISCOVERY_KEYS = ("issuer", "authorization_endpoint", "token_endpoint", "jwks_uri", "end_session_endpoint",
                  "code_challenge_methods_supported", "grant_types_supported")


def discovery_inside() -> dict:
    code = ("import json, urllib.request; print(urllib.request.urlopen("
            "'http://keycloak:8080/realms/svitlyna/.well-known/openid-configuration').read().decode())")
    out = subprocess.run(["docker", "compose", "exec", "-T", "gallery-service", "python", "-c", code],
                         cwd=SRC, capture_output=True, text=True, check=True).stdout
    return json.loads(out)


def show_jwt(title: str, jwt: str) -> None:
    header, payload = decode(jwt)
    print(f"\n{title}: {short(jwt)}")
    print("  header  " + json.dumps(header))
    print("  payload " + json.dumps(payload, indent=2, ensure_ascii=False).replace("\n", "\n          "))


def main() -> None:
    print("=== OIDC discovery")
    with urllib.request.urlopen(f"{realm_url()}/.well-known/openid-configuration") as r:
        outside = json.loads(r.read())
    inside = discovery_inside()
    for key in DISCOVERY_KEYS:
        print(f"  {key}:")
        print(f"    host (localhost:8180):   {outside.get(key)}")
        print(f"    compose (keycloak:8080): {inside.get(key)}")

    print("\n=== Authorization Code flow with PKCE, client svitlyna-web (public, no secret)")
    tokens = login(log=lambda line: print("  " + line))
    show_jwt("access token", tokens["access_token"])
    show_jwt("ID token", tokens["id_token"])
    print(f"\nrefresh token: {short(tokens['refresh_token'])}, refresh_expires_in {tokens['refresh_expires_in']} s")

    print("\n=== the access token at the API")
    status, headers, body = request("GET", "/api/gallery/quota", token=tokens["access_token"])
    print(f"  GET /api/gallery/quota -> {status} {body.decode()}  ({headers.get('x-instance')})")

    print("\n=== refresh token grant (what the page does shortly before the access token expires)")
    status, body = post_form(TOKEN_URL, {"grant_type": "refresh_token", "client_id": WEB_CLIENT,
                                         "refresh_token": tokens["refresh_token"]})
    old, new = decode(tokens["access_token"])[1], decode(body["access_token"])[1]
    print(f"  -> {status}, new access token: jti {new['jti']} (was {old['jti']}), iat {new['iat']} "
          f"(was {old['iat']}), same sid {new['sid'] == old['sid']}, scope {body['scope']!r}")

    print("\n=== the same code a second time")
    print("  -> %s %s" % exchange(tokens["_code"], tokens["_verifier"]))

    print("\n=== a fresh code with a wrong code_verifier (an intercepted code is useless without it)")
    code, _ = authorize()
    print("  -> %s %s" % exchange(code, "x" * 64))


main()
