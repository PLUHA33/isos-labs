"""The gallery page in Chromium: sign-in, token refresh, reload, sign-out.

    uv run --with playwright python scripts/page_flow_check.py
The test user signs in through the Keycloak form; the access token is then made to look
almost expired, so the next API call of the page has to use the refresh token. After the
sign-out the Keycloak session is gone: "Увійти" shows the login form again.
"""

import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent))
from common import ENV  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

PAGE = "http://localhost:8080/"


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        grants = []
        page.on("request", lambda r: grants.append(
            next(x for x in r.post_data.split("&") if x.startswith("grant_type"))) if r.url.endswith("/token") else None)
        page.on("console", lambda m: print(f"  console.{m.type}: {m.text}"))

        page.goto(PAGE)
        print(f"opened {PAGE}: button 'Увійти' visible {page.is_visible('#login')}")
        page.get_by_role("button", name="Увійти").click()
        page.wait_for_selector("#kc-form-login")
        print(f"redirected to {page.url.split('?')[0]} (query: response_type, client_id, redirect_uri, scope, "
              f"state, nonce, code_challenge, code_challenge_method={'S256' if 'S256' in page.url else '?'})")
        page.fill("#username", ENV["TEST_USER"])
        page.fill("#password", ENV["TEST_USER_PASSWORD"])
        page.click("#kc-login")
        page.wait_for_selector("#user-name:not(:empty)")
        print(f"back on {page.url}, header {page.inner_text('#user-name')!r}, "
              f"albums {page.locator('#albums li').count()}")
        print(f"sessionStorage keys: {page.evaluate('Object.keys(sessionStorage)')}")
        print(f"scope of the access token: {page.get_attribute('#user-name', 'title')}")

        page.evaluate("""() => { const t = JSON.parse(sessionStorage.getItem('svitlyna.tokens'));
            t.expiresAt = Date.now() + 5000; sessionStorage.setItem('svitlyna.tokens', JSON.stringify(t)); }""")
        page.locator("#albums li").first.click()
        page.wait_for_timeout(1500)
        print(f"token endpoint calls of the page so far: {grants}")

        page.reload()
        page.wait_for_selector("#user-name:not(:empty)")
        print(f"after reload: still signed in as {page.inner_text('#user-name')!r}")

        page.get_by_role("button", name="Вийти").click()
        page.wait_for_url(PAGE, timeout=15000)
        page.wait_for_timeout(1000)
        print(f"after 'Вийти': url {page.url}, 'Увійти' visible {page.is_visible('#login')}, "
              f"sessionStorage {json.dumps(page.evaluate('Object.keys(sessionStorage)'))}")
        page.get_by_role("button", name="Увійти").click()
        page.wait_for_selector("#kc-form-login", timeout=10000)
        print("'Увійти' again shows the login form: the Keycloak session was ended")
        browser.close()


main()
