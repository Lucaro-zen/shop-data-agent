# Langfuse: запуск и проверка трасс

## 1. Что трассируется

Для каждого запуска создаются:

- корневое `AGENT`-наблюдение с запросом и финальным ответом;
- `GENERATION` для planner: входное состояние, structured action, модель и токены;
- `TOOL` для SQL и расчёта: аргументы, результат, ошибка и длительность;
- атрибуты session/run ID, mode и configuration;
- локальный JSON с копией наблюдений.

SDK работает асинхронно, поэтому runner вызывает `flush()` в `finally`, включая ошибки.

## 1.1. Docker Compose — основной вариант

```bash
cd docker
docker compose up -d
curl http://localhost:3000/api/public/health
docker compose run --rm cli trace-examples --mode offline
```

Для реальных LLM-трасс используйте `trace-examples --mode openai`. Gradio и CLI получают `LANGFUSE_BASE_URL=http://langfuse-lite:3000` внутри `shop-net`. Данные находятся в `langfuse_data:/data`, SQLite-файл — `/data/lite.db`.

```bash
docker compose exec langfuse-lite python -m langfuse_lite observations --db /data/lite.db
docker compose exec langfuse-lite python -m langfuse_lite tree <TRACE_ID> --db /data/lite.db
docker compose exec langfuse-lite python -m langfuse_lite export \
  --db /data/lite.db --out /data/langfuse-lite.html
docker compose cp langfuse-lite:/data/langfuse-lite.html ../artifacts/traces/langfuse-lite.html
```

Порт `3000` опубликован только на `127.0.0.1`: у Lite нет аутентификации. Для просмотра с другого компьютера используйте SSH tunnel или экспортированный HTML, а не публичный bind.

## 1.2. Локальный запуск без Docker

## 2. Вариант A — langfuse-lite для локальной разработки

Lite поднимается одним процессом и хранит данные в `./.langfuse/lite.db`. Аккаунт, Docker и настоящие ключи не нужны. Это beta-эмулятор для разработки, а не защищённый production Langfuse.

### Запуск

Терминал 1:

```bash
source .venv/bin/activate
export TELEMETRY_ENABLED=false
export DO_NOT_TRACK=1
python -m langfuse_lite serve --host 127.0.0.1 --port 3000
```

Терминал 2:

```bash
source .venv/bin/activate
export LANGFUSE_ENABLED=true
export LANGFUSE_BASE_URL=http://localhost:3000
export LANGFUSE_PUBLIC_KEY=pk-lf-local
export LANGFUSE_SECRET_KEY=sk-lf-local
curl -fsS http://localhost:3000/api/public/health
```

Ожидается JSON с `status=OK`. Viewer доступен на `http://localhost:3000`.

### Генерация трёх обязательных трасс

```bash
python -m shop_agent.cli trace-examples --mode offline --langfuse
```

Для финальной демонстрации с LLM:

```bash
python -m shop_agent.cli trace-examples --mode openai --langfuse
```

Каждый запуск создаёт новые случайные trace ID и перезаписывает example JSON и index.

### Проверка через CLI

```bash
python -m langfuse_lite observations
python -m langfuse_lite tree <trace_id>
python -m langfuse_lite tree <trace_id> --io
```

Успех:

```text
AGENT shop-data-agent
├─ GENERATION planner.next_action
├─ TOOL query_database
├─ GENERATION planner.next_action
├─ TOOL calculate_metrics
└─ GENERATION planner.next_action
```

Уточнение: root и один generation, финальный статус `needs_clarification`.

Сбой: три `TOOL query_database` с `ERROR` и текстом таймаута, затем generation с `finish/failed`.

Дополнительно:

```bash
python -m langfuse_lite sql "SELECT trace_id, name, type, level, latency_ms FROM observations ORDER BY start_time DESC LIMIT 20"
python -m langfuse_lite export --out artifacts/traces/langfuse-lite.html
```

`.langfuse/` не коммитится: это локальная изменяемая БД. Коммитятся JSON-экспорт, index и текстовые деревья.

## 3. Приложенные реальные примеры

Они были отправлены в запущенный Lite через официальный SDK, а затем прочитаны командой `tree`.

| Пример | Trace ID | Что проверить |
|---|---|---|
| success | `6de74eb0e6c0181d4435c94a5d768456` | SQL, расчёт, три planner-решения, финальный success |
| clarification | `ff25fce618d405f7858e5bcd626593be` | Уточнение без SQL |
| failure | `a7f190f88a3aae4fa61ba05cf754f866` | Три ошибки timeout и controlled failed |

