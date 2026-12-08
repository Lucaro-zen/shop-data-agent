# Docker Compose и доступ для менеджеров

## 1. Цель инфраструктуры

Основной сценарий воспроизведения:

```bash
git clone <repository>.git shop-data-agent
cd shop-data-agent
cp docker/.env.example docker/.env
# отредактировать docker/.env
cd docker
docker compose up -d
```

После этого менеджер работает в Gradio, а не в консоли. CLI остаётся нужен преподавателю и разработчику для evaluation и диагностики.

Как и в Dify, инфраструктура сосредоточена в `docker/`, зависимости разделены по сервисам, конфигурация приходит из env, состояние — из named volumes, порядок запуска определяется healthchecks. Состав намеренно минимален: Redis, vector DB, отдельный worker и reverse proxy для учебной задачи не нужны.

## 2. Сервисы и порядок запуска

```text
postgres (healthy)
   └─► db-init (completed_successfully)
           ├─► gradio (healthy) ◄── langfuse-lite (healthy)
           └─► cli (по требованию) ◄── langfuse-lite (healthy)
```

| Сервис | Образ | Пользователь БД | Назначение |
|---|---|---|---|
| `postgres` | `postgres:16-alpine` | `shop_admin` настроечно | Хранение данных |
| `db-init` | `Dockerfile.app` | admin | DDL, seed, reader role, завершение |
| `langfuse-lite` | `Dockerfile.langfuse` | Не использует PostgreSQL | Traces в `/data/lite.db` |
| `gradio` | `Dockerfile.app` | `shop_reader` | UI и AgentRunner |
| `cli` | `Dockerfile.app` | `shop_reader` | Evaluation и trace examples |

`db-init` не содержит `--force`. Если таблицы пусты, он вставляет seed=42; если уже заполнены — не дублирует данные. Частично заполненная БД считается ошибкой, а не поводом молча дописать часть строк.

## 3. Настройка `docker/.env`

| Группа | Переменные | Комментарий |
|---|---|---|
| PostgreSQL | `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD` | Admin только для init и ручного psql |
| Reader | `POSTGRES_READER_USER`, `POSTGRES_READER_PASSWORD` | Единственные DB credentials агента |
| LLM | `OPENAI_API_KEY`, `OPENAI_MODEL`, `OPENAI_BASE_URL` | OpenAI-compatible Chat Completions |
| Structured output | `OPENAI_RESPONSE_FORMAT` | `json_object`, `json_schema`, `none` |
| Сетевые retries | `OPENAI_MAX_RETRIES`, `OPENAI_REQUEST_TIMEOUT_S` | По умолчанию 0 и 30 секунд |
| Agent | `AGENT_MODE`, `AGENT_MAX_STEPS` | `openai` для работы, `offline` только smoke |
| Gradio | `GRADIO_USERNAME`, `GRADIO_PASSWORD` | Задаются вместе |
| Порты | `GRADIO_PORT`, `LANGFUSE_PORT`, `POSTGRES_EXTERNAL_PORT` | Меняются при конфликтах |

Пример файла содержит текущий учебный vLLM endpoint. Это не универсальный адрес: на другом сервере замените IP и точный model ID из `/v1/models`.

Пароли передаются отдельными переменными. Приложение собирает DSN с URL-encoding, поэтому специальные символы не нужно вручную подставлять в `DATABASE_URL`. Явно заданный `DATABASE_URL` также поддерживается и имеет приоритет для локальных запусков.

Не публикуйте `docker/.env`. Он исключён через `.gitignore` и `.dockerignore`.

## 4. Healthchecks и проверка старта

```bash
docker compose config --quiet
docker compose up -d
docker compose ps
docker compose logs db-init
docker compose exec -T gradio python -m shop_agent.cli check-db
```

Ожидаемые состояния:

- `postgres`, `langfuse-lite`, `gradio` — `healthy`;
- `db-init` — `Exited (0)`;
- `cli` отсутствует среди постоянных процессов, потому что имеет профиль `tools`.

Если `gradio` не стартует, смотрите логи в порядке зависимости:

```bash
docker compose logs --tail=100 postgres
docker compose logs --tail=100 db-init
docker compose logs --tail=100 langfuse-lite
docker compose logs --tail=100 gradio
```

## 5. Доступ по локальной сети

На сервере:

```text
http://localhost:7860
```

На другом устройстве той же сети:

```text
http://SERVER_LAN_IP:7860
```

`GRADIO_BIND_ADDRESS=0.0.0.0` открывает порт на интерфейсах хоста. Используйте собственный пароль и firewall с доступом только из доверенной подсети. Для ограничения только localhost:

```dotenv
GRADIO_BIND_ADDRESS=127.0.0.1
```

После изменения env:

```bash
docker compose up -d
```

Gradio `share=False`: публичная временная ссылка не создаётся. Для доступа через интернет потребуется отдельный production-дизайн с HTTPS, reverse proxy, управлением пользователями и сетевыми лимитами; просто пробросить порт нельзя считать безопасным решением.

## 6. Network exposure

| Порт | Bind по умолчанию | Причина |
|---|---|---|
| `7860` | `0.0.0.0` | Manager UI по LAN с auth |
| `3000` | `127.0.0.1` | У Langfuse Lite нет auth |
| `5433 → 5432` | `127.0.0.1` | Локальный просмотр PostgreSQL |

