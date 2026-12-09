// Gallery page: talks to the services only through the gateway (same origin),
// every API request carries the access token of the signed-in user.
import { accessToken, currentUser, handleRedirect, login, logout } from "./auth.js";

const API = {
  gallery: "/api/gallery",
  sharing: "/api/sharing",
};

const state = { albums: [], current: null, pollTimer: null };
const thumbs = new Map(); // "<image id>@<updated_at>" -> blob URL
const $ = (id) => document.getElementById(id);

async function authorized(url, opts = {}) {
  const send = async (force) => {
    const token = await accessToken(force);
    if (!token) throw new Error("потрібно увійти");
    return fetch(url, { ...opts, headers: { ...opts.headers, Authorization: `Bearer ${token}` } });
  };
  let r = await send(false);
  if (r.status === 401) r = await send(true); // the token was revoked or expired early
  if (r.status === 401) showSignedOut();
  return r;
}

async function api(method, url, body) {
  const opts = { method };
  if (body instanceof FormData) opts.body = body;
  else if (body !== undefined) {
    opts.headers = { "Content-Type": "application/json" };
    opts.body = JSON.stringify(body);
  }
  const r = await authorized(url, opts);
  if (!r.ok) throw new Error(`${r.status}: ${await r.text()}`);
  return r.status === 204 ? null : r.json();
}

// <img src> cannot send the Authorization header, so thumbnails are fetched with the
// token and shown through blob URLs, cached per image version
async function thumbnailUrl(img) {
  const key = `${img.id}@${img.updated_at}`;
  if (!thumbs.has(key)) {
    const r = await authorized(`${API.gallery}/images/${img.id}/content?variant=thumbnail`);
    if (!r.ok) throw new Error(`${r.status}`);
    thumbs.set(key, URL.createObjectURL(await r.blob()));
  }
  return thumbs.get(key);
}

// a rotated or reprocessed image gets a new updated_at: free the old blob
function dropStaleThumbs(images) {
  const latest = new Map(images.map((i) => [i.id, `${i.id}@${i.updated_at}`]));
  for (const [key, url] of thumbs) {
    const id = key.split("@")[0];
    if (latest.has(id) && latest.get(id) !== key) {
      URL.revokeObjectURL(url);
      thumbs.delete(key);
    }
  }
}

function say(text) {
  $("message").textContent = text;
}

async function loadAlbums() {
  state.albums = await api("GET", `${API.gallery}/albums`);
  const list = $("albums");
  list.replaceChildren();
  for (const album of state.albums) {
    const li = document.createElement("li");
    li.textContent = album.title;
    li.dataset.id = album.id;
    li.classList.toggle("active", album.id === state.current?.id);
    li.onclick = () => selectAlbum(album);
    list.append(li);
  }
  if (!state.current && state.albums.length) selectAlbum(state.albums[0]);
}

function selectAlbum(album) {
  state.current = album;
  $("album-name").textContent = album.title;
  $("upload-form").hidden = false;
  for (const li of $("albums").children) li.classList.toggle("active", li.dataset.id === album.id);
  say("");
  loadImages();
}

const STATUS = { PENDING: "обробляється…", READY: "готове", REJECTED: "відхилено" };

async function loadQuota() {
  const q = await api("GET", `${API.gallery}/quota`);
  const mb = (b) => (b / 1024 / 1024).toFixed(2);
  $("quota-text").textContent = `Квота: використано ${mb(q.used_bytes)} МБ з ${mb(q.limit_bytes)} МБ`;
  $("quota-bar").style.width = `${Math.min(100, (100 * q.used_bytes) / q.limit_bytes)}%`;
}

async function loadImages() {
  clearTimeout(state.pollTimer);
  loadQuota().catch(() => {});
  if (!state.current) return;
  const images = await api("GET", `${API.gallery}/albums/${state.current.id}/images`);
  const grid = $("grid");
  // keep already shown share links when re-rendering
  const links = Object.fromEntries([...grid.children].map((c) => [c.dataset.id, c.querySelector(".link").outerHTML]));
  dropStaleThumbs(images);
  grid.replaceChildren(...images.map((img) => renderCard(img, links[img.id])));
  // thumbnails are built asynchronously, so poll while something is pending
  if (images.some((i) => i.status === "PENDING")) state.pollTimer = setTimeout(loadImages, 1500);
}

