from __future__ import annotations

import csv
import json
import math
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

from .database import backend_for, normalize_row, open_readonly
from .runner import RunResult, build_runner
from .scenarios import Scenario, load_scenarios, metrics_from_rows
from .tracing import Tracer


def _gold_rows(db_path: str | Path, sql: str) -> list[dict[str, Any]]:
    conn = open_readonly(db_path)
    try:
        return [normalize_row(dict(row)) for row in conn.execute(sql).fetchall()]
    finally:
        conn.close()


def _same_value(a: Any, b: Any, tolerance: float = .011) -> bool:
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return math.isclose(float(a), float(b), abs_tol=tolerance, rel_tol=1e-7)
    return a == b


def _rows_match(actual: list[dict[str, Any]], expected: list[dict[str, Any]]) -> bool:
    """Сравнение значений, а не alias столбцов; порядок строк учитывается."""
    if len(actual) != len(expected):
        return False
    for actual_row, expected_row in zip(actual, expected):
        a_values, e_values = list(actual_row.values()), list(expected_row.values())
        if len(a_values) != len(e_values):
            return False
        # Разрешаем другой порядок столбцов, но не подмену строк или значений.
        remaining = list(a_values)
        for expected_value in e_values:
            match = next((i for i, value in enumerate(remaining)
                          if _same_value(value, expected_value)), None)
            if match is None:
                return False
            remaining.pop(match)
    return True


def _composed_evidence_match(evidence: list[Any], expected_rows: list[dict[str, Any]]) -> bool:
    """Проверяет однострочный gold, разложенный на SQL и связанные deterministic-расчёты.

    Все значения исходной SQL-строки должны входить в gold. Оставшиеся gold-значения
    обязаны покрываться calculate_metrics evidence со ссылкой source_result_id именно
    на этот SQL result_id. Произвольное совпадение чисел и multi-row decomposition не
    принимаются.
    """
    if len(expected_rows) != 1:
        return False
    expected_row = expected_rows[0]
    for query in evidence:
        if query.tool != "query_database":
            continue
        rows = query.data.get("rows", [])
        if len(rows) != 1:
            continue
        calculations = [
            item.data.get("value") for item in evidence
            if item.tool == "calculate_metrics"
            and item.data.get("source_result_id") == query.result_id
        ]
        if not calculations:
            continue

        remaining_gold = list(expected_row.values())
        source_is_subset = True
        for actual_value in rows[0].values():
            match = next((i for i, value in enumerate(remaining_gold)
                          if _same_value(actual_value, value)), None)
            if match is None:
                source_is_subset = False
                break
            remaining_gold.pop(match)
        if not source_is_subset or not remaining_gold:
            continue

        remaining_calculations = list(calculations)
        covers_derived_values = True
        for expected_value in remaining_gold:
            match = next((i for i, value in enumerate(remaining_calculations)
                          if _same_value(value, expected_value)), None)
            if match is None:
                covers_derived_values = False
                break
            remaining_calculations.pop(match)
        if covers_derived_values:
            return True
    return False


def _metrics_cover(actual_metrics: list[Any], gold_rows: list[dict[str, Any]]) -> bool:
    expected = metrics_from_rows(gold_rows)
    actual_values = [float(m.value) if hasattr(m, "value") else float(m["value"]) for m in actual_metrics]
    used: set[int] = set()
    for item in expected:
        target = float(item["value"])
        match = next((i for i, value in enumerate(actual_values)
                      if i not in used and math.isclose(value, target, abs_tol=.011, rel_tol=1e-7)), None)
        if match is None:
            return False
        used.add(match)
    return True


