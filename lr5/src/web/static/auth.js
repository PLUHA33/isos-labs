// OAuth 2.0 Authorization Code flow with PKCE (RFC 7636) against Keycloak, without libraries.
// Tokens live in sessionStorage: they survive a reload of this tab, are not shared with
// other tabs and disappear when the tab is closed.
const OIDC = {
  issuer: "http://localhost:8180/realms/svitlyna",
  clientId: "svitlyna-web",
  redirectUri: `${location.origin}/`,
  // only what the page uses: no storage:* scopes, which the client is not allowed anyway
  scope: "openid gallery:read gallery:write gallery:delete share:manage",
};
const TOKENS_KEY = "svitlyna.tokens";
const PENDING_KEY = "svitlyna.pkce";
const RENEW_BEFORE_MS = 30_000;

let discovery = null;
let refreshing = null;

async function endpoints() {
  if (!discovery) {
    const r = await fetch(`${OIDC.issuer}/.well-known/openid-configuration`);
    if (!r.ok) throw new Error(`Keycloak недоступний (${r.status})`);
    discovery = await r.json();
  }
  return discovery;
}

function base64url(bytes) {
  return btoa(String.fromCharCode(...bytes)).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

function randomString(size = 32) {
  return base64url(crypto.getRandomValues(new Uint8Array(size)));
}

async function s256(text) {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
  return base64url(new Uint8Array(digest));
}

// payload of a JWT without signature check: the page only reads its own claims,
// the services verify the signature of every access token
function claimsOf(jwt) {
  const b64 = jwt.split(".")[1].replace(/-/g, "+").replace(/_/g, "/");
  const bytes = Uint8Array.from(atob(b64), (c) => c.charCodeAt(0));
  return JSON.parse(new TextDecoder().decode(bytes));
}

function saveTokens(body) {
  const tokens = {
    access: body.access_token,
    refresh: body.refresh_token,
    id: body.id_token ?? loadTokens()?.id,
    expiresAt: Date.now() + body.expires_in * 1000,
  };
  sessionStorage.setItem(TOKENS_KEY, JSON.stringify(tokens));
  return tokens;
}

function loadTokens() {
  return JSON.parse(sessionStorage.getItem(TOKENS_KEY) || "null");
}

async function tokenRequest(params) {
  const { token_endpoint } = await endpoints();
  const r = await fetch(token_endpoint, {
    method: "POST",
    headers: { "Content-Type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams({ client_id: OIDC.clientId, ...params }),
  });
  const body = await r.json();
  if (!r.ok) throw new Error(`${body.error}: ${body.error_description ?? ""}`);
  return body;
}

export async function login() {
  const { authorization_endpoint } = await endpoints();
  const pending = { verifier: randomString(48), state: randomString(), nonce: randomString() };
  sessionStorage.setItem(PENDING_KEY, JSON.stringify(pending));
  const url = new URL(authorization_endpoint);
  url.search = new URLSearchParams({
    response_type: "code",
    client_id: OIDC.clientId,
    redirect_uri: OIDC.redirectUri,
    scope: OIDC.scope,
    state: pending.state,
    nonce: pending.nonce,
    code_challenge: await s256(pending.verifier),
    code_challenge_method: "S256",
  });
  location.assign(url);
}

// Second half of the flow: Keycloak redirected back with ?code=...&state=...
export async function handleRedirect() {
  const params = new URLSearchParams(location.search);
  if (!params.has("code") && !params.has("error")) return;
  history.replaceState(null, "", OIDC.redirectUri); // the code is single-use, drop it from the URL
  const pending = JSON.parse(sessionStorage.getItem(PENDING_KEY) || "null");
  sessionStorage.removeItem(PENDING_KEY);
  if (params.has("error")) throw new Error(`${params.get("error")}: ${params.get("error_description") ?? ""}`);
  if (!pending || params.get("state") !== pending.state) throw new Error("state не збігається, вхід скасовано");
  const body = await tokenRequest({
    grant_type: "authorization_code",
    code: params.get("code"),
    redirect_uri: OIDC.redirectUri,
    code_verifier: pending.verifier,
  });
  if (claimsOf(body.id_token).nonce !== pending.nonce) throw new Error("nonce не збігається, вхід скасовано");
  saveTokens(body);
}

async function refresh() {
  const tokens = loadTokens();
  try {
    return saveTokens(await tokenRequest({ grant_type: "refresh_token", refresh_token: tokens.refresh }));
  } catch (err) {
    sessionStorage.removeItem(TOKENS_KEY); // refresh token expired or the session was ended
    throw err;
  }
}

// A valid access token, renewed with the refresh token shortly before it expires.
export async function accessToken(forceRefresh = false) {
  let tokens = loadTokens();
  if (!tokens) return null;
  if (forceRefresh || tokens.expiresAt - Date.now() < RENEW_BEFORE_MS) {
    refreshing ??= refresh().finally(() => { refreshing = null; });
    tokens = await refreshing;
  }
  return tokens.access;
}

export function currentUser() {
  const tokens = loadTokens();
  if (!tokens?.id) return null;
  const c = claimsOf(tokens.id);
  return { username: c.preferred_username, name: c.name, scopes: claimsOf(tokens.access).scope };
}

export async function logout() {
  const tokens = loadTokens();
  sessionStorage.removeItem(TOKENS_KEY);
  const { end_session_endpoint } = await endpoints();
  const url = new URL(end_session_endpoint);
  url.search = new URLSearchParams({
    client_id: OIDC.clientId,
    post_logout_redirect_uri: OIDC.redirectUri,
    ...(tokens?.id ? { id_token_hint: tokens.id } : {}),
  });
  location.assign(url);
}
