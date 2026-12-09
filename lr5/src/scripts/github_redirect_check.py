"""The GitHub button of the Keycloak login page, checked without signing in to GitHub.

    python scripts/github_redirect_check.py
Starts the Authorization Code flow of the page, finds the GitHub link on the login form,
requests it and stops at the redirect to github.com (that redirect is not followed).
client_id is compared with GITHUB_CLIENT_ID from lr5/.env and never printed.
"""

import urllib.parse

from common import SRC
from oidc import _LoginForm, authorization_request, browser, fetch, realm_url

EXPECTED_REDIRECT = f"{realm_url()}/broker/github/endpoint"


def github_client_id() -> str:
    for line in (SRC.parent / ".env").read_text(encoding="utf-8").splitlines():
        if line.startswith("GITHUB_CLIENT_ID="):
            return line.split("=", 1)[1].strip()
    raise SystemExit("GITHUB_CLIENT_ID is not set in lr5/.env")


def main() -> None:
    opener = browser()
    url, _ = authorization_request()
    status, _, page = fetch(opener, url)
    form = _LoginForm()
    form.feed(page)
    print(f"login page: {status}, identity provider buttons: {sorted(form.links)}")
    link = urllib.parse.urljoin(url, form.links["github"])
    path = urllib.parse.urlparse(link)
    print(f"GitHub button -> {path.path}?{'&'.join(k + '=...' for k in urllib.parse.parse_qs(path.query))}")

    status, headers, _ = fetch(opener, link)
    location = headers["Location"]
    target = urllib.parse.urlparse(location)
    query = dict(urllib.parse.parse_qsl(target.query))
    print(f"\nGET <button link> -> {status}, Location: {target.scheme}://{target.netloc}{target.path}")
    for key, value in sorted(query.items()):
        if key == "client_id":
            value = "<not shown>"
        elif key == "state":
            value = value[:12] + "..."
        print(f"  {key} = {value}")

    checks = {
        "redirect goes to https://github.com/login/oauth/authorize":
            (target.scheme, target.netloc, target.path) == ("https", "github.com", "/login/oauth/authorize"),
        "client_id equals GITHUB_CLIENT_ID of lr5/.env": query.get("client_id") == github_client_id(),
        f"redirect_uri is {EXPECTED_REDIRECT}": query.get("redirect_uri") == EXPECTED_REDIRECT,
        "scope is user:email": query.get("scope") == "user:email",
        "state is present": bool(query.get("state")),
        "response_type is code": query.get("response_type") == "code",
    }
    print()
    for name, ok in checks.items():
        print(f"[{'OK' if ok else 'FAIL'}] {name}")
    print("\nThe redirect to github.com was not followed.")


main()
