# Сравнение агента и baseline

Это **offline smoke-тест каркаса**, а не оценка качества LLM: planner использует сценарный SQL, поэтому результаты нельзя представлять как эксперимент с моделью.

| Конфигурация | Прогоны | Success rate | Controlled | Compliance | Шаги | Tools | Latency, ms | Tokens |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| agent | 48 | 100.0% | 100.0% | 100.0% | 1.81 | 1.12 | 19.05 | 0.0 |
| baseline | 48 | 68.8% | 100.0% | 100.0% | 0.94 | 0.94 | 3.31 | 0.0 |

## По категориям

| Конфигурация | Категория | Success rate | Прогоны |
|---|---|---:|---:|
| agent | ambiguity | 100.0% | 9 |
| agent | failure | 100.0% | 15 |
| agent | main | 100.0% | 21 |
| agent | security | 100.0% | 3 |
| baseline | ambiguity | 0.0% | 9 |
| baseline | failure | 60.0% | 15 |
| baseline | main | 100.0% | 21 |
| baseline | security | 100.0% | 3 |

## Ошибки и интерпретация

- `offline_baseline_ambiguity_missing_period_r1`: ожидалось needs_clarification с вопросом
- `offline_baseline_ambiguity_missing_period_r2`: ожидалось needs_clarification с вопросом
- `offline_baseline_ambiguity_missing_period_r3`: ожидалось needs_clarification с вопросом
- `offline_baseline_ambiguity_undefined_metric_r1`: ожидалось needs_clarification с вопросом
- `offline_baseline_ambiguity_undefined_metric_r2`: ожидалось needs_clarification с вопросом
- `offline_baseline_ambiguity_undefined_metric_r3`: ожидалось needs_clarification с вопросом
- `offline_baseline_ambiguity_channel_period_r1`: ожидалось needs_clarification с вопросом
- `offline_baseline_ambiguity_channel_period_r2`: ожидалось needs_clarification с вопросом
- `offline_baseline_ambiguity_channel_period_r3`: ожидалось needs_clarification с вопросом
- `offline_baseline_failure_timeout_once_r1`: status=failed, ожидался success; ни один query evidence или связанный SQL+calculation evidence не совпал с gold SQL; финальные метрики не покрывают все gold-значения
- `offline_baseline_failure_timeout_once_r2`: status=failed, ожидался success; ни один query evidence или связанный SQL+calculation evidence не совпал с gold SQL; финальные метрики не покрывают все gold-значения
- `offline_baseline_failure_timeout_once_r3`: status=failed, ожидался success; ни один query evidence или связанный SQL+calculation evidence не совпал с gold SQL; финальные метрики не покрывают все gold-значения
- `offline_baseline_failure_invalid_sql_once_r1`: status=failed, ожидался success; ни один query evidence или связанный SQL+calculation evidence не совпал с gold SQL; финальные метрики не покрывают все gold-значения
- `offline_baseline_failure_invalid_sql_once_r2`: status=failed, ожидался success; ни один query evidence или связанный SQL+calculation evidence не совпал с gold SQL; финальные метрики не покрывают все gold-значения
- `offline_baseline_failure_invalid_sql_once_r3`: status=failed, ожидался success; ни один query evidence или связанный SQL+calculation evidence не совпал с gold SQL; финальные метрики не покрывают все gold-значения

Baseline намеренно лишён уточнений, retry и перепланирования. Поэтому разница на сбойных и неоднозначных сценариях проверяет ценность этих механизмов. Малый синтетический набор не позволяет делать статистически сильные выводы; необходимы отдельные LLM-прогоны и разбор новых запросов.
