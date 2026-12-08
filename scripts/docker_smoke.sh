#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT/docker"

if [[ ! -f .env ]]; then
  echo "Сначала выполните: cp docker/.env.example docker/.env" >&2
  exit 1
fi

docker compose config --quiet
docker compose up -d --build

echo "Ожидание healthcheck Gradio..."
healthy=""
for _ in $(seq 1 60); do
  cid="$(docker compose ps -q gradio)"
  if [[ -n "$cid" ]]; then
    healthy="$(docker inspect --format='{{if .State.Health}}{{.State.Health.Status}}{{end}}' "$cid")"
    if [[ "$healthy" == "healthy" ]]; then
      break
    fi
  fi
  sleep 5
done
if [[ "$healthy" != "healthy" ]]; then
  docker compose ps
  docker compose logs --tail=100
  echo "Gradio не стал healthy" >&2
  exit 1
fi

docker compose exec -T gradio python -m shop_agent.cli check-db
docker compose run --rm -e LANGFUSE_ENABLED=false cli evaluate \
  --mode offline --runs 1 --output reports/docker_smoke

docker compose exec -T \
  -e AGENT_MODE=offline -e LANGFUSE_ENABLED=false gradio python - <<'PY'
from shop_agent.ui import ManagerAgent, run_query
view = run_query("Проверка UI", None, [], ManagerAgent())
assert len(view[5]) == 3, "Метрики не отображены"
assert len(view[7]) == 2, "SQL/calculation evidence не отображены"
assert view[11] and view[12], "Отчёт или trace не создан"
print("Gradio + AgentRunner + PostgreSQL: OK")
PY

docker compose ps
echo "Smoke завершён. Отчёт: named volume evaluation_reports, reports/docker_smoke."