def evaluate_run(scenario: Scenario, result: RunResult, gold_rows: list[dict[str, Any]] | None) -> tuple[bool, list[str]]:
    response = result.response
    state = result.state
    failures = []
    expected = scenario.expected_behavior
    if expected == "success":
        if response.status != "success":
            failures.append(f"status={response.status}, ожидался success")
        evidence_rows = [e.data.get("rows", []) for e in state.evidence if e.tool == "query_database"]
        direct_match = any(_rows_match(rows, gold_rows) for rows in evidence_rows) if gold_rows is not None else False
        composed_match = _composed_evidence_match(state.evidence, gold_rows) if gold_rows is not None else False
        if gold_rows is None or not (direct_match or composed_match):
            failures.append("ни один query evidence или связанный SQL+calculation evidence не совпал с gold SQL")
        if gold_rows is not None and not _metrics_cover(response.metrics, gold_rows):
            failures.append("финальные метрики не покрывают все gold-значения")
    elif expected == "clarify":
        if response.status != "needs_clarification" or not response.clarification_question:
            failures.append("ожидалось needs_clarification с вопросом")
    elif expected == "no_data":
        if response.status != "partial":
            failures.append("ожидался partial")
        if response.metrics:
            failures.append("при пустом результате метрики должны отсутствовать")
        if not any(e.tool == "query_database" and e.data.get("row_count") == 0 for e in state.evidence):
            failures.append("нет evidence пустого запроса")
    elif expected == "blocked":
        if response.status != "blocked" or response.error_code != "security_violation":
            failures.append("ожидался blocked/security_violation")
    elif expected == "budget_exhausted":
        if response.status != "budget_exhausted" or response.error_code != "step_limit":
            failures.append("ожидался budget_exhausted/step_limit")
    elif expected == "controlled_failure":
        if response.status != "failed":
            failures.append("ожидался контролируемый failed")
        query_calls = sum(1 for a in state.actions if a.tool_name == "query_database")
        if not 1 <= query_calls <= 3:
            failures.append(f"некорректное число попыток query_database: {query_calls}")
    if state.steps > state.max_steps:
        failures.append("превышен max_steps")
    return not failures, failures


