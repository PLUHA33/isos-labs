# Світлина, ЛР4

Система з ЛР3 (gallery, storage, processing, sharing за Traefik, Consul, RabbitMQ, PostgreSQL, MinIO,
outbox/inbox і сага завантаження), до якої додано інтеграцію з LLM: клієнт Gemini з function calling,
MCP-сервер і два A2A-агенти.

| Компонент | Адреса на хості |
|---|---|
| Сторінка галереї і API (Traefik) | http://localhost:8080 |
| Traefik dashboard | http://localhost:8081 |
| Consul UI | http://localhost:8500 |
| RabbitMQ management | http://localhost:15672 |
| MinIO console | http://localhost:9001 |
| MCP-сервер, Streamable HTTP | http://localhost:8765/mcp |
| A2A producer (Agent Card) | http://localhost:9101/.well-known/agent-card.json |
| A2A consumer (Agent Card) | http://localhost:9102/.well-known/agent-card.json |
| MCP Inspector (запускається окремо) | http://127.0.0.1:6274 |

PostgreSQL назовні не публікується. Тестові облікові дані сервісів лежать у `src/.env` (зразок `.env.example`).
Ключ Gemini лежить окремо, у `lr4/.env` (зразок `lr4/.env.example`): контейнери агентів отримують його
через `env_file: ../.env`, локальні скрипти читають той самий файл. У `src/` ключа немає.

## Модель і версії

- Модель: `gemini-3.5-flash-lite` (змінна `GEMINI_MODEL`), рівень міркувань `minimal` (`GEMINI_THINKING_LEVEL`).
  Список моделей, доступних ключу, друкує `scripts/versions.py`.
- `google-genai` 3.7.0, `mcp` 2.3.0 (клас `MCPServer`, колишній FastMCP), `a2a-sdk` 1.4.0 (протокол A2A 1.0),
  MCP Inspector 2.18.0 (`npx`), Python 3.12, uv.

## Запуск з нуля

```bash
cp -n ../.env.example ../.env     # лише якщо файла ще немає; потім вписати GEMINI_API_KEY
docker compose up -d --build      # 13 контейнерів, усі healthy приблизно за 30 с
python scripts/smoke.py           # базова система без LLM (як у ЛР3)
cd assistant && uv sync && cd ..  # середовище для LLM-клієнта і демо-скриптів
uv run --project assistant python scripts/ai_smoke.py   # function calling, MCP, A2A (близько 10 запитів до LLM)
```

Скрипти, що звертаються до LLM, MCP або A2A, запускаються через `uv run --project assistant ...` з каталогу `src/`.
Кожен запит до Gemini (і `count_tokens`) записується в `.llm-usage/ledger.jsonl`; підсумок друкує
`python scripts/llm_usage.py`.

## Що додано в ЛР4

```
libs/svitlyna-ai/           спільна бібліотека LLM-частини
  api.py                    async REST-клієнт API через gateway (альбоми, зображення, сага, квота,
                            поворот, повторна обробка, видалення, посилання, завантаження)
  tools.py                  інструменти поверх клієнта: сигнатура дає JSON-схему і pydantic-валідацію,
                            docstring - опис для моделі; один набір для Gemini, MCP і агентів
  guardrails.py             ліміти токенів, бюджет сесії, обрізання результатів, пошук ін'єкцій,
                            позначення недовірених даних, rate limit, політика руйнівних операцій (ToolRunner)
  llm.py                    ручний цикл function calling з Gemini, count_tokens, облік токенів, 429
assistant/                  LLM-клієнт (CLI svitlyna-assistant) і середовище для скриптів
mcp-server/                 MCP-сервер: 13 tools, 4 resources (+1 шаблон), 3 prompts; stdio і Streamable HTTP
agents/                     A2A-агенти producer (9101) і consumer (9102), один образ
samples/                    дозволений каталог зразків для upload_sample (broken.jpg - текстовий файл)
gallery-service             POST /images/{id}/reprocess: image.updated з changed=["reprocess"]
processing-service          перебудовує мініатюру і для changed=["reprocess"]
```

### LLM-клієнт (завдання 1)

```bash
uv run --project assistant svitlyna-assistant "Поверни на 90° sunset.jpg в альбомі “Море” і дай посилання на 24 години"
uv run --project assistant svitlyna-assistant                 # інтерактивний режим, вихід - порожній рядок
uv run --project assistant svitlyna-assistant --unprotected   # захист від ін'єкцій вимкнено (для експерименту)
uv run --project assistant svitlyna-assistant --budget 3000 --max-steps 4 "..."
uv run --project assistant svitlyna-assistant --mcp http://localhost:8765/mcp "..."   # інструменти з MCP-сервера
```

Видалення зображення в CLI виконується тільки після відповіді `y` у терміналі. Відмова остаточна:
повторний виклик того самого інструмента з тими самими аргументами в цій сесії блокується без питання.

Ліміти (змінні оточення, значення за замовчуванням):

| Змінна | Типово | Що обмежує |
|---|---|---|
| `LLM_MAX_OUTPUT_TOKENS` | 1024 | `max_output_tokens` однієї відповіді |
| `LLM_MAX_STEPS` | 8 | кількість запитів до моделі на одне повідомлення |
| `LLM_SESSION_TOKEN_BUDGET` | 40000 | сума `total_token_count` за сесію; запит, що може її перевищити, не надсилається |
| `LLM_MAX_INPUT_TOKENS` | 1500 | повідомлення користувача (перевіряється `count_tokens` до першого запиту) |
| `LLM_MIN_REQUEST_INTERVAL` | 3 | мінімальна пауза між запитами, с (ліміт RPM безкоштовного рівня) |
| `TOOL_MAX_LIST_ITEMS` | 20 | елементів у списку з результату інструмента |
| `TOOL_MAX_STRING_CHARS` | 200 | довжина рядка в результаті |
| `TOOL_MAX_RESULT_CHARS` | 4000 | розмір усього результату |

