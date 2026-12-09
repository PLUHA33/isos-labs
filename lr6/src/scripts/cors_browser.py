"""CORS in a real browser (Chromium through Playwright).

From a page whose origin is the department site (and from another origin for contrast)
fetch() calls the API at http://localhost:8080 with the token of the test user. The real
site is never contacted:

1. the pages are served by Playwright from memory (page.route). Chromium applies Local
   Network Access here: a public http page may not call a loopback address at all, so
   both origins fail before CORS matters. Note: while routing is on, Playwright answers
   CORS preflights itself, so this stage is not used to show CORS.
2. the pages are served by a small local HTTP server; Chromium resolves cad.kpi.ua and
   other.example to it (--host-resolver-rules, every other host is unresolvable). Page and
   API are then both on loopback, LNA does not apply, nothing is intercepted, and only the
   CORS answer of the service decides. The Traefik access log shows the preflights.

    uv run --with playwright python scripts/cors_browser.py
"""

import http.server
import pathlib
import subprocess
import sys
import threading
import time

sys.path.insert(0, str(pathlib.Path(__file__).parent))
from oidc import user_token  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

SRC = pathlib.Path(__file__).resolve().parent.parent
API = "http://localhost:8080/api/gallery/albums"
ORIGINS = ["http://cad.kpi.ua", "http://other.example"]
PAGE_PORT = 8099
RESOLVER = (f"MAP cad.kpi.ua 127.0.0.1:{PAGE_PORT}, MAP other.example 127.0.0.1:{PAGE_PORT}, "
            "MAP * ~NOTFOUND, EXCLUDE localhost")
PAGE = "<!doctype html><title>test page</title><p>test page served on 127.0.0.1, not the real site</p>"

FETCHES = """async ({api, token}) => {
  const out = {};
  for (const [name, init] of [
    ["GET with Authorization (preflighted)", {headers: {Authorization: `Bearer ${token}`}}],
    ["GET without a token (simple request)", {}],
  ]) {
    try {
      const r = await fetch(api, init);
      const body = await r.text();
      out[name] = `${r.status}, readable body ${body.length} chars, X-Instance ${r.headers.get("x-instance")}`;
    } catch (e) {
      out[name] = `${e.name}: ${e.message}`;
    }
  }
  return out;
}"""


class PageHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = PAGE.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        print(f"  page server: {self.headers.get('Host')} {fmt % args}")


def visit(browser, origin: str, token: str, routed: bool) -> None:
    context = browser.new_context()
    page = context.new_page()
    seen, aborted = [], []
    if routed:
        def guard(route):
            if route.request.url.startswith(origin + "/"):
                route.fulfill(status=200, content_type="text/html", body=PAGE)
            else:
                aborted.append(route.request.url)
                route.abort()
        context.route(lambda url: not url.startswith("http://localhost:8080/"), guard)
    page.on("console", lambda m: seen.append(f"console.{m.type}: {m.text}"))
    page.on("response", lambda r: seen.append(
        f"response {r.status} {r.request.method} {r.url} ACAO={r.headers.get('access-control-allow-origin')}")
        if r.url.startswith("http://localhost") else None)
    page.goto(origin + "/")
    print(f"=== page {page.evaluate('location.origin')}")
    for name, value in page.evaluate(FETCHES, {"api": API, "token": token}).items():
        print(f"  fetch {name}: {value}")
    page.wait_for_timeout(300)
    for line in seen:
        print(f"  {line}")
    if routed:
        print(f"  other requests aborted by the route: {aborted or 'none'}")
    context.close()


def traefik_log(since: str) -> None:
    log = subprocess.run(["docker", "compose", "logs", "--no-log-prefix", "--since", since, "traefik"],
                         cwd=SRC, capture_output=True, text=True).stdout
    for line in log.splitlines():
        if "/api/gallery/albums" in line:
            print("  " + line)


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    token = user_token()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", PAGE_PORT), PageHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    with sync_playwright() as p:
        print("##### 1. pages served by page.route (as if from the public site): Local Network Access")
        browser = p.chromium.launch()
        print(f"Chromium {browser.version}")
        for origin in ORIGINS:
            visit(browser, origin, token, routed=True)
        browser.close()

        print(f"\n##### 2. pages served on 127.0.0.1:{PAGE_PORT}, --host-resolver-rules=\"{RESOLVER}\"")
        since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        browser = p.chromium.launch(args=[f"--host-resolver-rules={RESOLVER}"])
        for origin in ORIGINS:
            visit(browser, origin, token, routed=False)
        browser.close()
        time.sleep(1)
        print("\n##### Traefik access log of stage 2: what reached the gateway")
        traefik_log(since)
    server.shutdown()


if __name__ == "__main__":
    main()
