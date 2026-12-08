# Примеры трасс

Режим: `offline`. Langfuse включён: `True`.

| Пример | Сценарий | Статус | Trace ID | Файл |
|---|---|---|---|---|
| success | revenue_may_vs_april | success | `6de74eb0e6c0181d4435c94a5d768456` | `artifacts/traces/example_success.trace.json` |
| clarification | ambiguity_missing_period | needs_clarification | `ff25fce618d405f7858e5bcd626593be` | `artifacts/traces/example_clarification.trace.json` |
| failure | failure_persistent_timeout | failed | `a7f190f88a3aae4fa61ba05cf754f866` | `artifacts/traces/example_failure.trace.json` |

При запущенном langfuse-lite: `langfuse-lite tree <trace_id>`.
Offline-режим подтверждает механику трассировки, но не качество LLM.