Файлы:

- `artifacts/traces/index.json`;
- `artifacts/traces/example_*.trace.json`;
- `artifacts/traces/langfuse_trees.txt`.

Эти ID относятся к локальной БД автора сборки. После клонирования запустите генерацию заново: старая `.langfuse/lite.db` намеренно не распространяется. Для публичной сдачи дополнительно приложите скриншоты или URL из собственного Cloud/self-hosted проекта.

## 4. Вариант B — Langfuse Cloud

1. Создайте проект в Langfuse Cloud.
2. В настройках проекта создайте public/secret API keys.
3. В `.env` укажите региональный Base URL из интерфейса и ключи:

```dotenv
LANGFUSE_ENABLED=true
LANGFUSE_BASE_URL=<URL-из-настроек-проекта>
LANGFUSE_PUBLIC_KEY=pk-lf-...
LANGFUSE_SECRET_KEY=sk-lf-...
```

4. Запустите `trace-examples`.
5. Найдите трассы по session `example_success`, `example_clarification`, `example_failure` и по trace ID из index.

Ключи хранятся только в `.env`, который исключён из Git.

## 5. Вариант C — полный self-hosted Langfuse через Docker Compose

Полная установка нужна для проверки production-подобного стека. Она включает web, worker, AI Gateway, ClickHouse, MinIO, Redis и PostgreSQL и требует заметно больше ресурсов, чем Lite. Официальная актуальная инструкция: [Langfuse Docker Compose](https://langfuse.com/self-hosting/deployment/docker-compose).

Нужны Docker, Docker Compose, Git, POSIX shell и `openssl`.

```bash
mkdir -p .infra
git clone --depth=1 https://github.com/langfuse/langfuse.git .infra/langfuse
cd .infra/langfuse
```

Создайте секреты, не перезаписывая существующий `.env`:

```bash
if [ -f .env ]; then
  echo '.env exists, not overwriting'
else
  PG=$(openssl rand -hex 16)
  MINIO=$(openssl rand -hex 16)
  cat > .env <<ENV
DATABASE_URL=postgresql://postgres:${PG}@postgres:5432/postgres
POSTGRES_PASSWORD=${PG}
SALT=$(openssl rand -hex 16)
ENCRYPTION_KEY=$(openssl rand -hex 32)
NEXTAUTH_SECRET=$(openssl rand -hex 32)
CLICKHOUSE_PASSWORD=$(openssl rand -hex 16)
REDIS_AUTH=$(openssl rand -hex 16)
MINIO_ROOT_PASSWORD=${MINIO}
LANGFUSE_S3_EVENT_UPLOAD_SECRET_ACCESS_KEY=${MINIO}
LANGFUSE_S3_MEDIA_UPLOAD_SECRET_ACCESS_KEY=${MINIO}
LANGFUSE_S3_BATCH_EXPORT_SECRET_ACCESS_KEY=${MINIO}
ENV
fi
```

Запуск и ожидание:

```bash
docker compose up -d
ok=; for i in $(seq 1 60); do
  curl -sf http://localhost:3000/api/public/health && { ok=1; break; }
  sleep 5
done
[ -n "$ok" ] || echo 'Not ready: check docker compose logs langfuse-web'
docker compose ps
```

Откройте `http://localhost:3000`, создайте первого пользователя, организацию, проект и API keys. Затем используйте те же переменные проекта:

```dotenv
LANGFUSE_ENABLED=true
LANGFUSE_BASE_URL=http://localhost:3000
LANGFUSE_PUBLIC_KEY=<реальный-public-key>
LANGFUSE_SECRET_KEY=<реальный-secret-key>
```

Остановка без удаления данных:

```bash
docker compose down
```

Не используйте `down -v` для обычной остановки: флаг `-v` удаляет volumes и данные.

## 6. Диагностика

| Проблема | Проверка |
|---|---|
| SDK не может подключиться | `curl /api/public/health`, Base URL, порт 3000 |
| Нет наблюдений | `LANGFUSE_ENABLED=true`, флаг `--langfuse`, завершение процесса и flush |
| Нет токенов | Offline всегда 0; в OpenAI проверьте `response.usage` |
| Есть root, но нет tool | Смотрите локальный JSON и ошибку до вызова инструмента |
| Ошибки не видны | Проверьте `level=ERROR`, `status_message` и `langfuse-lite tree --io` |
| Нужен другой проект | Смените Base URL и оба ключа; код менять не требуется |

Не выводите `.env` и Authorization-заголовки в трассах или видео.
