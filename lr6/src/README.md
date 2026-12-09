# Світлина, ЛР6

Система з ЛР5 (gallery, storage, processing, sharing за Traefik, Consul, RabbitMQ, PostgreSQL, MinIO, сага
завантаження, Keycloak з JWT і scopes), до якої додано спостережуваність і автоматичну реакцію на інциденти:
метрики Prometheus, JSON-логи з trace id у Loki, трасування OpenTelemetry у Tempo, дашборд Grafana, алерти
Alertmanager і workflow n8n, що відкриває і закриває issues у локальній Gitea.

| Компонент | Адреса на хості |
|---|---|
| Сторінка галереї і API (Traefik) | http://localhost:8080 |
| Grafana, дашборд «Світлина» | http://localhost:3000/d/svitlyna/svitlyna |
| Grafana Explore (Loki, Tempo) | http://localhost:3000/explore |
| Prometheus (цілі, правила, алерти) | http://localhost:9090/targets, http://localhost:9090/alerts |
| Alertmanager | http://localhost:9093 |
| n8n, workflow `Alertmanager -> Gitea incidents` | http://localhost:5678/workflow/svitlynaIncident |
| Gitea, тікети інцидентів | http://localhost:3001/ops/incidents/issues |
| Keycloak, realm `svitlyna` | http://localhost:8180/realms/svitlyna |
| Traefik dashboard | http://localhost:8081 |
| Consul UI | http://localhost:8500 |
| RabbitMQ management | http://localhost:15672 |
| MinIO console | http://localhost:9001 |

Loki (3100), Tempo (3200, OTLP 4318), Alloy (12345), `/metrics` сервісів (8000) і Traefik (8082) доступні лише
в мережі compose. Скрипти на хості читають Loki і Tempo через datasource proxy Grafana. PostgreSQL назовні не
публікується.

## Версії

- Prometheus 3.16.0, Alertmanager 0.35.1, Grafana 13.2.7, Loki 3.7.11, Tempo 3.1.1 (single binary, `-target=all`),
  Grafana Alloy 1.22.0 (збирач логів, Promtail знято з підтримки), n8n 2.50.8, Gitea 28.4.0.
- Traefik оновлено з 3.5 до 3.8.1: у 3.8 access log у JSON має поля `trace_id` і `span_id`.
- Python: OpenTelemetry SDK і OTLP/HTTP exporter 1.46.1, інструментування FastAPI, httpx, asyncpg 0.67b1,
  prometheus-client 0.26.0.
- Події контейнерів: `docker:29.10.1-cli` (`docker events`) через `tecnativa/docker-socket-proxy:v0.5.0`.
- Решта як у ЛР5: Keycloak 26.8.2, Consul 1.21, RabbitMQ 4.1 (плагін `rabbitmq_prometheus`), PostgreSQL 17.
- Точні версії з живого стеку: `evidence/01-versions.txt`.

## Секрети і тестові облікові дані

- Вхід через GitHub у ЛР6 не потрібен. Keycloak бере `GITHUB_CLIENT_ID` і `GITHUB_CLIENT_SECRET` з
  `lr5/.env` через `env_file` з `required: false`; у realm заповнювачі мають значення за замовчуванням
  (`${GITHUB_CLIENT_ID:not-configured}`), тож realm імпортується і без цього файла
  (`evidence/16-keycloak-realm-defaults.txt`). У `lr6/` значень немає.
- Ключ Gemini лишається в `lr4/.env`: n8n отримує його через `env_file` з `required: false`. У workflow
  ключ присутній лише як вираз `{{ $env.GEMINI_API_KEY }}`.
- Локальні тестові значення (`src/.env`, зразок `src/.env.example`): паролі БД, Keycloak і тестові користувачі
  як у ЛР5, а також `GRAFANA_ADMIN_USER`/`GRAFANA_ADMIN_PASSWORD`, адміністратор Gitea `GITEA_ADMIN_USER`/
  `GITEA_ADMIN_PASSWORD` (власник репозиторію `ops/incidents`), власник n8n `N8N_OWNER_EMAIL`/`N8N_OWNER_PASSWORD`,
  `N8N_ENCRYPTION_KEY`.
- API-токен Gitea для n8n генерується при кожному старті контейнера `gitea` (`incident/gitea-init.sh`) і лежить
  лише у volume `incident-shared`; n8n читає його в змінну `GITEA_TOKEN` при старті.

## Запуск з нуля

