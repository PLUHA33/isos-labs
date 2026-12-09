"""OAuth2/OIDC helpers for the scripts (stdlib only): Authorization Code flow with PKCE
as a browser would do it, client credentials, JWT decoding, Keycloak admin REST API.

The test users sign in through the login form of Keycloak; the password grant is not
enabled for any client of the realm.
"""

import base64
import hashlib
import html.parser
import http.cookiejar
import json
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable

from common import ENV

KEYCLOAK = "http://localhost:8180"
REALM = "svitlyna"
WEB_CLIENT = "svitlyna-web"
REDIRECT_URI = "http://localhost:8080/"
WEB_SCOPE = "openid gallery:read gallery:write gallery:delete share:manage"


class AuthError(Exception):
    pass


def realm_url(realm: str = REALM) -> str:
    return f"{KEYCLOAK}/realms/{realm}"


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def decode(jwt: str) -> tuple[dict, dict]:
    """Header and payload of a JWT, without checking the signature."""
    def part(s: str) -> dict:
        return json.loads(base64.urlsafe_b64decode(s + "=" * (-len(s) % 4)))
    header, payload, _ = jwt.split(".")
    return part(header), part(payload)


def short(jwt: str) -> str:
    """The token with the signature cut, for printing."""
    header, payload, signature = jwt.split(".")
    return f"{header[:24]}...{payload[-16:]}.{signature[:10]}...(signature cut)"


def post_form(url: str, fields: dict, opener=None) -> tuple[int, dict]:
    req = urllib.request.Request(url, data=urllib.parse.urlencode(fields).encode(), method="POST")
    try:
        with (opener or urllib.request.build_opener()).open(req, timeout=15) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def client_credentials(client_id: str, secret: str, realm: str = REALM) -> dict:
    status, body = post_form(f"{realm_url(realm)}/protocol/openid-connect/token", {
        "grant_type": "client_credentials", "client_id": client_id, "client_secret": secret,
    })
    if status != 200:
        raise SystemExit(f"client credentials of {client_id}: {status} {body}")
    return body


def service_token(client_id: str) -> str:
    """Access token of one of the confidential clients, the secret is taken from src/.env."""
    secret = ENV[client_id.upper().replace("-", "_") + "_SECRET"]  # svc-gallery -> SVC_GALLERY_SECRET
    return client_credentials(client_id, secret)["access_token"]


class _LoginForm(html.parser.HTMLParser):
    """Finds the action of the Keycloak login form and the GitHub button link."""

    def __init__(self):
        super().__init__()
        self.action = None
        self.links: dict[str, str] = {}

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "form" and a.get("id") == "kc-form-login":
            self.action = a.get("action")
        if tag == "a" and a.get("id", "").startswith("social-"):
            self.links[a["id"].removeprefix("social-")] = a.get("href")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class _LocalhostIsSecure(http.cookiejar.DefaultCookiePolicy):
    """Keycloak marks its cookies Secure; browsers treat http://localhost as a secure
    context and send them back, the stdlib jar does so only over https."""

    def return_ok_secure(self, cookie, request):
        return urllib.parse.urlparse(request.get_full_url()).hostname == "localhost" or \
            super().return_ok_secure(cookie, request)


def browser():
    """An opener with a cookie jar that does not follow redirects (we look at each one)."""
    jar = http.cookiejar.CookieJar(policy=_LocalhostIsSecure())
    return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar), _NoRedirect())


def fetch(opener, url: str, data: dict | None = None) -> tuple[int, dict, str]:
    req = urllib.request.Request(url, data=urllib.parse.urlencode(data).encode() if data else None)
    try:
        with opener.open(req, timeout=15) as r:
            return r.status, dict(r.headers), r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read().decode(errors="replace")


def authorization_request(scope: str = WEB_SCOPE) -> tuple[str, dict]:
    """URL of the authorization endpoint and the values the client keeps for the callback."""
    pending = {"verifier": b64url(secrets.token_bytes(48)), "state": b64url(secrets.token_bytes(16)),
               "nonce": b64url(secrets.token_bytes(16))}
    challenge = b64url(hashlib.sha256(pending["verifier"].encode()).digest())
    query = urllib.parse.urlencode({
        "response_type": "code", "client_id": WEB_CLIENT, "redirect_uri": REDIRECT_URI, "scope": scope,
        "state": pending["state"], "nonce": pending["nonce"],
        "code_challenge": challenge, "code_challenge_method": "S256",
    })
    pending["challenge"] = challenge
    return f"{realm_url()}/protocol/openid-connect/auth?{query}", pending


TOKEN_URL = f"{realm_url()}/protocol/openid-connect/token"


