# Світлина, ЛР5

Система з ЛР4 (gallery, storage, processing, sharing за Traefik, Consul, RabbitMQ, PostgreSQL, MinIO,
сага завантаження, MCP-сервер і A2A-агенти), до якої додано безпеку API: CORS для сайту кафедри,
Keycloak з Authorization Code flow і PKCE, вхід через GitHub, перевірку JWT у кожному сервісі
та окремі OAuth scopes для ресурсів різних сервісів.

| Компонент | Адреса на хості |
|---|---|
| Сторінка галереї і API (Traefik) | http://localhost:8080 |
| Keycloak, realm `svitlyna` | http://localhost:8180/realms/svitlyna |
| Keycloak, консоль адміністратора | http://localhost:8180/admin |
| Traefik dashboard | http://localhost:8081 |
| Consul UI | http://localhost:8500 |
| RabbitMQ management | http://localhost:15672 |
| MinIO console | http://localhost:9001 |
| MCP-сервер (профіль `ai`) | http://localhost:8765/mcp |
| A2A producer / consumer (профіль `ai`) | http://localhost:9101, http://localhost:9102 |

PostgreSQL назовні не публікується. Keycloak зберігає дані в окремій базі `keycloak` того самого PostgreSQL.

## Версії

- Keycloak 26.8.2 (`quay.io/keycloak/keycloak:26.8.2`, Quarkus 3.40.1.1), режим `start-dev`.
- Перевірка JWT: PyJWT 2.15.1 з `cryptography` 51.0.1 (RS256), FastAPI 0.165.0 / Starlette 1.10.0
  (`CORSMiddleware`), httpx 0.29.0.
- Браузерні перевірки й скріншоти: Playwright 1.65.2, Chromium 159 (середовище `tools/`).
- Решта як у ЛР4: Traefik 3.5, Consul 1.21, RabbitMQ 4.1, PostgreSQL 17, Python 3.12, uv.

## Секрети і тестові облікові дані

- `lr5/.env` (зразок `lr5/.env.example`): `GITHUB_CLIENT_ID` і `GITHUB_CLIENT_SECRET` GitHub OAuth App.
  Контейнер Keycloak отримує їх через `env_file: ../.env`, а `keycloak/realm-svitlyna.json` містить лише
  заповнювачі `${GITHUB_CLIENT_ID}` і `${GITHUB_CLIENT_SECRET}`, які Keycloak підставляє з оточення під час
  імпорту realm. У `src/` значень немає.
- `src/.env` (зразок `src/.env.example`): локальні тестові значення: паролі БД, адміністратор Keycloak
  (`KC_ADMIN_USER`/`KC_ADMIN_PASSWORD`), тестові користувачі `alice` і `bob` (`TEST_USER*`), секрети
  службових клієнтів (`SVC_*_SECRET`). Вони теж потрапляють у realm через заповнювачі.
- Ключ Gemini лишається в `lr4/.env`: агенти отримують його через `env_file` з `required: false`,
  скрипти на хості читають той самий файл. У `lr5/` ключа немає.

## Запуск з нуля

```bash
cp -n ../.env.example ../.env      # якщо файла ще немає; вписати GITHUB_CLIENT_ID і GITHUB_CLIENT_SECRET
docker compose up -d --build --wait  # 11 контейнерів healthy; Keycloak імпортує realm-и приблизно за 25 с
python scripts/smoke.py            # базова система з токенами, без LLM
```

Realm імпортується лише при першому старті (база Keycloak порожня). Після змін у `keycloak/*.json`
потрібно `docker compose down -v` і запуск заново.

## Що додано в ЛР5

```
keycloak/realm-svitlyna.json     realm: client scopes, клієнти, тестові користувачі, GitHub IdP
keycloak/realm-other.json        інший realm, лише для негативної перевірки токена
libs/svitlyna-common/
  auth.py                        BearerAuth: RS256 за JWKS (кеш, оновлення при невідомому kid), iss, exp,
                                 aud, залежність require_scope(...) для FastAPI, 401/403 з WWW-Authenticate
  tokens.py                      ClientCredentials: токен службового клієнта, кеш до закінчення строку дії
  web.py                         add_cors(): CORSMiddleware зі списком origins з CORS_ALLOW_ORIGINS
  consul.py                      ServiceClient(auth=...) додає службовий токен до викликів сервісів
gallery-service                  власник з токена (sub), 404 на чужі ресурси, /internal/... для sharing
sharing-service                  власник посилань з токена, /s/<token> анонімний
storage-service                  storage:read / storage:write
processing-service               службовий токен svc-processing для storage
web/static/auth.js               Authorization Code flow з PKCE на чистому JS
web/static/app.js                API з токеном, мініатюри через fetch і blob URL, вхід і вихід
scripts/oidc.py                  помічник скриптів: authcode з PKCE через форму входу, client credentials,
                                 admin REST API
```

### Рішення

- Issuer. Браузер і скрипти на хості бачать Keycloak як `localhost:8180`, сервіси в Docker як `keycloak:8080`.
  `KC_HOSTNAME=http://localhost:8180` фіксує issuer `http://localhost:8180/realms/svitlyna` у всіх токенах,
  а `KC_HOSTNAME_BACKCHANNEL_DYNAMIC=true` дозволяє сервісам брати JWKS і токени за внутрішньою адресою
  (`OIDC_JWKS_URL`, `OIDC_TOKEN_URL`). Сервіси перевіряють саме цей issuer.
- Токен перевіряє кожен сервіс сам (`svitlyna_common.auth`), gateway лише маршрутизує: виклик в обхід
  Traefik, усередині мережі compose, теж вимагає токен.
