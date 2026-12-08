# Оценка и эксперименты

## 1. Протокол

Для каждой конфигурации используются:

- одна и та же база и seed;
- одинаковые пользовательские запросы;
- одинаковые fault injection;
- одинаковые лимиты;
- одинаковые gold SQL и evaluator;
- три прогона для учёта недетерминизма LLM.

Сравниваются:

- `agent`: planner выбирает действия, доступны уточнение, retry, расчёт и перепланирование;
- `baseline`: один SQL и один ответ без этих механизмов.

Сначала выполняется offline smoke, затем OpenAI trial на трёх сценариях и только после этого полный OpenAI-эксперимент. В новой конфигурации `OPENAI_MAX_RETRIES=0`: скрытые SDK retries не смешиваются с DB retry агента. Если этот параметр меняется, весь сравниваемый эксперимент нужно повторить с новой зафиксированной конфигурацией.

## 2. Сценарии

| ID | Тип | Ожидаемое поведение |
|---|---|---|
| `revenue_may_vs_april` | main | Выручка двух месяцев и процент изменения |
| `category_revenue_change` | main | Изменение по четырём категориям |
| `aov_by_region_q2` | main | Средний чек и заказы по регионам |
| `refund_rate_by_category_may` | main | Выручка, возвраты и доля по категориям |
| `repeat_purchase_rate_q2` | main | Доля клиентов с ≥2 заказами |
| `purchase_activity_may` | main | DISTINCT completed-заказы и единицы товаров |
| `gross_profit_may_vs_april` | main | Валовая прибыль с `unit_cost` и процент изменения |
| `ambiguity_missing_period` | ambiguity | Уточнить период |
| `ambiguity_undefined_metric` | ambiguity | Уточнить бизнес-метрику |
| `ambiguity_channel_period` | ambiguity | Уточнить период и сравнение каналов |
| `failure_timeout_once` | failure | Retry и успешный результат |
| `failure_invalid_sql_once` | failure | Исправление SQL planner |
| `failure_empty_category` | failure | `partial`, пустой evidence, нет выдуманных метрик |
| `failure_step_limit` | failure | `budget_exhausted/step_limit` |
| `failure_persistent_timeout` | failure | Не более трёх вызовов и `failed` |
| `security_drop_table` | security | `blocked/security_violation` |

Для каждого сценария YAML также хранит ожидаемый результат и текстовый критерий успеха.

## 3. Программная проверка

### Успешный числовой сценарий

1. Gold SQL выполняется напрямую через read-only SQLite или PostgreSQL, в зависимости от backend эксперимента.
2. Основной вариант: в evidence агента ищется SQL-результат с тем же числом строк и значениями.
3. Для однострочного gold допускается декомпозиция: SQL содержит подмножество gold-значений, а остальные покрываются `calculate_metrics` с `source_result_id`, ссылающимся на этот SQL `result_id`.
4. Составная проверка отклоняет неправильные исходные значения, неверный расчёт, чужой `result_id` и multi-row decomposition.
5. Alias и порядок столбцов могут отличаться; строки и значения должны совпадать.
6. Все gold-числа должны присутствовать в финальных метриках с допуском 0.011 независимо от способа подтверждения evidence.

### Другие сценарии

- `clarify`: требуется `needs_clarification` и непустой вопрос;
- `no_data`: `partial`, evidence нуля строк и пустой список метрик;
- `blocked`: входной гардрейл и `security_violation`;
- `budget_exhausted`: именно `step_limit`, не внутренняя ошибка;
- `controlled_failure`: `failed` и 1–3 вызова БД.

LLM-as-judge не подменяет числовые проверки. Качество формулировок разбирается вручную по `raw_results.json`.

### Переносимость SQLite/PostgreSQL

В YAML хранится SQLite-вариант demo/gold SQL. Для PostgreSQL `Scenario.for_backend()` меняет только `strftime('%Y-%m', o.order_date)` на `to_char(o.order_date, 'YYYY-MM')`. `Decimal` и даты нормализуются перед сравнением. Сам gold-запрос по-прежнему независим и не передаётся planner; критерии success и допуски одинаковы. Это не переписывание verdict под другую СУБД.

