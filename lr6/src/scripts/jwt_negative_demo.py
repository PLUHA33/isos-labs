"""Tokens that gallery-service must refuse, each sent for real to GET /api/gallery/albums.

    python scripts/jwt_negative_demo.py
No token, garbage, a payload changed after signing, alg "none", alg HS256, a token of
another realm, a token for another audience, and an expired token: the test client
test-short-lived gets access tokens that live 10 s, the script waits until it expires.
"""

import base64
import json
import time

from common import ENV, compose, request
from oidc import b64url, client_credentials, decode, service_token, user_token

PATH = "/api/gallery/albums"


def encode(part: dict) -> str:
    return b64url(json.dumps(part, separators=(",", ":")).encode())


def send(label: str, token: str | None, raw_header: str | None = None) -> int:
    headers = {"Authorization": raw_header} if raw_header else {}
    status, h, body = request("GET", PATH, headers=headers, token=token)
    print(f"{label}\n  -> {status}  WWW-Authenticate: {h.get('www-authenticate', '-')}")
    if status == 200:
        print(f"     body: {body.decode()[:120]}")
    return status


def main() -> None:
    since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    results = []
    token = user_token()
    header, payload = decode(token)
    head, body, signature = token.split(".")
    bob_sub = decode(user_token(ENV["TEST_USER2"]))[1]["sub"]

    results.append(send("0. valid token of alice (baseline)", token) == 200)
    results.append(send("1. no Authorization header", None) == 401)
    results.append(send("2. Authorization: Bearer not-a-jwt", None, "Bearer not-a-jwt") == 401)

    forged = {**payload, "sub": bob_sub, "preferred_username": ENV["TEST_USER2"]}
    print(f"\n   payload changed after signing: sub {payload['sub']} -> {bob_sub}, signature kept")
    results.append(send("3. payload changed, original signature", f"{head}.{encode(forged)}.{signature}") == 401)

    none_header = {**header, "alg": "none"}
    print(f"\n   header {json.dumps(none_header)}, empty signature")
    results.append(send("4. alg none", f"{encode(none_header)}.{body}.") == 401)

    hs_header = {**header, "alg": "HS256"}
    fake_sig = b64url(base64.b64encode(b"key confusion attempt")[:32])
    print(f"\n   header {json.dumps(hs_header)}")
    results.append(send("5. alg HS256 (symmetric, a key the attacker chose)", f"{encode(hs_header)}.{body}.{fake_sig}") == 401)

    other = client_credentials("svc-other", ENV["OTHER_REALM_SECRET"], realm="other")["access_token"]
    oh, op = decode(other)
    print(f"\n   token of realm 'other': kid {oh['kid']}, iss {op['iss']}, aud {op['aud']}")
    results.append(send("6. token of another realm (its own key, aud gallery-service)", other) == 401)

    foreign = service_token("svc-processing")
    print(f"\n   token of svc-processing: aud {decode(foreign)[1]['aud']}, scope {decode(foreign)[1]['scope']!r}")
    results.append(send("7. token of this realm for another audience", foreign) == 401)

    short = service_token("test-short-lived")
    sp = decode(short)[1]
    print(f"\n   token of test-short-lived: iat {sp['iat']}, exp {sp['exp']} (lives {sp['exp'] - sp['iat']} s), "
          f"aud {sp['aud']}, scope {sp['scope']!r}")
    results.append(send("8a. short-lived token right away", short) == 200)
    wait = sp["exp"] - time.time() + 2
    print(f"   waiting {wait:.0f} s until it expires...")
    time.sleep(max(wait, 0))
    print(f"   now {int(time.time())} > exp {sp['exp']}")
    results.append(send("8b. the same token after exp", short) == 401)

    print(f"\n{sum(results)}/{len(results)} answers as expected")
    print("\n--- gallery-service log (svitlyna.auth) during this run")
    for line in compose("logs", "--no-log-prefix", "--since", since, "gallery-service").splitlines():
        if "svitlyna.auth" in line:
            print(line)


main()