- Ресурс іншого користувача повертає 404, як і відсутній: 403 підтвердив би, що такий id існує.
- Токени сторінки лежать у `sessionStorage`: переживають перезавантаження вкладки, не видні іншим вкладкам
  і зникають після її закриття (від XSS пам'ять JS захищала б не краще, бо скрипт на сторінці читає і її).
- `<img src>` не надсилає заголовок `Authorization`, тому мініатюри завантажуються `fetch` з токеном
  і показуються через blob URL (кеш за `id` і `updated_at`).
- Міжсервісні виклики йдуть з власним токеном сервісу (client credentials), токен користувача далі
  не передається. sharing-service перевіряє власника сам: отримує `owner_id` зображення від gallery через
  `/internal/images/{id}` (scope `gallery:read-any`) і порівнює з `sub` користувача.
- CORS дозволено для `http://cad.kpi.ua` і `https://cad.kpi.ua`: origin містить схему, а від неї
  залежить, чи збігся він зі списком. Без `*` і без credentials (токен у заголовку, не в cookie).

### Scopes

| Scope | Сервіс (aud) | Що дозволяє |
|---|---|---|
| `gallery:read` | gallery-service | читати свої альбоми, зображення, сагу, квоту, мініатюри |
| `gallery:write` | gallery-service | створювати альбоми, завантажувати, повертати, перейменовувати, перебудовувати |
| `gallery:delete` | gallery-service | видаляти свої зображення |
| `gallery:read-any` | gallery-service | читати будь-яке зображення за id (лише sharing-service) |
| `share:manage` | sharing-service | створювати, переглядати і відкликати свої посилання |
| `storage:read` | storage-service | читати об'єкти |
| `storage:write` | storage-service | записувати і видаляти об'єкти |

Клієнти: `svitlyna-web` (public, лише authorization code з PKCE S256, optional scopes `gallery:read`,
`gallery:write`, `gallery:delete`, `share:manage`), `svc-gallery` і `svc-processing` (`storage:read`,
`storage:write`), `svc-sharing` (`gallery:read-any`), `svc-mcp` (`gallery:read`, `gallery:write`,
`share:manage`, без видалення), `svc-agents` (`gallery:read`, `gallery:write`), `svc-assistant`
(усе для галереї й посилань), `svc-inspect` (`storage:read`, для перевірок у скриптах),
`test-short-lived` (`gallery:read`, токен живе 10 с). Повні матриці з живого realm і маршрутів друкує
`python scripts/scopes_demo.py`.

## Вхід

Локальний користувач: відкрити http://localhost:8080, натиснути «Увійти», на сторінці Keycloak ввести
`alice` або `bob` і пароль з `src/.env` (`TEST_USER_PASSWORD`, `TEST_USER2_PASSWORD`).

GitHub: на тій самій сторінці Keycloak натиснути «Sign in with GitHub», увійти в GitHub і дозволити
доступ застосунку. При першому вході Keycloak може попросити заповнити профіль (ім'я, email), після чого
створює користувача realm і повертає на галерею, де видно власну порожню галерею. Перевірити:
`python scripts/github_evidence.py` (користувачі з federated identity `github`, email замасковано).

Консоль адміністратора: http://localhost:8180/admin, `KC_ADMIN_USER` / `KC_ADMIN_PASSWORD` з `src/.env`.

## Демонстраційні сценарії

```bash
python scripts/smoke.py                   # щасливий шлях, битий файл, анонімне посилання, 401/403/404
python scripts/cors_demo.py               # CORS напряму в контейнері і через gateway, preflight без токена
uv run --with playwright python scripts/cors_browser.py   # CORS у Chromium
uv run --with playwright python scripts/page_flow_check.py  # сторінка: вхід, refresh, вихід
python scripts/authcode_demo.py           # Authorization Code + PKCE по кроках, розкодовані токени
python scripts/jwt_negative_demo.py       # без токена, підмінений payload, alg none/HS256, інший realm,
                                          # чужий aud, прострочений токен (чекає ~12 с)
python scripts/scopes_demo.py             # матриці scopes і відмови 401/403 на практиці
python scripts/isolation_demo.py          # alice і bob: чужі ресурси дають 404
python scripts/service_tokens_demo.py     # службові токени, кешування, ланцюжок /demo/chain
python scripts/github_redirect_check.py   # кнопка GitHub і редирект на github.com без входу
python scripts/github_evidence.py         # після входу через GitHub
```

Скрипти ЛР3 (`happy_demo.py`, `failure_demo.py` та інші) працюють від імені `alice`: `scripts/common.py`
додає її токен до кожного запиту.

Перевірка в браузері для CORS. Chromium застосовує Local Network Access: сторінка з публічного HTTP-origin
не може звертатися до `localhost`, тому `cors_browser.py` віддає тестові сторінки `cad.kpi.ua` і
`other.example` з локального сервера на 127.0.0.1:8099 (`--host-resolver-rules`, усі інші імена не
резолвляться) і запитів не перехоплює; справжній сайт кафедри не запитується.

## Компоненти ЛР4 (профіль `ai`)

```bash
docker compose --profile ai up -d --build --wait
cd assistant && uv sync && cd ..
uv run --project assistant python scripts/mcp_demo.py    # MCP без LLM, токен svc-mcp
uv run --project assistant python scripts/ai_smoke.py    # function calling, MCP, A2A (близько 10 запитів до Gemini)
```

## Зупинка

```bash
docker compose --profile ai down -v
```
