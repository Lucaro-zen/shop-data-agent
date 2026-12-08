from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel


class Scenario(BaseModel):
    id: str
    category: Literal["main", "ambiguity", "failure", "security"]
    query: str
    expected_behavior: Literal["success", "clarify", "no_data", "blocked", "budget_exhausted", "controlled_failure"]
    expected_result: str
    success_criteria: str
    demo_sql: str | None = None
    gold_sql: str | None = None
    fault: str | None = None
    max_steps: int = 12
    notes: str = ""

    def for_backend(self, backend: str) -> "Scenario":
        """Переносит только SQLite date-format expression; критерий и данные не меняются."""
        if backend != "postgresql":
            return self

        def translate(sql: str | None) -> str | None:
            if sql is None:
                return None
            return sql.replace(
                "strftime('%Y-%m', o.order_date)",
                "to_char(o.order_date, 'YYYY-MM')",
            )

        return self.model_copy(update={
            "demo_sql": translate(self.demo_sql),
            "gold_sql": translate(self.gold_sql),
        })


def load_scenarios(path: str | Path) -> list[Scenario]:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    return [Scenario.model_validate(item) for item in raw]


def metrics_from_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Единый offline/эталонный перевод чисел результата в метрики."""
    metrics = []
    for index, row in enumerate(rows, start=1):
        label = next((str(row[k]) for k in ("category", "region", "month", "channel")
                      if k in row and row[k] is not None), f"row_{index}")
        for column, value in row.items():
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                continue
            unit = "%" if any(x in column for x in ("pct", "rate", "percent")) else ""
            metrics.append({"name": f"{label}.{column}" if len(rows) > 1 else column,
                            "value": value, "unit": unit})
    return metrics