function renderCard(img, linkHtml) {
  const card = $("card").content.firstElementChild.cloneNode(true);
  card.dataset.id = img.id;
  card.querySelector(".name").textContent = img.file_name;
  const thumb = card.querySelector(".thumb");
  if (img.status === "READY") {
    const el = document.createElement("img");
    el.alt = img.file_name;
    thumbnailUrl(img).then((url) => { el.src = url; thumb.append(el); })
      .catch((err) => { thumb.textContent = `мініатюра недоступна (${err.message})`; });
    card.querySelector(".meta").textContent = `${img.width}×${img.height}, ${Math.round(img.byte_size / 1024)} КБ, обробив ${img.processed_by}`;
  } else if (img.status === "REJECTED") {
    card.classList.add("rejected");
    thumb.textContent = STATUS.REJECTED;
    card.querySelector(".meta").textContent = `REJECTED: ${img.reject_reason}`;
    card.querySelector("[data-action=rotate]").hidden = true;
    card.querySelector("[data-action=share]").hidden = true;
  } else {
    thumb.textContent = STATUS.PENDING;
    card.querySelector(".meta").textContent = `${img.status}, ${Math.round(img.byte_size / 1024)} КБ`;
  }
  if (linkHtml) card.querySelector(".link").outerHTML = linkHtml;
  card.querySelector(".actions").onclick = (e) => onAction(e.target.dataset.action, img, card);
  return card;
}

async function onAction(action, img, card) {
  try {
    if (action === "rotate") {
      await api("PATCH", `${API.gallery}/images/${img.id}`, { rotation: (img.rotation + 90) % 360 });
    } else if (action === "delete") {
      await api("DELETE", `${API.gallery}/images/${img.id}`);
    } else if (action === "share") {
      const link = await api("POST", `${API.sharing}/links`, { image_id: img.id, ttl_hours: 24 });
      const a = card.querySelector(".link");
      a.href = link.url;
      a.textContent = location.origin + link.url;
      say(`Посилання діє до ${new Date(link.expires_at).toLocaleString("uk-UA")}`);
      return;
    } else return;
    await loadImages();
  } catch (err) {
    say(`Помилка ${err.message}`);
  }
}

$("album-form").onsubmit = async (e) => {
  e.preventDefault();
  const album = await api("POST", `${API.gallery}/albums`, { title: $("album-title").value });
  $("album-title").value = "";
  state.current = album;
  await loadAlbums();
  selectAlbum(album);
};

$("upload-form").onsubmit = async (e) => {
  e.preventDefault();
  const files = [...$("file").files];
  if (!files.length) {
    say("Спочатку оберіть файли");
    return;
  }
  for (const file of files) {
    const form = new FormData();
    form.append("file", file);
    try {
      await api("POST", `${API.gallery}/albums/${state.current.id}/images`, form);
    } catch (err) {
      say(`${file.name}: ${err.message}`);
    }
  }
  $("file").value = "";
  $("file-label").textContent = "Обрати файли";
  await loadImages();
};

// рідний напис поля вибору файлів залежить від мови браузера, тому показуємо власний
$("file").onchange = () => {
  const n = $("file").files.length;
  $("file-label").textContent = n ? `Обрано файлів: ${n}` : "Обрати файли";
};

function showSignedOut() {
  $("user-name").textContent = "";
  $("login").hidden = false;
  $("logout").hidden = true;
  $("app").hidden = true;
  $("signed-out").hidden = false;
  $("quota").hidden = true;
}

function showSignedIn(user) {
  $("user-name").textContent = user.name ? `${user.name} (${user.username})` : user.username;
  $("user-name").title = `scope: ${user.scopes}`;
  $("login").hidden = true;
  $("logout").hidden = false;
  $("app").hidden = false;
  $("signed-out").hidden = true;
  $("quota").hidden = false;
}

$("login").onclick = () => login().catch((err) => alert(err.message));
$("logout").onclick = () => logout();

async function start() {
  try {
    await handleRedirect();
  } catch (err) {
    $("signed-out-message").textContent = `Вхід не вдався: ${err.message}`;
  }
  const user = currentUser();
  if (!user) {
    showSignedOut();
    return;
  }
  showSignedIn(user);
  loadQuota().catch(() => {});
  await loadAlbums();
}

start().catch((err) => say(`Помилка ${err.message}`));
