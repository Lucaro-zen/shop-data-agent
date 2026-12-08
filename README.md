# Shop Data Agent

Учебный проект «один агент с инструментами»: менеджер задаёт вопрос на русском в **Gradio**, агент уточняет неоднозначность, выбирает SQL и детерминированные расчёты, восстанавливается после временных сбоев и возвращает ответ с метриками, evidence, ограничениями, отчётом и Langfuse-трассой.

**Основной способ запуска — Docker Compose:** PostgreSQL, инициализация данных, Langfuse Lite и Gradio работают в отдельных контейнерах. Локальный SQLite-режим сохранён для разработки, unit-тестов и воспроизводимого offline evaluation.

## Что реализовано

- русскоязычный Gradio UI с примерами запросов, диалогом, уточнениями, метриками, evidence и скачиванием отчёта;
- PostgreSQL 16.11 в отдельном контейнере и отдельная read-only роль для агента;
- точные теги и digest Docker-образов, полный lock транзитивных Python-зависимостей и SHA GitHub Actions;
- SQLite-совместимость для локальных тестов; один генератор данных и общие бизнес-контракты;
- read-only SQL tool: AST, allowlist таблиц, один `SELECT`, запрет опасных функций, `LIMIT` и timeout;
- `calculate_metrics`, `AgentRunner`, structured outputs, retry, replanning, лимиты и защита от циклов;
- baseline «один SQL → один ответ»;
- 16 оценочных сценариев, включая число заказов/единиц и валовую прибыль;
- 41 автоматический тест, GitHub Actions и полноценный Compose smoke;
- Langfuse Lite в отдельном контейнере, локальные JSON traces и примеры success/clarification/failure.

> **Не смешивайте offline и LLM-результаты.** `offline` использует сценарный planner только для проверки каркаса. Он не доказывает качество модели. Для итогового эксперимента нужен `--mode openai` с вашей OpenAI-совместимой моделью.

---

## 1. Быстрый запуск через Docker Compose

### Требования

- Git;
- Docker Desktop либо Docker Engine с Compose v2;
- свободные порты `7860`, `3000`, `5433`;
- OpenAI-compatible endpoint для реальных ответов LLM.

Проверка:

```bash
git --version
docker --version
docker compose version
```

### Команды

```bash
git clone <URL-ВАШЕГО-РЕПОЗИТОРИЯ>.git shop-data-agent
cd shop-data-agent
cp docker/.env.example docker/.env
```

Откройте `docker/.env` и обязательно замените:

- `POSTGRES_PASSWORD`;
- `POSTGRES_READER_PASSWORD`;
- `GRADIO_PASSWORD`;
- `OPENAI_BASE_URL`, `OPENAI_MODEL`, `OPENAI_API_KEY` под ваш сервер.

Затем выполните требуемый сценарий:

```bash
cd docker                      # из корня; из родительского каталога: cd shop-data-agent/docker
docker compose up -d
docker compose ps
```

Первая сборка скачивает зависимости и занимает несколько минут. Ручная миграция не нужна: `db-init` дождётся PostgreSQL, создаст схему, заполнит пустую БД и настроит read-only роль. Повторный `up` не удаляет данные.

Все runtime-образы закреплены точным тегом **и digest**, Python-пакеты — полным lock-файлом. Поэтому повторный `up -d` без `pull` не оставляет скрытую проблему устаревания версий: он воспроизводит именно зафиксированный стек, а обновление выполняется только осознанным изменением файлов в Git. См. [Воспроизводимость](docs/REPRODUCIBILITY.md).

Docker-хост может работать на **Ubuntu 26.04 LTS**. Метка `ubuntu-26.04` в `.github/workflows/ci.yml` относится только к GitHub-hosted runner; она не является требованием к вашей host-ОС. Контейнеры приложения используют Debian `bookworm`, а PostgreSQL — Alpine `3.22`.

Если контейнерный Python-код изменился:

```bash
docker compose up -d --build
```

### Где открыть интерфейс