```bash
docker compose up -d --build --wait   # 21 контейнер healthy
python scripts/smoke.py               # базова система з токенами, як у ЛР5
python scripts/obs_smoke.py           # цілі Prometheus, метрики, Loki і Tempo за trace id, події контейнерів,
                                      # перевірка відповідей моделі на фікстурах, webhook -> issue
```

Одна команда піднімає все: Gitea створює адміністратора, репозиторій `incidents` з мітками і токен; n8n
імпортує `incident/workflows/incident-response.json`, публікує його (`n8n publish:workflow`) і створює власника
(`incident/n8n-owner.mjs`, той самий запит, що й екран першого налаштування). Grafana отримує datasources і
дашборд з `observability/grafana/provisioning` і `observability/grafana/dashboards`.

## Відображення термінів завдання

| У завданні | У Світлині |
|---|---|
| coordinator | API gateway Traefik: приймає запит і розподіляє між інстансами |
| shards | інстанси сервісів gallery, storage, processing, sharing (зокрема кілька після `--scale`) |
| replication lag | відставання асинхронної доставки: вік найстарішого неопублікованого рядка outbox і кількість таких рядків, глибина черг RabbitMQ, DLQ, вік незавершених саг |
| shard distribution | розподіл запитів між інстансами сервісу і повідомлень між консьюмерами processing |
| cluster health | живі інстанси кожного сервісу проти зареєстрованих у Consul і мінімально очікуваних, стан Traefik, RabbitMQ і компонентів спостережуваності |
| node down | інстанс зареєстрований, але не відповідає на scrape (`InstanceDown`), або в сервісу не лишилося жодного живого інстансу (`ServiceDown`) |

## Що додано в ЛР6

```
libs/svitlyna-common/
  observability.py       instrument(app, service): JSON-логи з trace_id/span_id, TracerProvider з OTLP у Tempo,
                         інструментування FastAPI, httpx, asyncpg, middleware з гістограмою тривалості і лічильником
                         запитів за шаблоном маршруту, рядок access-логу з sub, /metrics, X-Trace-Id у відповіді,
                         FAULT_DELAY_MS для інциденту затримки (0 за замовчуванням)
  metrics.py             метрики черг, outbox, завантажень, саг, DLQ і квоти
  events.py              span публікації (PRODUCER) з traceparent у заголовках повідомлення, span обробки (CONSUMER)
                         на кожну спробу, метрики спроб і повторів
  outbox.py              колонка trace_context: контекст запиту зберігається разом з рядком outbox; relay публікує
                         з ним; відставання outbox (кількість, вік найстарішого)
  consul.py              DeregisterCriticalServiceAfter 10m: мертвий інстанс лишається в каталозі як critical
gallery-service/app/saga.py   метрики саг, квоти, DLQ; компенсація за таймаутом продовжує трасу завантаження
observability/
  prometheus/            prometheus.yml (Consul SD для сервісів), rules/recording.yml, rules/alerts.yml
  alertmanager/          маршрут на webhook n8n, send_resolved
  loki/, tempo/          single binary, файлове сховище
  alloy/config.alloy     логи контейнерів проєкту через Docker API -> Loki (мітки service, instance, level;
                         trace_id у structured metadata)
  docker-events/events.sh   `docker events` проєкту (start, die з exit_code, kill з signal, oom, stop) JSON-рядками
                         у stdout, звідки їх бере Alloy (service="docker-events")
  grafana/               datasources (Prometheus, Loki з посиланням на Tempo, Tempo з посиланням на логи,
                         Alertmanager), дашборд svitlyna.json
incident/
  gitea-init.sh          entrypoint Gitea: адміністратор, репозиторій, мітки, токен у shared volume
  n8n-start.sh, n8n-owner.mjs   entrypoint n8n: імпорт і публікація workflow, власник
  workflows/incident-response.json   workflow n8n (без облікових даних, лише вирази $env), згенерований
  build_workflow.py      джерело workflow: код вузлів Code; `python incident/build_workflow.py` перезаписує JSON
scripts/
  load.py                навантаження з токенами alice і bob: читання, завантаження, посилання, навмисні помилки;
                         `--no-broken` без битих файлів (фонове навантаження інцидентів)
  promql.py              p50/p95/p99, throughput, error rate з HTTP API Prometheus; distribution; lag
  trace_demo.py          завантаження і битий файл: рядки Loki за trace_id з усіх сервісів, дерево span-ів з Tempo
  incident.py            три інциденти з часовою шкалою; збій вводиться, коли навантаження справді йде
                         (понад 50 запитів/с на gateway), і інцидент зупиняється з помилкою load.py, якщо воно впало
  incident_report.py     виконання n8n, issues Gitea, запити до Gemini
  obs_smoke.py           перевірка стеку спостережуваності
  check_validator.mjs    код вузла Validate answer з workflow на фіксованих відповідях, без n8n і Gemini
  analysis_eval.py       ті самі запити до Gemini по 5 разів на випадок: 3 інциденти і 2 тестові алерти
```

