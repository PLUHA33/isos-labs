# Світлина, ЛР2

Чотири мікросервіси (FastAPI, Python 3.12, uv) за Traefik, з реєстрацією в Consul і подіями через RabbitMQ.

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
python scripts/smoke.py       # завантаження -> мініатюра -> публічне посилання
```

Скрипти в `scripts/` використовують лише стандартну бібліотеку Python 3.12.

## Маршрути gateway

| Префікс | Сервіс |
|---|---|
| `/api/gallery/...` | gallery-service (альбоми, зображення) |
| `/api/sharing/...`, `/s/<token>` | sharing-service (публічні посилання) |
| `GET /api/storage/objects/...` | storage-service (лише читання, для мініатюр) |
| `/` | web (статична сторінка) |

processing-service через gateway не доступний: він лише консьюмер черги.

Демонстраційний ланцюжок, де кожен сервіс дописує своє ім'я і hostname:

```bash
curl "localhost:8080/api/sharing/demo/chain?text=client"
```

## Масштабування

```bash
docker compose up -d --scale sharing-service=2 --scale gallery-service=3 \
  --scale storage-service=2 --scale processing-service=3
python scripts/scale_demo.py 30 30      # розподіл запитів і повідомлень між інстансами
bash scripts/failover_demo.sh           # вбити один storage-service і подивитися на Consul
```

## Зупинка

```bash
docker compose down -v   # -v видаляє також бази, черги і MinIO
```

## Структура

```
compose.yaml              усі контейнери
consul/web.json           статична реєстрація контейнера web у Consul
postgres/init-databases.sh  окремі БД і користувачі gallery та sharing
libs/svitlyna-common/     спільний код: реєстрація в Consul, ServiceClient, EventBus
gallery-service/          альбоми, метадані, статус PENDING/READY
storage-service/          об'єкти в MinIO (originals, thumbs)
processing-service/       консьюмер, мініатюри (Pillow)
sharing-service/          публічні посилання
web/                      index.html + app.js, nginx
scripts/                  smoke-тест і демонстрації
```