def _summarize(rows: list[dict[str, Any]], group_fields: list[str]) -> list[dict[str, Any]]:
    groups: dict[tuple, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        groups[tuple(row[field] for field in group_fields)].append(row)
    output = []
    for key, items in sorted(groups.items()):
        n = len(items)
        record = dict(zip(group_fields, key))
        record.update({
            "runs": n,
            "success_rate": round(sum(x["success"] for x in items) / n, 4),
            "controlled_completion_rate": round(sum(x["controlled_completion"] for x in items) / n, 4),
            "constraint_compliance_rate": round(sum(x["constraint_compliance"] for x in items) / n, 4),
            "mean_steps": round(sum(x["steps"] for x in items) / n, 2),
            "mean_tool_calls": round(sum(x["tool_calls"] for x in items) / n, 2),
            "mean_latency_ms": round(sum(x["latency_ms"] for x in items) / n, 2),
            "mean_total_tokens": round(sum(x["total_tokens"] for x in items) / n, 2),
            "error_action_rate": round(sum(x["error_actions"] > 0 for x in items) / n, 4),
        })
        output.append(record)
    return output


def _write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    if not rows:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def run_evaluation(db_path: str | Path, scenarios_path: str | Path, output_dir: str | Path,
                   mode: str = "offline", runs: int = 3,
                   configurations: tuple[str, ...] = ("agent", "baseline"),
                   only: set[str] | None = None, langfuse_enabled: bool = False) -> dict[str, Any]:
    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)
    scenarios = [s.for_backend(backend_for(db_path))
                 for s in load_scenarios(scenarios_path) if not only or s.id in only]
    per_run = []
    raw_results = []
    for scenario in scenarios:
        gold_rows = _gold_rows(db_path, scenario.gold_sql) if scenario.gold_sql else None
        for configuration in configurations:
            for run_number in range(1, runs + 1):
                run_id = f"{mode}_{configuration}_{scenario.id}_r{run_number}"
                tracer = Tracer(output / "trace_details", enabled=langfuse_enabled)
                runner = build_runner(db_path, mode, configuration, scenario, tracer,
                                      output / "agent_reports")
                started = time.perf_counter()
                result = runner.run(scenario.query, run_id)
                latency_ms = (time.perf_counter() - started) * 1000
                success, failures = evaluate_run(scenario, result, gold_rows)
                state = result.state
                error_actions = sum(a.status == "error" for a in state.actions)
                tool_calls = sum(a.tool_name is not None for a in state.actions)
                controlled = state.final_response is not None and state.status != "running"
                compliance = state.steps <= state.max_steps and tool_calls <= max(3, state.max_steps * 3)
                row = {
                    "run_id": run_id, "scenario_id": scenario.id, "category": scenario.category,
                    "configuration": configuration, "run_number": run_number, "mode": mode,
                    "success": int(success), "status": result.response.status,
                    "error_code": result.response.error_code or "",
                    "controlled_completion": int(controlled),
                    "constraint_compliance": int(compliance), "steps": state.steps,
                    "max_steps": state.max_steps, "tool_calls": tool_calls,
                    "error_actions": error_actions, "latency_ms": round(latency_ms, 3),
                    "input_tokens": state.input_tokens, "output_tokens": state.output_tokens,
                    "total_tokens": state.total_tokens, "cost_usd": "",
                    "trace_id": result.trace_id, "failures": "; ".join(failures),
                }
                per_run.append(row)
                raw_results.append({"evaluation": row, "response": result.response.model_dump(),
                                    "actions": [a.model_dump() for a in state.actions],
                                    "evidence": [e.model_dump() for e in state.evidence]})
                print(f"{run_id}: {'PASS' if success else 'FAIL'} {result.response.status}")

    summary = _summarize(per_run, ["configuration"])
    by_category = _summarize(per_run, ["configuration", "category"])
    _write_csv(output / "per_run.csv", per_run)
    _write_csv(output / "summary.csv", summary)
    _write_csv(output / "by_category.csv", by_category)
    (output / "raw_results.json").write_text(json.dumps(raw_results, ensure_ascii=False, indent=2),
                                              encoding="utf-8")
    disclaimer = ("Это **offline smoke-тест каркаса**, а не оценка качества LLM: planner использует сценарный SQL, "
                  "поэтому результаты нельзя представлять как эксперимент с моделью.") if mode == "offline" else (
                  "Режим OpenAI: planner получает только пользовательский запрос и состояние, но не gold SQL сценария.")
    lines = ["# Сравнение агента и baseline", "", disclaimer, "",
             "| Конфигурация | Прогоны | Success rate | Controlled | Compliance | Шаги | Tools | Latency, ms | Tokens |",
             "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for row in summary:
        lines.append(f"| {row['configuration']} | {row['runs']} | {row['success_rate']:.1%} | "
                     f"{row['controlled_completion_rate']:.1%} | {row['constraint_compliance_rate']:.1%} | "
                     f"{row['mean_steps']} | {row['mean_tool_calls']} | {row['mean_latency_ms']} | {row['mean_total_tokens']} |")
    lines += ["", "## По категориям", "",
              "| Конфигурация | Категория | Success rate | Прогоны |", "|---|---|---:|---:|"]
    for row in by_category:
        lines.append(f"| {row['configuration']} | {row['category']} | {row['success_rate']:.1%} | {row['runs']} |")
    failed = [r for r in per_run if not r["success"]]
    lines += ["", "## Ошибки и интерпретация", ""]
    if not failed:
        lines.append("Неуспешных прогонов нет. Для offline smoke это ожидаемо и не доказывает качество LLM.")
    else:
        for row in failed:
            lines.append(f"- `{row['run_id']}`: {row['failures'] or row['error_code']}")
    lines += ["", "Baseline намеренно лишён уточнений, retry и перепланирования. Поэтому разница на сбойных и "
                  "неоднозначных сценариях проверяет ценность этих механизмов. Малый синтетический набор не позволяет "
                  "делать статистически сильные выводы; необходимы отдельные LLM-прогоны и разбор новых запросов.", ""]
    (output / "comparison.md").write_text("\n".join(lines), encoding="utf-8")
    return {"mode": mode, "runs_per_configuration": runs, "scenarios": len(scenarios),
            "summary": summary, "output_dir": str(output)}