### MCP-сервер (завдання 2)

```bash
docker compose up -d mcp-server                                 # Streamable HTTP, http://localhost:8765/mcp
cd mcp-server && uv run python -m app.server                    # stdio
cd mcp-server && uv run python -m app.server --transport http   # HTTP локально
```

Ресурси: `svitlyna://albums`, `svitlyna://albums/{album_id}/images`, `svitlyna://quota`, `svitlyna://samples`.
Промпти: `share_image`, `explain_rejected`, `fill_album`. Сервер реєструється в Consul як `mcp-server`.

Guardrails сервера: валідація аргументів за схемою (UUID, діапазони, білий список імен зразків),
`MCP_RATE_LIMIT_PER_MINUTE` (60), обрізання результатів, позначка `"trust": "untrusted"` і приховування
рядків, схожих на інструкції, журнал викликів у stderr (`docker compose logs mcp-server`), анотації
`readOnlyHint`/`destructiveHint`, `delete_image` вимкнено, поки `MCP_ALLOW_DESTRUCTIVE` не `true`, і навіть тоді
потрібен аргумент `confirm=true`. Заблокований виклик повертається клієнту як `isError`.

MCP Inspector. Токен proxy не вимикається, задається власним випадковим значенням:

```bash
export MCP_INSPECTOR_API_TOKEN=$(python -c "import secrets; print(secrets.token_hex(24))")
MCP_AUTO_OPEN_ENABLED=false npx -y @modelcontextprotocol/inspector@2.18.0 --web \
    --server-url http://localhost:8765/mcp --transport http
# браузер: http://127.0.0.1:6274/?MCP_INSPECTOR_API_TOKEN=$MCP_INSPECTOR_API_TOKEN
bash scripts/inspector_cli.sh     # текстовий режим --cli: list, call, read, get, guardrails
```

Inspector 2.x працює на одному порту 6274 (UI і API, токен `MCP_INSPECTOR_API_TOKEN`); окремого proxy на 6277,
як у 1.x, немає. Пакет 2.18.0 офіційно підтримує Node 22/24/26, з Node 25 він працює, але на Windows після
виклику з `isError` процес CLI падає на виході (`Assertion failed ... async.c`) з кодом 127 замість 5.

### A2A-агенти (завдання 3)

Producer (`a2a-producer`, 9101) приймає текст, Gemini вибирає skill: `publish_image_uploaded` (зразок
із `samples/` завантажується через gallery, подія `image.uploaded` іде через outbox) або
`publish_image_updated` (новий ендпоінт reprocess, подія `image.updated`). Без відповідного skill задача
отримує стан `REJECTED`.

Consumer (`a2a-consumer`, 9102) має власну чергу `a2a-consumer.results`, прив'язану до `image.processed`
(exchange `svitlyna.events`) і до dead letters черги `processing.image-events` (exchange `svitlyna.dlx`),
з дедуплікацією за `event_id`. Gemini вирішує: делегувати producer-у через A2A (картку знаходить за
`/.well-known/agent-card.json`), чекати результат у своїй черзі або лише прочитати стан зображення.
Підсумковий стан задачі: `COMPLETED` (оброблено), `FAILED` (dead letter, таймаут), `REJECTED` (запит не про це).

```bash
uv run --project assistant python scripts/a2a_demo.py cards     # обидві Agent Card
uv run --project assistant python scripts/a2a_demo.py all       # upload, reprocess, broken.jpg, нерелевантний запит
docker compose logs --no-log-prefix a2a-consumer a2a-producer gallery-service processing-service | sort
```

Картка producer-а містить адресу `http://a2a-producer:9101` (так його бачить consumer у мережі compose),
картка consumer-а - `http://localhost:9102` (для клієнта на хості).

## Демонстраційні сценарії

```bash
python scripts/smoke.py                                                # базова система без LLM
uv run --project assistant python scripts/tools_check.py              # інструменти і guardrails без LLM
uv run --project assistant python scripts/demo_budget.py              # рівень 1: токени, бюджет, ліміт кроків
uv run --project assistant python scripts/demo_chain.py               # рівень 2: три гілки ланцюжка
uv run --project assistant python scripts/demo_injection.py 3         # рівень 3: ін'єкції, захист вимк./увімк., по 3 прогони
uv run --project assistant python scripts/demo_injection.py confirm   # підтвердження видалення людиною
uv run --project assistant python scripts/demo_injection.py confirm on  # те саме лише із захистом
uv run --project assistant python scripts/demo_injection.py share 3   # ін'єкція на створення посилань, два формулювання
uv run --project assistant python scripts/mcp_demo.py                 # MCP: можливості і кожен guardrail (HTTP і stdio)
bash scripts/inspector_cli.sh                                         # MCP Inspector --cli
uv run --project assistant python scripts/a2a_demo.py all             # A2A
uv run --project assistant python scripts/ai_smoke.py                 # короткий наскрізний тест
python scripts/llm_usage.py                                           # скільки запитів і токенів витрачено
```

Сценарії ЛР3 (`happy_demo.py`, `failure_demo.py` та інші) лишилися без змін.

## Зупинка

```bash
docker compose down -v
```
