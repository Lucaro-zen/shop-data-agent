#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

# Приоритет: явный PYTHON → локальное .venv → системный python3.
if [[ -z "${PYTHON:-}" ]]; then
  if [[ -x "$PWD/.venv/bin/python" ]]; then
    PYTHON="$PWD/.venv/bin/python"
  else
    PYTHON="python3"
  fi
fi

# Отдельная БД: активная data/shop.db и reports/openai не пересоздаются.
DB_PATH="${DB_PATH:-$ROOT/data/checkpoint.db}"

printf '\n[CP0] Импорты\n'
"$PYTHON" -c "import shop_agent, pydantic, sqlglot, langfuse, gradio, psycopg; print('imports OK')"

printf '\n[CP1] Создание и проверка изолированной БД: %s\n' "$DB_PATH"
"$PYTHON" -m shop_agent.cli --db "$DB_PATH" init-db --force
"$PYTHON" -m shop_agent.cli --db "$DB_PATH" check-db

printf '\n[CP2] Тесты\n'
"$PYTHON" -m pytest

printf '\n[CP3a] Agent на временном таймауте\n'
"$PYTHON" -m shop_agent.cli --db "$DB_PATH" run --mode offline --configuration agent \
  --scenario-id failure_timeout_once --run-id checkpoint_agent

printf '\n[CP3b] Baseline на том же таймауте\n'
"$PYTHON" -m shop_agent.cli --db "$DB_PATH" run --mode offline --configuration baseline \
  --scenario-id failure_timeout_once --run-id checkpoint_baseline

printf '\n[Smoke] Один проход всех сценариев\n'
"$PYTHON" -m shop_agent.cli --db "$DB_PATH" evaluate --mode offline --runs 1 \
  --output reports/checkpoint_smoke

printf '\nКаркас проверен. Следующие ручные точки: OpenAI trial и Langfuse из README.\n'