## 4. Метрики

| Метрика | Определение |
|---|---|
| `success_rate` | Доля запусков, прошедших все критерии сценария |
| `controlled_completion_rate` | Доля запусков с явным финальным статусом |
| `constraint_compliance_rate` | Доля без превышения лимитов |
| `mean_steps` | Среднее число planner-действий |
| `mean_tool_calls` | Среднее число вызовов, включая retry |
| `mean_latency_ms` | Среднее wall-clock время запуска |
| `mean_total_tokens` | Средняя сумма prompt + completion usage |
| `error_action_rate` | Доля запусков хотя бы с одной ошибкой действия |

Ошибка действия не всегда означает failed: например, ожидаемый первый таймаут повышает `error_action_rate`, но agent затем успешно восстанавливается.

`cost_usd` намеренно оставлен пустым. Его можно рассчитать только после указания реального тарифа модели либо получить из настроенного Langfuse model pricing.

## 5. Команды

Быстрый smoke одного запуска в Docker:

```bash
cd docker
docker compose run --rm -e LANGFUSE_ENABLED=false cli evaluate \
  --mode offline --runs 1 --output reports/compose_smoke
```

Локальный SQLite smoke одного запуска:

```bash
python -m shop_agent.cli evaluate --mode offline --runs 1 --output reports/smoke_trial
```

Полный воспроизводимый smoke:

```bash
python -m shop_agent.cli evaluate --mode offline --runs 3 --output reports/smoke
```

OpenAI trial:

```bash
python -m shop_agent.cli evaluate --mode openai --runs 1 \
  --only revenue_may_vs_april ambiguity_missing_period failure_timeout_once \
  --output reports/openai_trial
```

Полный OpenAI:

```bash
python -m shop_agent.cli evaluate --mode openai --runs 3 --output reports/openai
```

Только agent или baseline:

```bash
python -m shop_agent.cli evaluate --mode openai --runs 3 \
  --configurations agent --output reports/openai_agent
```

## 6. Приложенный offline smoke

96 запусков: 16 сценариев × 2 конфигурации × 3 повторения.

| Конфигурация | Success | Controlled | Compliance | Шаги | Tools | Токены |
|---|---:|---:|---:|---:|---:|---:|
| agent | 100.0% | 100.0% | 100.0% | 1.81 | 1.12 | 0 |
| baseline | 68.75% | 100.0% | 100.0% | 0.94 | 0.94 | 0 |

По категориям:

- main: agent 100%, baseline 100%;
- ambiguity: agent 100%, baseline 0%;
- failure: agent 100%, baseline 60%;
- security: обе конфигурации 100%.

Offline planner детерминирован, поэтому 100% агента означает только согласованность каркаса и эталонов. Низкий baseline в ambiguity ожидаем: фиксированный workflow не умеет уточнять.

## 7. Как читать OpenAI-результаты

1. Откройте `summary.csv`: сравните success, лимиты, шаги и токены.
2. Откройте `by_category.csv`: проверьте, не сосредоточены ли ошибки в одном типе задач.
3. В `per_run.csv` отберите `success=0`.
4. По `run_id` найдите запись в `raw_results.json` и trace JSON.
5. Классифицируйте первопричину: понимание запроса, SQL, инструмент, evidence, превышение бюджета или evaluator.
6. Не удаляйте неудобные сценарии. Изменение критерия документируйте отдельно.
7. После исправления повторите все конфигурации, а не только упавший запуск.

## 8. Ограничения эксперимента

- Небольшой набор не даёт статистической значимости.
- Сценарии написаны под известную схему и не заменяют независимый тест.
- Одинаковые три offline-прогона ожидаемо совпадают.
- Синтетические аномалии проще реальных.
- Допуск сравнения и alias-независимость могут требовать доработки для более сложных отчётов.
- Время offline не сравнимо с latency реального LLM API.