- на сервере: **http://localhost:7860**;
- с другого компьютера локальной сети: **http://IP-СЕРВЕРА:7860**;
- логин по умолчанию из примера: `manager`;
- пароль: значение `GRADIO_PASSWORD`, которое вы задали вместо `manager_change_me`.

Узнать IP на Linux можно командой `hostname -I`, на macOS — `ipconfig getifaddr en0`, в Windows — `ipconfig`. Firewall должен разрешать входящие TCP-подключения на порт `7860` только из вашей локальной сети.

`GRADIO_BIND_ADDRESS=0.0.0.0` разрешает LAN-доступ. Для запуска только на самом сервере задайте `127.0.0.1`. Публичный `share=True` не используется.

### Контрольная точка Docker

```bash
# Из каталога docker/
docker compose ps
docker compose exec -T gradio python -m shop_agent.cli check-db
docker compose logs --tail=100 gradio
```

`check-db` должен вернуть `status=OK`, `backend=postgresql`, `readonly=true`, 1120 заказов, 2277 позиций и 64 возврата. Апрельская выручка — `246358.45`, майская — `127101.93`; валовая прибыль — соответственно `58706.61` и `34275.80`.

Полный автоматический проход:

```bash
# Из корня репозитория
bash scripts/docker_smoke.sh
```

Он проверяет healthchecks, PostgreSQL read-only, Gradio через реальный `AgentRunner` и 32 offline evaluation-запуска.

---

## 2. Как работать менеджеру

1. Введите вопрос или выберите пример.
2. Нажмите **«Получить ответ»**.
3. Если статус — **«Нужно уточнение»**, ответьте коротко в том же поле. UI свяжет ответ с исходным вопросом.
4. Основной блок показывает статус, вывод, метрики и ограничения.
5. В **«Доказательства и ход выполнения»** доступны фактически вызванный SQL, калькулятор, действия, trace ID, Markdown-отчёт и trace JSON.
6. **«Новый диалог»** очищает только состояние текущей UI-сессии, не базу и не сохранённые traces.

Примеры:

```text
Сколько completed-заказов оформили и сколько единиц товара продали в мае 2025?
Сравни валовую прибыль completed-заказов в мае 2025 с апрелём 2025.
Сравни выручку completed-заказов в мае 2025 с апрелём 2025.
Рассчитай средний чек completed-заказов по регионам за Q2 2025.
Как изменилась выручка?   ← пример корректного уточнения периода
```

**Метрические границы:**

- «закупки» неоднозначны: в датасете есть продажи покупателям, но нет закупок у поставщиков;
- число заказов считается через `COUNT(DISTINCT order_id)`, единицы — через `SUM(quantity)`;
- выручка — `SUM(quantity * unit_price * (1 - discount))` для completed-заказов;
- валовая прибыль — `SUM(quantity * (unit_price * (1 - discount) - unit_cost))` для completed-заказов;
- валовая прибыль не является чистой: возвраты, налоги и операционные расходы не вычитаются.

Менеджер не получает поле произвольного SQL и не видит credentials БД. Все запросы проходят через существующий `AgentRunner` и guardrails.

---

## 3. Контейнерная архитектура

| Сервис | Назначение | Запуск |
|---|---|---|
| `postgres` | PostgreSQL 16.11 по неизменяемому digest и постоянные данные | Всегда |
| `db-init` | Идемпотентная схема, seed=42, reader role | Одноразово после healthcheck БД |
| `langfuse-lite` | Локальный tracing backend и SQLite volume | Всегда |
| `gradio` | Manager UI + AgentRunner + read-only DB client | Всегда |
| `cli` | Evaluation, trace examples, диагностика | Только профиль `tools` / `docker compose run` |