Внутри `shop-net` приложение использует `postgres:5432` и `langfuse-lite:3000`, а не host ports. Удалённый vLLM не контейнеризируется без необходимости: `OPENAI_BASE_URL` может указывать на существующий сетевой сервер.

Для LLM на Docker-хосте задан `host.docker.internal:host-gateway`. На macOS/Windows также доступен стандартный `host.docker.internal`.

## 7. Read-only защита

Есть два независимых слоя:

1. `QueryDatabaseTool`: один SELECT/UNION, AST, allowlist шести таблиц, запрет вложенных DML и опасных функций, внешний LIMIT, timeout.
2. PostgreSQL: отдельная роль `shop_reader`, только `SELECT`, `default_transaction_read_only=on`, read-only transaction и `statement_timeout`.

Admin DSN отсутствует в env `gradio` и `cli`. UI не содержит произвольного SQL-поля. Добавление новых контейнеров не должно обходить `AgentRunner` или передавать admin credentials менеджеру.

## 8. Volumes и жизненный цикл

| Volume | Mount | Содержимое |
|---|---|---|
| `postgres_data` | `/var/lib/postgresql/data` | Таблицы магазина |
| `langfuse_data` | `/data` | Langfuse Lite SQLite и HTML export |
| `agent_artifacts` | `/app/artifacts` | UI/CLI reports и local traces |
| `evaluation_reports` | `/app/reports` | Evaluation CSV/JSON/Markdown |

Обычная остановка сохраняет данные:

```bash
docker compose down
docker compose up -d
```

Удаление volumes — деструктивная операция:

```bash
docker compose down -v
```

После неё `db-init` создаст синтетический датасет заново, но реальные traces и отчёты в удалённых volumes не восстановятся.

## 9. Evaluation и traces

```bash
# 32 offline-запуска
docker compose run --rm -e LANGFUSE_ENABLED=false cli evaluate \
  --mode offline --runs 1 --output reports/compose_smoke

# Отдельный полный LLM output, без перезаписи прежнего эксперимента
docker compose run --rm cli evaluate \
  --mode openai --runs 3 --output reports/openai_compose_v2

# Три примера traces
docker compose run --rm cli trace-examples --mode openai
```

Копирование evaluation на хост:

```bash
docker compose cp gradio:/app/reports/compose_smoke ../reports/compose_smoke
```

Просмотр Lite:

```bash
docker compose exec langfuse-lite python -m langfuse_lite observations --db /data/lite.db
docker compose exec langfuse-lite python -m langfuse_lite tree <TRACE_ID> --db /data/lite.db
```

## 10. Автоматический smoke

Из корня:

```bash
bash scripts/docker_smoke.sh
```

Скрипт:

1. вызывает `docker compose config --quiet`;
2. собирает и поднимает сервисы;
3. ждёт healthy Gradio;
4. выполняет `check-db` от reader;
5. запускает 32 offline evaluation-запуска;
6. вызывает Gradio view function через настоящий `AgentRunner`;
7. проверяет метрики, два evidence, report и trace.

Тот же процесс закреплён в `.github/workflows/ci.yml` как `compose-smoke`. Offline job не обращается к внешней LLM и не требует secrets.

## 11. Troubleshooting

### `db-init` завершился с ошибкой

Проверьте PostgreSQL health, credentials и логи. Не запускайте Gradio с admin DSN вместо исправления инициализации.

### `check-db`: `password authentication failed`

Сравните `POSTGRES_READER_*` в env и повторно выполните идемпотентный init:

```bash
docker compose up -d db-init
docker compose up -d gradio
```

### `relation ... does not exist`

Проверьте `docker compose logs db-init`. Gradio должен зависеть от `service_completed_successfully`, поэтому такая ошибка обычно означает ручной запуск вне Compose или повреждённый volume.

### UI открывается на сервере, но не по LAN

Проверьте bind, firewall, IP и то, что клиент находится в той же сети. Не меняйте Langfuse/PostgreSQL bind: для UI это не требуется.

### vLLM/LM Studio недоступен из контейнера

Проверьте endpoint из контейнера и точный model ID. Для сервера на хосте используйте `host.docker.internal`, а не `localhost` контейнера. Сервер LLM должен принимать соединения от Docker-сети.

### После смены Python-кода старое поведение осталось

```bash
docker compose up -d --build
```

Простой `restart` не пересобирает image.

## 12. Фиксированные версии и обновления

- App и Lite собираются из `python:3.12.12-slim-bookworm` с полным SHA-256 digest.
- PostgreSQL запускается из `postgres:16.11-alpine3.22` с полным SHA-256 digest.
- Dockerfile использует `requirements.lock`; Lite имеет отдельный минимальный lock.
- `latest`, плавающие major-теги образов и `setuptools>=...` в runtime-сборке не используются.

Поэтому `up -d` без `pull` запускает зафиксированную конфигурацию, а не произвольную старую или новую версию. `docker compose pull` при указанном digest тоже не означает обновление PostgreSQL до следующего patch-релиза.

После изменения кода или сознательного обновления зависимостей:

```bash
docker compose up -d --build
docker compose ps
docker compose exec -T gradio python -m shop_agent.cli check-db
```

Полный список версий, digest, CI SHA и процедура обновления lock-файлов: [REPRODUCIBILITY.md](REPRODUCIBILITY.md).