def authorize(username: str | None = None, scope: str = WEB_SCOPE,
              say: Callable[[str], None] = lambda _: None) -> tuple[str, dict]:
    """Front channel: authorization request, login form, redirect back with the code.
    Returns the code and what the client kept (verifier, state, nonce)."""
    username = username or ENV["TEST_USER"]
    password = {ENV["TEST_USER"]: ENV["TEST_USER_PASSWORD"], ENV["TEST_USER2"]: ENV["TEST_USER2_PASSWORD"]}[username]
    opener = browser()

    url, pending = authorization_request(scope)
    say(f"1. GET {url}")
    say(f"   code_verifier (kept by the client) = {pending['verifier']}")
    say(f"   code_challenge = BASE64URL(SHA256(verifier)) = {pending['challenge']}")
    status, headers, page = fetch(opener, url)
    if status == 302:  # Keycloak refused the request and sent the error to redirect_uri
        say(f"   <- 302 Location: {headers.get('Location')}")
        raise AuthError(dict(urllib.parse.parse_qsl(urllib.parse.urlparse(headers["Location"]).query)))
    form = _LoginForm()
    form.feed(page)
    say(f"   <- {status} {headers.get('Content-Type')}, login page of Keycloak, form action "
        f"{(form.action or '')[:90]}..., identity providers on the page: {sorted(form.links) or 'none'}")
    if not form.action:
        raise SystemExit(f"no login form: {status} {page[:300]}")

    say(f"2. POST <form action> username={username} password=*** (the browser submits the form)")
    status, headers, page = fetch(opener, form.action, {"username": username, "password": password,
                                                         "credentialId": ""})
    location = headers.get("Location", "")
    say(f"   <- {status} Location: {location[:60]}...")
    if status != 302 or not location.startswith(REDIRECT_URI):
        raise SystemExit(f"login failed: {status} {page[:300]}")
    params = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(location).query))
    say(f"3. redirect to {REDIRECT_URI} with code={params['code'][:18]}... state={params['state']}")
    if params["state"] != pending["state"]:
        raise SystemExit("state mismatch")
    say("   state equals the one sent in step 1")
    return params["code"], pending


def exchange(code: str, verifier: str) -> tuple[int, dict]:
    """Back channel: the code and the PKCE verifier for tokens (public client, no secret)."""
    return post_form(TOKEN_URL, {"grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT_URI,
                                 "client_id": WEB_CLIENT, "code_verifier": verifier})


def login(username: str | None = None, scope: str = WEB_SCOPE,
          log: Callable[[str], None] | None = None) -> dict:
    """Authorization Code flow with PKCE through the login form; returns the token response."""
    say = log or (lambda _: None)
    code, pending = authorize(username, scope, say)
    say(f"4. POST {TOKEN_URL} grant_type=authorization_code code=... redirect_uri={REDIRECT_URI} "
        f"client_id={WEB_CLIENT} code_verifier=... (public client, no secret)")
    status, body = exchange(code, pending["verifier"])
    say(f"   <- {status} keys {sorted(body)}, token_type {body.get('token_type')}, "
        f"expires_in {body.get('expires_in')}, scope {body.get('scope')!r}")
    if status != 200:
        raise SystemExit(f"token exchange failed: {status} {body}")
    if decode(body["id_token"])[1].get("nonce") != pending["nonce"]:
        raise SystemExit("nonce mismatch")
    say("   nonce in the ID token equals the one sent in step 1")
    return {**body, "_code": code, "_verifier": pending["verifier"]}


_cache: dict[tuple, tuple[float, str]] = {}


def user_token(username: str | None = None, scope: str = WEB_SCOPE) -> str:
    """Access token of a test user, reused until 30 s before it expires."""
    key = (username or ENV["TEST_USER"], scope)
    expires, token = _cache.get(key, (0, ""))
    if time.time() > expires - 30:
        body = login(username, scope=scope)
        token = body["access_token"]
        _cache[key] = (time.time() + body["expires_in"], token)
    return token


# --- admin REST API (master realm, built-in admin-cli client) ------------------------

def admin(path: str) -> dict | list:
    status, body = post_form(f"{KEYCLOAK}/realms/master/protocol/openid-connect/token", {
        "grant_type": "password", "client_id": "admin-cli",
        "username": ENV["KC_ADMIN_USER"], "password": ENV["KC_ADMIN_PASSWORD"],
    })
    if status != 200:
        raise SystemExit(f"admin token: {status} {body}")
    req = urllib.request.Request(f"{KEYCLOAK}/admin/realms/{REALM}{path}",
                                 headers={"Authorization": f"Bearer {body['access_token']}"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read())