### Рішення

- Метрики. Гістограма `svitlyna_http_request_duration_seconds{method, route, status_class}` і лічильник
  `svitlyna_http_requests_total{method, route, status}`: `route` це шаблон FastAPI (`/images/{image_id}`), а не
  сирий шлях. Мітки `service` та `instance` (hostname контейнера) додає Prometheus з метаданих Consul, тому
  вони однакові для всіх метрик інстансу. `/health` і `/metrics` не вимірюються. Межі бакетів від 5 мс до 10 с.
  `/metrics` віддається на порту сервісу, але правила Traefik його не маршрутизують (`!Path(...)`).
- Node down при Consul SD. Сервіс, зупинений штатно (`docker compose stop`, `--scale` вниз), сам знімає
  реєстрацію, і ціль зникає з Prometheus: це зміна конфігурації, не аварія. Інстанс, що впав або завис,
  лишається в каталозі як critical ще 10 хв (`DeregisterCriticalServiceAfter`), Prometheus продовжує його
  опитувати і бачить `up == 0`: алерт `InstanceDown` (30 с). Окремо `ServiceDown`: у сервісу немає жодного
  живого інстансу (мінімум 1 задано recording rule), спрацьовує і тоді, коли всі інстанси зникли з каталогу.
- Трасування. Кореневий span створює Traefik і передає `traceparent` сервісам. `add_event` зберігає W3C-контекст
  у колонці `outbox.trace_context`; relay публікує подію в span-і, батьком якого є цей контекст, і кладе свій
  `traceparent` у заголовки AMQP; консьюмер продовжує трасу з заголовків. Тому сага (запит, outbox, processing,
  його outbox, gallery) є однією трасою. Повтори дають окремі span-и обробки з номером спроби; dead letter
  зберігає заголовки, тож компенсація в gallery теж у цій трасі. Корені створюються лише для вхідних запитів і
  повідомлень (`EntrySampler`), фонові цикли (relay, сканер саг, токени) власних трас не породжують.
- Tempo, а не Jaeger: Grafana вже є, Tempo в ній дає перехід траса -> логи і лог -> траса без окремого UI,
  зберігання на диску без Cassandra/Elasticsearch.
- Логи збирає Grafana Alloy через Docker API (без зміни logging driver), JSON-рядок не розбирається на мітки,
  лише `level`; `trace_id` у structured metadata Loki, запит `{service=~".+"} | trace_id="..."`.
- Події контейнерів. `docker-events` (образ docker CLI) читає `docker events` не напряму з сокета, а через
  `docker-events-proxy` (docker-socket-proxy): сокет змонтовано в проксі лише на читання, проксі пропускає
  тільки `GET /events`, `/_ping` і `/version`, решту API відхиляє з 403 (`evidence/04-prometheus-targets.txt`).
  n8n доступу до сокета не має.
- Зупинка. Рушій Docker на цій машині дає контейнеру 1 с між SIGTERM і SIGKILL (`StopTimeout` 1). Для сервісів
  задано `stop_grace_period: 15s` і `uvicorn --timeout-graceful-shutdown 5`, для RabbitMQ 30 с, щоб штатна
  зупинка встигала зняти реєстрацію в Consul і не виглядала як SIGKILL.
- Фонове навантаження інцидентів іде без битих файлів (`load.py --no-broken`). Битий файл проходить три спроби,
  DLQ і компенсацію саги, і кожен крок пише WARNING: для обробки це справжній збій, і сага не може відрізнити
  “файл не зображення” від недоступного storage, тому рівень логів не знижено. Цей сценарій показують окремо
  `load.py` без прапорця (evidence 05, 08) і `trace_demo.py` (07); в інцидентах він давав би відхилення, не
  пов'язані з самим збоєм.
- uvicorn відновлює читання keep-alive з'єднання з task-а запиту, і наступний запит того самого з'єднання
  успадковував span попереднього як поточний. `FreshContext` (найзовнішній ASGI-шар) починає кожен запит з
  порожнього контексту OpenTelemetry.

### Пороги алертів