```text
Браузер менеджера
       │ HTTP :7860, optional auth
       ▼
   Gradio ───────────────► OpenAI-compatible LLM / vLLM / LM Studio
       │ structured actions
       ├─► AgentRunner → query_database ─► PostgreSQL (shop_reader, read-only)
       │                  └─ calculate_metrics / ReportBuilder
       ├─► Langfuse SDK ─────────────────► langfuse-lite :3000
       └─► reports + local trace JSON ───► named volume

postgres:5432 ◄─ db-init (admin only in init container)
```

Named volumes: `postgres_data`, `langfuse_data`, `agent_artifacts`, `evaluation_reports`. Как и в организации Dify, конфигурация вынесена в `docker/`, зависимости стартуют по healthchecks, состояние хранится в volumes. В отличие от Dify, нет лишних для учебной задачи Redis/vector DB/worker-кластера.

PostgreSQL и Langfuse публикуются только на `127.0.0.1` сервера. У Langfuse Lite нет аутентификации; не заменяйте его bind на `0.0.0.0` в недоверенной сети.

Подробнее: [docs/DOCKER.md](docs/DOCKER.md).

---

## 4. Полезные команды Compose

Все команды ниже выполняются из `shop-data-agent/docker`, если не указано иное.

```bash
# Логи
docker compose logs -f gradio
docker compose logs -f db-init postgres langfuse-lite

# Перезапуск UI без пересоздания БД
docker compose restart gradio

# Остановка с сохранением volumes
docker compose down

# Повторная проверка конфигурации
docker compose config --quiet

# Offline smoke evaluation, 16 × 2 × 1 = 32 запуска
docker compose run --rm -e LANGFUSE_ENABLED=false cli evaluate \
  --mode offline --runs 1 --output reports/compose_smoke

# Полный offline smoke, 96 запусков
docker compose run --rm -e LANGFUSE_ENABLED=false cli evaluate \
  --mode offline --runs 3 --output reports/compose_smoke_full

# Скопировать отчёт на хост (volume также подключён к gradio)
docker compose cp gradio:/app/reports/compose_smoke ../reports/compose_smoke
```

Для нового полного LLM-эксперимента используйте отдельный каталог, чтобы не перезаписать предыдущие результаты:

```bash
docker compose run --rm cli evaluate \
  --mode openai --runs 3 --output reports/openai_compose_v2
```

Не меняйте модель, evaluator или limits посередине сравниваемого эксперимента и не удаляйте неудобные FAIL.

### Просмотр PostgreSQL

```bash
docker compose exec postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
```

В psql:

```sql
SELECT status, COUNT(*) FROM orders GROUP BY status ORDER BY status;
SELECT * FROM products LIMIT 5;
\q
```

Для DBeaver/DataGrip: host `localhost` на сервере, port `5433`, database/user/password из `docker/.env`. Для аналитического доступа используйте `shop_reader`, а не admin.

> `docker compose down -v` удалит БД, traces, отчёты и Langfuse volume. Это отдельная деструктивная операция, а не обычная остановка.

---

## 5. Локальный запуск для разработки

Docker для этого варианта не нужен. Каноническая версия — **Python 3.12.12** (указана в `.python-version` и CI); пакетный код совместим с Python 3.11+, но полный lock проверяется на CPython 3.12/Linux.

```bash
git clone <URL-ВАШЕГО-РЕПОЗИТОРИЯ>.git shop-data-agent
cd shop-data-agent
python3.12 -m venv .venv           # Windows: py -3.12 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
python -m pip install --no-deps -r requirements.lock
pip install -e . --no-deps
cp .env.example .env
python -m shop_agent.cli init-db --force
python -m shop_agent.cli check-db
pytest
```

Ожидается **41 passed**. Если у вас уже идёт старый evaluation, не выполняйте `init-db --force` против его БД. Дождитесь завершения или используйте отдельный путь:

```bash
python -m shop_agent.cli --db /tmp/shop-agent-v2.db init-db --force
```

Запуск локального Gradio с SQLite:

```bash
AGENT_MODE=openai python -m shop_agent.ui
```

Без LLM можно проверить только механику UI:

```bash
AGENT_MODE=offline LANGFUSE_ENABLED=false python -m shop_agent.ui
```

