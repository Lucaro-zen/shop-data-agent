# Воспроизводимость и фиксация версий

## 1. Что именно зафиксировано

Повторный `git clone` и `docker compose up -d` не должен незаметно подтянуть новые major/minor/patch-версии. Для этого версии зафиксированы на нескольких уровнях.

| Компонент | Зафиксированное значение |
|---|---|
| Python runtime | `python:3.12.12-slim-bookworm` |
| Python image digest | `sha256:593bd06efe90efa80dc4eee3948be7c0fde4134606dd40d8dd8dbcade98e669c` |
| PostgreSQL | `postgres:16.11-alpine3.22` |
| PostgreSQL image digest | `sha256:4ddcf75a487ff3793dcb8bd5e085304c4b03b99cd7f5fc93f7961ba19e25af08` |
| Python build backend | `setuptools==80.9.0` |
| Прямые Python-зависимости | Точные `==` в `requirements.txt` |
| Всё дерево Python-зависимостей | 79 пакетов в `requirements.lock` |
| Langfuse Lite | `langfuse-lite==0.1.1` и отдельный lock в `docker/` |
| GitHub runner | `ubuntu-26.04`, не `ubuntu-latest` |
| `actions/checkout` | Коммит `11bd71901bbe5b1630ceea73d27597364c9af683` (`v4.2.2`) |
| `actions/setup-python` | Коммит `a26af69be951a213d495a4c3e4e4022e16d87065` (`v5.6.0`) |
| Python в CI | `3.12.12` |
| Датасет | Генератор с `seed=42` и общий `dataset_sha256` |

Digest относится к multi-arch manifest. Docker выбирает слой для amd64 или arm64, но не подставляет другую версию образа. Теги и digest проверены через официальный Docker Hub API.

## 2. Почему недостаточно закрепить только прямые pip-зависимости

Например, `gradio==5.49.1` сам ограничивает диапазоны собственных зависимостей. Если закрепить только Gradio, новая совместимая версия транзитивного пакета всё равно может попасть в следующую сборку.

Поэтому:

- `requirements.txt` — читаемый список прямых требований для последующего осознанного обновления;
- `requirements.lock` — фактически установленное и проверенное дерево всех пакетов с точными версиями;
- `docker/requirements-langfuse-lite.txt` и `.lock` — отдельная минимальная установка Lite;
- установка выполняется с `--no-deps`, чтобы pip не запускал повторный dependency resolution и не добавлял незаписанные версии.

Dockerfile и CI используют именно lock-файлы:

```bash
python -m pip install --no-deps -r requirements.lock
python -m pip install -e . --no-deps
```

Команда `pip install --upgrade pip` намеренно отсутствует в инструкциях. В Docker версия pip принадлежит зафиксированному digest базового образа. Build isolation устанавливает только указанный в `pyproject.toml` `setuptools==80.9.0`.

## 3. Воспроизведение после clone

```bash
git clone <URL-РЕПОЗИТОРИЯ>.git shop-data-agent
cd shop-data-agent
cp docker/.env.example docker/.env
# Заменить passwords и параметры LLM в docker/.env
cd docker
docker compose config --quiet
docker compose up -d --build
docker compose ps
```

`--build` заново собирает локальные app-образы из зафиксированных Dockerfile и lock-файлов. Для обычного первого запуска достаточно `docker compose up -d`: Compose сам построит отсутствующие образы.

`docker compose pull` не нужен для получения «свежих» версий. При желании проверить наличие ровно указанного PostgreSQL-образа его можно выполнить, но tag + digest не позволяют ему перейти на более новый PostgreSQL. Base images app-контейнеров аналогично выбираются по digest во время build.

## 4. Как правильно обновлять версии

Обновление — отдельное ревью, а не побочный эффект перезапуска:

1. Изменить конкретную прямую версию в `requirements.txt` или `docker/requirements-langfuse-lite.txt`.
2. В чистом CPython 3.12/Linux окружении установить прямые требования и получить новый `pip freeze`.
3. Обновить соответствующий lock целиком, без ручного смешивания старого и нового деревьев.
4. Для обновления образа изменить одновременно точный тег и digest в обоих Dockerfile либо в Compose.
5. Проверить diff зависимостей и release notes.
6. Запустить `pytest`, `scripts/checkpoints.sh`, `scripts/docker_smoke.sh` и GitHub Actions.
7. Если изменились данные, метрики или поведение LLM, повторить общий evaluation-протокол и описать отличия.

Для lock-файлов важно сохранить формат `имя==версия`; regression-тест отклоняет незакреплённые строки. Тесты также проверяют точные image digest, SHA Actions и отсутствие `ubuntu-latest`.

## 5. Границы воспроизводимости

- Каноническая среда — Docker на CPython 3.12/Linux. `requirements.txt` оставлен для разработки на других платформах, но полный lock проверяется прежде всего в Linux/CI.
- Lock фиксирует версии Python-пакетов, но не содержит SHA-256 каждого wheel/sdist. Docker base images, напротив, закреплены по digest содержимого.
- Host Ubuntu, runner GitHub Actions и userspace контейнеров — три разных слоя. На Docker-хосте можно использовать Ubuntu 26.04 LTS: устанавливать Ubuntu 24.04 не требуется. App-образы основаны на Debian `bookworm`, PostgreSQL — на Alpine `3.22`, а не на Ubuntu 24.04.
- Метка `ubuntu-26.04` относится только к GitHub-hosted runner. Она фиксирует поколение CI runner, а сам runner image получает обслуживание GitHub. Действия CI при этом закреплены по SHA.
- По [официальному циклу выпусков Ubuntu](https://ubuntu.com/about/release-cycle) стандартная поддержка 26.04 LTS продолжается до мая 2031, 24.04 LTS — до мая 2029, а 22.04 LTS — до мая 2027. Поэтому срок окончания поддержки 24.04 не следует путать со сроком для 22.04.
- Внешний vLLM/LM Studio не входит в Compose. Одинаковый `OPENAI_MODEL` не доказывает, что удалённый сервер отдаёт побитово ту же модель или tokenizer. Для строгого LLM-эксперимента дополнительно сохраняйте model revision, server version и параметры генерации.
- Offline smoke и датасет детерминированы. Ответы hosted LLM и wall-clock latency могут отличаться даже при полностью зафиксированном приложении.