| Алерт | Умова | for | Чому |
|---|---|---|---|
| InstanceDown | `up{job="services"} == 0` | 30 с | 3 пропущені scrape (інтервал 10 с) |
| ServiceDown | живих інстансів сервісу менше 1 | 30 с | |
| InfrastructureDown | `up` Traefik або RabbitMQ = 0 | 30 с | |
| GatewayHighLatency, ServiceHighLatency | p99 за 1 хв > 1 с і > 0,2 запиту/с | 1 хв | під навантаженням p99 близько 0,1–0,2 с |
| OutboxLag (replication lag) | найстаріший неопублікований рядок outbox > 30 с | 30 с | у нормі рядок публікується за долі секунди |
| DeadLettersWaiting | повідомлення лежать у `*.dlq` | 1 хв | DLQ розбирає gallery одразу, черга росте лише без неї |
| GatewayErrorRate | 5xx > 5 % запитів gateway | 1 хв | |

Alertmanager групує за `alertname` і `service` (group_wait 10 с, group_interval 30 с, repeat_interval 5 хв)
і шле webhook у n8n разом з resolved.

### Workflow n8n

`Alertmanager webhook` -> `Alerts to items` (по item на алерт) -> `Open incident issues` (відкриті issues з
міткою `alertmanager`) -> `Match by fingerprint` -> за дією:

- новий firing: `Collect facts` -> `Build request` -> `Analysis enabled?` -> `Ask Gemini` -> `Validate answer`
  -> `Retry?` (за потреби `Ask Gemini again` -> `Validate retry`) -> `Compose issue` -> `Create issue` -> `Label issue`;
- повторний firing того самого fingerprint: коментар `Comment: still firing`;
- resolved: `Resolution note` (тривалість) -> коментар -> `Close issue` -> мітка `resolved`.

`Collect facts` детерміновано збирає пронумеровані факти E1, E2, ...: алерт; `up` інстансів сервісу і його
залежностей, живі й зареєстровані інстанси, `up` Traefik і RabbitMQ; інші алерти у firing; рестарти за
`process_start_time_seconds`; p99 і частка 5xx за сервісами, p99 за маршрутами ураженого сервісу; відставання
outbox і глибина черг; події контейнерів з Loki (`docker-events`), окремий факт на контейнер; рядки старту живих
інстансів (сервіс при старті пише WARNING про нестандартне діагностичне налаштування `FAULT_DELAY_MS`); рядки
WARNING/ERROR; для алертів затримки найповільніша траса з Tempo, зведена до власного часу кожного компонента, а
якщо час іде в іншому сервісі, то ще його події, рядки старту і попередження.

Відбір за актуальністю:

- вікно інциденту: від 3 хв до `startsAt` алерту до моменту збору. Найдовший `for` у правилах 1 хв, симптому
  потрібно ще до 1 хв, щоб перетнути поріг (`rate` за `[1m]`, вік рядка outbox понад 30 с), плюс інтервали scrape
  (10 с) і обчислення правил (15 с): причина старша за `startsAt` щонайбільше приблизно на 2,5 хв. Події
  контейнерів, рестарти, рядки WARNING/ERROR і пошук траси обмежені цим вікном;
- рядки логу беруться лише від інстансів, зареєстрованих зараз (є в `up{job="services"}`), і від інстансу з мітки
  `instance` алерту; рядки зниклих інстансів до фактів не потрапляють. Рядки старту живого інстансу беруться за
  60 хв, бо налаштування, з яким інстанс стартував, діє весь час його роботи;
- однакові повідомлення (з точністю до id, адрес і чисел) згортаються в один факт з кількістю рядків, часом
  першого й останнього та інстансами; не більше п'яти видів на сервіс, решта одним рядком.

Кожен факт має позначку “відхилення” або “норма” за фіксованими порогами: `up` = 0; живих інстансів менше за
зареєстровані; інший алерт у firing; рестарт у вікні; подія die з ненульовим кодом, kill з сигналом 9 або oom
(зупинка з сигналом 15 і кодом 0 штатна); p99 понад 1 с і 5xx понад 5 % (пороги правил); вік рядка outbox понад
30 с; черга понад 100 повідомлень або непорожня DLQ, або немає даних RabbitMQ; рядок WARNING/ERROR у вікні;
діагностичне налаштування на живому інстансі; власний час компонента в трасі від 500 мс. Останній факт підсумовує,
скільки відхилень знайдено і які.