Offline UI всегда использует `OFFLINE_SCENARIO_ID` и не является свободным аналитическим агентом.

---

## 6. Настройка реальной LLM

Для текущего vLLM в `docker/.env.example` сохранён учебный пример:

```dotenv
OPENAI_API_KEY=vllm
OPENAI_MODEL=nvidia/GLM-5.3-Flash-FP4-Local
OPENAI_BASE_URL=http://172.22.16.97:8000/v1
OPENAI_RESPONSE_FORMAT=none
OPENAI_MAX_RETRIES=0
OPENAI_REQUEST_TIMEOUT_S=30
```

IP и модель должны соответствовать вашей сети и `/v1/models`. Для LM Studio на Docker-хосте:

```dotenv
OPENAI_API_KEY=lm-studio
OPENAI_MODEL=<точный-id-модели>
OPENAI_BASE_URL=http://host.docker.internal:1234/v1
OPENAI_RESPONSE_FORMAT=json_schema
```

На Linux `host.docker.internal:host-gateway` уже добавлен в Compose. Проверьте, что LM Studio слушает не только loopback и firewall допускает Docker-хост.

`OPENAI_RESPONSE_FORMAT`:

- `json_object` — стандартный JSON mode;
- `json_schema` — transport schema без `$ref`/корневого union;
- `none` — `response_format` не отправляется, но Pydantic-валидация сохраняется.

`OPENAI_MAX_RETRIES=0` отключает скрытые SDK retries. Повторы агента явны и видны в трассе. Не сравнивайте запуски с разной retry-политикой.

Сначала один LLM-запрос через UI, затем trial:

```bash
docker compose run --rm cli evaluate --mode openai --runs 1 \
  --only revenue_may_vs_april ambiguity_missing_period failure_timeout_once \
  --output reports/openai_compose_trial
```

---

## 7. Langfuse

Compose запускает Lite автоматически. Health на самом сервере:

```bash
curl http://localhost:3000/api/public/health
```

Создать три трассы без LLM:

```bash
docker compose run --rm cli trace-examples --mode offline
```

С реальной моделью:

```bash
docker compose run --rm cli trace-examples --mode openai
```

Посмотреть observations и дерево:

```bash
docker compose exec langfuse-lite python -m langfuse_lite observations --db /data/lite.db
docker compose exec langfuse-lite python -m langfuse_lite tree <TRACE_ID> --db /data/lite.db
```

Экспорт standalone HTML viewer:

```bash
docker compose exec langfuse-lite python -m langfuse_lite export \
  --db /data/lite.db --out /data/langfuse-lite.html
docker compose cp langfuse-lite:/data/langfuse-lite.html ../artifacts/traces/langfuse-lite.html
```

Lite — учебный локальный backend, не production Langfuse. Подробности и Cloud/full self-hosted переключение: [docs/LANGFUSE.md](docs/LANGFUSE.md).

---

## 8. Оценка и приложенный smoke

Источник сценариев: `evaluation/scenarios.yaml`. Gold SQL не передаётся planner. PostgreSQL-адаптер меняет только выражение месяца `strftime` → `to_char`, не критерии и не verdict.

Приложенный `reports/smoke` содержит **96 offline-запусков**: 16 сценариев × 2 конфигурации × 3 повторения.

| Конфигурация | Success | Controlled | Compliance | Шаги | Tools | Токены |
|---|---:|---:|---:|---:|---:|---:|
| agent | 100.0% | 100.0% | 100.0% | 1.81 | 1.12 | 0 |
| baseline | 68.75% | 100.0% | 100.0% | 0.94 | 0.94 | 0 |

Это детерминированная проверка каркаса, **не качество LLM**. Основной числовой эксперимент читайте в отдельном `reports/openai*`: `summary.csv`, `by_category.csv`, `per_run.csv`, `raw_results.json`, `comparison.md`.

## 9. Документы

