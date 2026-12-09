# Світлина, ЛР3

Система з ЛР2 (чотири сервіси FastAPI за Traefik, Consul, RabbitMQ, PostgreSQL, MinIO),
доповнена transactional outbox / inbox і сагою завантаження зображення.

| Компонент | Адреса на хості |
|---|---|
| Сторінка галереї і API (Traefik) | http://localhost:8080 |
| Traefik dashboard | http://localhost:8081 |
| Consul UI | http://localhost:8500 |
| RabbitMQ management | http://localhost:15672 |
| MinIO console | http://localhost:9001 |

PostgreSQL назовні не публікується. Облікові дані тестові, лежать у `.env` (зразок у `.env.example`).

## Запуск

```bash
cp .env.example .env          # якщо .env ще немає
docker compose up -d --build
python scripts/smoke.py       # щасливий шлях саги і відхилення битого файлу
```

Скрипти в `scripts/` використовують лише стандартну бібліотеку Python 3.12 і `docker compose`.

## Що додано в ЛР3

- `libs/svitlyna-common/.../outbox.py` – таблиці `outbox` і `inbox`, `add_event()` (запис події в
  транзакції виклику), `claim()` (запис в inbox, `False` для повтору), `OutboxRelay` (фоновий цикл,
  `SELECT ... FOR UPDATE SKIP LOCKED`, публікація з publisher confirms і `mandatory`).
- `libs/svitlyna-common/.../events.py` – кожна черга консьюмера є quorum queue з
  `x-delivery-limit = MAX_ATTEMPTS - 1` і dead-letter exchange `svitlyna.dlx`, DLQ має ім'я `<черга>.dlq`.
- `gallery-service/app/saga.py` – сага завантаження: резерв квоти, журнал `saga_log`,
  обробка `image.processed`, компенсація з DLQ `processing.image-events.dlq` і за таймаутом.
- `processing-service` отримав власну БД `processing` (inbox + outbox).
- Сторінка показує статус REJECTED з причиною і використану квоту (`GET /api/gallery/quota`).

Стани саги: `STARTED -> COMPLETED` або `STARTED -> COMPENSATING -> COMPENSATED`
(`CANCELLED`, якщо користувач видалив зображення до завершення). Журнал: `GET /api/gallery/images/<id>/saga`.

Параметри (`compose.yaml`): `MAX_ATTEMPTS=3`, `RETRY_DELAY_SECONDS=1`, `SAGA_TIMEOUT_SECONDS=30`
(можна перевизначити з оточення), `SAGA_SCAN_INTERVAL_SECONDS=5`, `QUOTA_LIMIT_MB=50`, `OUTBOX_BATCH_SIZE=10`.

## Демонстраційні сценарії

```bash
python scripts/happy_demo.py        # журнал саги, outbox/inbox обох сервісів
python scripts/outbox_demo.py       # RabbitMQ зупинено: завантаження проходить, подія чекає в outbox
python scripts/failure_demo.py --hold   # битий файл: 3 спроби -> DLQ -> компенсація
python scripts/timeout_demo.py      # processing зупинено: відкат за таймаутом, пізня доставка ігнорується
python scripts/duplicate_demo.py    # дублі подій через management API
docker compose up -d --scale gallery-service=3 --scale processing-service=3
python scripts/relay_scale_demo.py 30   # три relay, кожен рядок outbox опубліковано один раз
python scripts/scale_demo.py 30 30      # розподіл запитів і повідомлень між інстансами (з ЛР2)
```

## Маршрути gateway

| Префікс | Сервіс |
|---|---|
| `/api/gallery/...` | gallery-service (альбоми, зображення, квота, журнал саги) |
| `/api/sharing/...`, `/s/<token>` | sharing-service (публічні посилання) |
| `GET /api/storage/objects/...` | storage-service (лише читання) |
| `/` | web (статична сторінка) |

## Зупинка

```bash
docker compose down -v   # -v видаляє також бази, черги і MinIO
```

## Структура

```
compose.yaml                усі контейнери
consul/web.json             статична реєстрація контейнера web у Consul
postgres/init-databases.sh  окремі БД і користувачі gallery, sharing, processing
libs/svitlyna-common/       Consul, ServiceClient, EventBus, outbox/inbox
gallery-service/            альбоми, зображення, квота, сага завантаження
storage-service/            об'єкти в MinIO (originals, thumbs)
processing-service/         консьюмер, мініатюри (Pillow), inbox/outbox
sharing-service/            публічні посилання
web/                        index.html + app.js, nginx
scripts/                    smoke-тест і демонстрації
```