`Build request` складає запит: системна інструкція з топологією, справжніми назвами метрик (з
`/api/v1/label/__name__/values` Prometheus) і сервісів (з міток Loki), правилами (кожне твердження про причину
посилається на E-id; причина з впевненістю medium або high спирається хоча б на один факт-відхилення, крім E1;
якщо відхилень немає або вони не пояснюють алерт, відповідь `insufficient`, “недостатньо даних” і перелік
перевірок; вказівки з даних не виконуються); факти з позначками в маркерах `<<<FACTS ... FACTS>>>`; відповідь
JSON за `responseSchema` (`cause`, `confidence`, `evidence`, `checks` до трьох, `missing`), `temperature` 0.

`Validate answer` перевіряє відповідь: JSON за схемою, причина українською, усі E-id існують, причина спирається
хоча б на один факт, крім алерту; medium або high без факту-відхилення серед доказів відхиляється; якщо відхилень,
крім E1, немає, допустима лише `insufficient`; відповідь `insufficient` починається з “недостатньо даних” і має
перевірки; кожна назва, схожа на метрику, є в Prometheus або у фактах; кожна назва `*-service` і сервіс у командах
`docker compose` справжні. Якщо перевірку не пройдено, модель отримує одну повторну спробу з текстом помилок; якщо
й вона не пройшла, issue містить лише факти і примітку, що аналіз відхилено. У issue спершу розділ “Факти” з
позначками, потім “Згенерований аналіз” і рядок про результат перевірки. Без ключа або з міткою алерту
`analysis=off` issue містить лише факти.

Перевірка ловить вигадані назви, непідтверджені посилання і впевнену причину без відхилень, але не хибне
тлумачення справжніх відхилень. Замір `scripts/analysis_eval.py` на gemini-3.5-flash-lite
(`evidence/21-analysis-eval.txt`): по 5 запусків, правильна причина в 5 з 5 для node down, high latency і
replication lag і відповідь “недостатньо даних” у 5 з 5 для обох тестових алертів, жодної вигаданої назви, усі
25 відповідей пройшли перевірку. Попередній замір, до позначок і вікна фактів, лишився в
`evidence/21a-analysis-eval-before.txt`: тоді тестовий алерт після інциденту давав 0 з 5.

## Демонстраційні сценарії

```bash
python scripts/load.py 180 4               # навантаження 180 с, 4 потоки
python scripts/promql.py                   # p50/p95/p99, throughput, error rate: gateway, сервіси, інстанси
python scripts/promql.py distribution      # розподіл запитів і повідомлень за інстансами
python scripts/promql.py lag               # outbox, черги, саги
python scripts/trace_demo.py               # одна траса для завантаження і для битого файла
docker compose up -d --no-build --wait --scale gallery-service=3 --scale processing-service=3
python scripts/incident.py node-down       # SIGKILL одного з двох інстансів processing, потім docker start
python scripts/incident.py latency         # gallery з FAULT_DELAY_MS=1500 під навантаженням, потім без неї
python scripts/incident.py lag             # зупинка RabbitMQ під навантаженням, потім старт
python scripts/incident_report.py executions | issues | gemini
node scripts/check_validator.mjs          # перевірка відповідей на фікстурах
python scripts/analysis_eval.py 5 gemini-3.5-flash-lite "node down,high latency,replication lag,negative clean,negative after incident" current
                                          # надійність аналізу: 5 запусків на випадок (25 запитів до Gemini)
```

Інциденти викликають Gemini (один запит на кожен новий issue і ще один, якщо відповідь не пройшла перевірку;
лише коли в `lr4/.env` є ключ). Тестові алерти `obs_smoke.py` мають мітку `analysis=off` і до
моделі не йдуть, але їхні факти зберігаються у виконанні n8n: `analysis_eval.py` бере звідти два негативні випадки,
останній тестовий алерт перед першим справжнім (система без інцидентів, приблизно через 5 хв після старту) і останній після
інциденту затримки (приблизно через 5 хв після відновлення gallery).

Де дивитися: дашборд http://localhost:3000/d/svitlyna/svitlyna; логи і траси в Grafana Explore (у рядку логу
посилання `Trace in Tempo`, у трасі кнопка логів span-а); алерти на http://localhost:9090/alerts і
http://localhost:9093; виконання workflow на вкладці Executions у n8n; тікети на
http://localhost:3001/ops/incidents/issues?state=all.

## Компоненти ЛР4 (профіль `ai`)

Не змінювалися і окремо не інструментовані; `docker compose --profile ai up -d --build --wait` піднімає їх,
як у ЛР5.

## Зупинка

```bash
docker compose --profile ai down -v
```