- [Docker и LAN](docs/DOCKER.md) — запуск, volumes, безопасность, troubleshooting.
- [Воспроизводимость](docs/REPRODUCIBILITY.md) — image digest, lock-файлы, CI SHA и порядок обновлений.
- [Дизайн](docs/DESIGN.md) — архитектура, состояние, инструменты, НФТ и ограничения.
- [База данных](docs/DATABASE.md) — DDL, seed, метрики, SQLite/PostgreSQL.
- [Оценка](docs/EVALUATION.md) — 16 сценариев, критерии и протокол.
- [Langfuse](docs/LANGFUSE.md) — traces и экспорт.
- [Анализ ошибок](docs/ERROR_ANALYSIS.md) — дефекты и классификация FAIL.
- [Примеры traces](artifacts/traces/README.md).

## 10. Контрольные точки сдачи

| Точка | Проверка | Критерий |
|---|---|---|
| CP0 | Python или Docker imports/config | Зависимости согласованы |
| CP1 | `check-db` | Числа строк, FK=0, read-only |
| CP2 | `pytest` | 41 passed |
| CP3 | Agent/baseline на timeout | Agent восстановился, baseline нет |
| CP4 | Один реальный LLM-запрос | Structured output, evidence, usage |
| CP5 | Langfuse traces | Success, clarification, failure |
| CP6 | Полный LLM evaluation | Отчёты и честный разбор FAIL |
| CP7 | Clean clone | env → Compose → health/UI/tests/evaluation |
| CP8 | Сдача | GitHub, документы, метрики, traces, видео 3–5 минут |

## 11. GitHub

```bash
git init
git add .
git commit -m "Add Docker Compose, PostgreSQL and Gradio analytics agent"
git branch -M main
git remote add origin <URL-ВАШЕГО-РЕПОЗИТОРИЯ>.git
git push -u origin main
```

Перед push выполните `git status --ignored`. Не коммитьте `.env`, `docker/.env`, реальные API keys, `.langfuse/`, `data/*.db`, manifests, cache и массовые traces. CI содержит unit/SQLite job и отдельный полный Compose smoke без обращений к внешней LLM. Версии runner, Actions, Python и зависимостей зафиксированы; коммитьте оба lock-файла и `.python-version`.

## 12. Демо-видео 3–5 минут

1. 25 секунд — бизнес-задача и контейнерная схема.
2. 35 секунд — `docker compose up -d`, healthchecks, Gradio по LAN.
3. 55 секунд — заказ/выручка/валовая прибыль, SQL и evidence.
4. 35 секунд — уточнение неоднозначного вопроса.
5. 35 секунд — timeout/retry или blocked.
6. 35 секунд — agent/baseline и таблица метрик.
7. 30 секунд — три Langfuse traces и ограничения эксперимента.

## Troubleshooting

- **`docker compose` не найден** — установите Docker Desktop или Compose v2; старый `docker-compose` не нужен.
- **Порт занят** — измените `GRADIO_PORT`, `LANGFUSE_PORT`, `POSTGRES_EXTERNAL_PORT` в `docker/.env`.
- **Gradio unhealthy** — смотрите `logs db-init`, `logs postgres`, `logs langfuse-lite`, затем `logs gradio`; UI стартует только после них.
- **LLM не отвечает из контейнера** — проверьте `OPENAI_BASE_URL`, точный model ID, firewall и `host.docker.internal` для сервера на хосте.
- **LLM возвращает Markdown вместо JSON** — смените response format на поддерживаемый; Pydantic-ошибки нельзя скрывать.
- **`db_error`/permission denied** — проверьте, что `db-init` завершился успешно; не давайте агенту admin credentials.
- **Пустой результат** — проверьте фильтр; отсутствие строк не превращается автоматически в ноль.
- **Новые прибыльные запросы против старой SQLite** — пересоздайте отдельную БД: старый файл не содержит `unit_cost`.
- **Langfuse недоступен из LAN** — это намеренный safe default; используйте CLI/export на сервере или SSH tunnel.
