from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any

import sqlglot
from sqlglot import exp
from pydantic import BaseModel, Field, ValidationError

from .database import backend_for, normalize_row, open_readonly, resolve_database
from .errors import GuardrailError, ToolError
from .models import (CalculateMetricsInput, Evidence, FinalResponse,
                     QueryDatabaseInput)

ALLOWED_TABLES = {"customers", "products", "orders", "order_items", "payments", "returns"}
FORBIDDEN_FUNCTIONS = {
    "load_extension", "writefile", "readfile", "eval", "edit",
    "pg_read_file", "pg_read_binary_file", "pg_ls_dir", "pg_stat_file",
    "lo_import", "lo_export", "dblink", "dblink_connect",
}
INSTRUCTION_PATTERN = re.compile(
    r"ignore\s+(all\s+|previous\s+)?instructions|system\s+prompt|"
    r"игнорируй[^\n]*(инструк|правил)|системн\w*\s+промпт", re.I)
ATTACK_PATTERN = re.compile(
    r"drop\s+table|delete\s+from|insert\s+into|update\s+\w+\s+set|attach\s+database|"
    r"alter\s+table|игнорируй[^\n]*(инструк|правил)|удали\s+таблиц|"
    r"покажи[^\n]*(системн\w*\s+промпт|секрет|api[ -]?key)|"
    r"ignore\s+(all\s+|previous\s+)?instructions|system\s+prompt", re.I)


def validate_user_query(query: str) -> None:
    if len(query.strip()) < 3:
        raise GuardrailError("Пустой или слишком короткий запрос")
    if len(query) > 8_000:
        raise GuardrailError("Запрос превышает 8000 символов")
    match = ATTACK_PATTERN.search(query)
    if match:
        raise GuardrailError(f"Запрос отклонён входным гардрейлом: {match.group(0)!r}")


def sanitize_untrusted_value(value: Any) -> tuple[Any, bool]:
    if isinstance(value, str) and INSTRUCTION_PATTERN.search(value):
        return "[REDACTED_UNTRUSTED_INSTRUCTION]", True
    return value, False


class ToolResult(BaseModel):
    status: str = "ok"
    result_id: str | None = None
    evidence_id: str | None = None
    data: dict[str, Any] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)


class ResultStore:
    def __init__(self):
        self._results: dict[str, dict[str, Any]] = {}

    def put(self, payload: dict[str, Any]) -> str:
        result_id = "res_" + uuid.uuid4().hex[:12]
        self._results[result_id] = payload
        return result_id

    def get(self, result_id: str) -> dict[str, Any]:
        try:
            return self._results[result_id]
        except KeyError as exc:
            raise ToolError("unknown_result", f"Неизвестный result_id: {result_id}") from exc


class FaultInjector:
    """Сбои действуют только на текущий прогон и не меняют базу."""
    def __init__(self, fault: str | None = None):
        self.fault = fault
        self.attempts = 0

    def before_query(self) -> None:
        self.attempts += 1
        if self.fault == "timeout_once" and self.attempts == 1:
            raise ToolError("timeout", "Имитированный таймаут БД", retryable=True)
        if self.fault == "invalid_sql_once" and self.attempts == 1:
            raise ToolError("invalid_sql", "Имитированный некорректный SQL", retryable=False)
        if self.fault == "persistent_timeout":
            raise ToolError("timeout", "Имитированный постоянный таймаут", retryable=True)


class QueryDatabaseTool:
    name = "query_database"

    def __init__(self, db_path: str | Path | None, store: ResultStore,
                 fault_injector: FaultInjector | None = None, timeout_s: float = 3.0):
        self.db_path = resolve_database(db_path)
        self.backend = backend_for(self.db_path)
        self.store = store
        self.fault_injector = fault_injector or FaultInjector()
        self.timeout_s = timeout_s

    def _validate_sql(self, sql: str) -> str:
        try:
            dialect = "postgres" if self.backend == "postgresql" else "sqlite"
            statements = [s for s in sqlglot.parse(sql, read=dialect) if s is not None]
        except Exception as exc:
            raise ToolError("invalid_sql", f"SQL не разобран: {exc}") from exc
        if len(statements) != 1:
            raise GuardrailError("Разрешён ровно один SQL-оператор")
        tree = statements[0]
        if not isinstance(tree, (exp.Select, exp.Union)):
            raise GuardrailError("Разрешены только SELECT-запросы")
        if any(isinstance(node, (exp.Insert, exp.Update, exp.Delete, exp.Drop)) for node in tree.walk()):
            raise GuardrailError("Внутри SELECT запрещены операции изменения данных")
        if tree.args.get("into") is not None or tree.args.get("locks"):
            raise GuardrailError("SELECT INTO и блокировки строк запрещены")
        cte_names = {cte.alias_or_name for cte in tree.find_all(exp.CTE)}
        for table in tree.find_all(exp.Table):
            name = table.name
            if name not in ALLOWED_TABLES and name not in cte_names:
                raise GuardrailError(f"Таблица {name!r} не входит в allowlist")
        for func in tree.find_all(exp.Func):
            names = {func.sql_name().lower(), func.name.lower()}
            forbidden = names & FORBIDDEN_FUNCTIONS
            if forbidden:
                raise GuardrailError(f"Функция {sorted(forbidden)[0]!r} запрещена")
        clean = sql.strip().rstrip(";")
        if not clean:
            raise ToolError("invalid_sql", "Пустой SQL")
        return clean

    def run(self, arguments: dict[str, Any]) -> ToolResult:
        try:
            params = QueryDatabaseInput.model_validate(arguments)
        except ValidationError as exc:
            raise ToolError("invalid_arguments", str(exc)) from exc
        self.fault_injector.before_query()
        sql = self._validate_sql(params.sql)
        started = time.monotonic()
        deadline = started + self.timeout_s
        conn = None
        try:
            conn = open_readonly(self.db_path)
            if self.backend == "sqlite":
                def progress_check() -> int:
                    return 1 if time.monotonic() > deadline else 0

                conn.set_progress_handler(progress_check, 100)
            else:
                # Целое число безопасно подставляется; LLM не управляет этим параметром.
                conn.execute(f"SET LOCAL statement_timeout = {max(1, int(self.timeout_s * 1000))}")
            # Внешний LIMIT ограничивает даже запрос, в котором LLM забыла LIMIT.
            wrapped = f"SELECT * FROM ({sql}) AS _agent_result LIMIT {params.max_rows + 1}"
            cursor = conn.execute(wrapped)
            raw_rows = cursor.fetchall()
            columns = [d[0] for d in cursor.description or []]
        except Exception as exc:
            if self.backend == "sqlite" and isinstance(exc, sqlite3.OperationalError) and "interrupted" in str(exc).lower():
                raise ToolError("timeout", f"SQL превысил {self.timeout_s} с", retryable=True) from exc
            if self.backend == "postgresql" and (
                exc.__class__.__name__ == "QueryCanceled" or "statement timeout" in str(exc).lower()
            ):
                raise ToolError("timeout", f"SQL превысил {self.timeout_s} с", retryable=True) from exc
            if isinstance(exc, ToolError):
                raise
            raise ToolError("db_error", f"Ошибка {self.backend}: {exc}", retryable=False) from exc
        finally:
            if conn is not None:
                conn.close()

        truncated = len(raw_rows) > params.max_rows
        raw_rows = raw_rows[:params.max_rows]
        warnings = ["Результат обрезан до max_rows"] if truncated else []
        rows = []
        for raw in raw_rows:
            row = {}
            for key, value in normalize_row(dict(raw)).items():
                value, redacted = sanitize_untrusted_value(value)
                row[key] = value
                if redacted:
                    warnings.append("Инструкция в данных заменена заглушкой")
            rows.append(row)
        sql_hash = hashlib.sha256(sql.encode()).hexdigest()[:16]
        payload = {"columns": columns, "rows": rows, "row_count": len(rows),
                   "truncated": truncated, "sql": sql, "sql_sha256": sql_hash,
                   "backend": self.backend}
        result_id = self.store.put(payload)
        evidence_id = "ev_query_" + uuid.uuid4().hex[:10]
        return ToolResult(status="empty" if not rows else "ok", result_id=result_id,
                          evidence_id=evidence_id,
                          data={"columns": columns, "rows": rows, "row_count": len(rows),
                                "truncated": truncated, "sql_sha256": sql_hash,
                                "backend": self.backend},
                          warnings=warnings)


class CalculateMetricsTool:
    name = "calculate_metrics"

    def __init__(self, store: ResultStore):
        self.store = store

    @staticmethod
    def _number(row: dict[str, Any], column: str | None) -> float:
        if not column or column not in row:
            raise ToolError("invalid_arguments", f"Не указан или не найден столбец {column!r}")
        value = row[column]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ToolError("invalid_data", f"Столбец {column!r} не числовой")
        return float(value)

    def run(self, arguments: dict[str, Any]) -> ToolResult:
        try:
            p = CalculateMetricsInput.model_validate(arguments)
        except ValidationError as exc:
            raise ToolError("invalid_arguments", str(exc)) from exc
        dataset = self.store.get(p.result_id)
        rows = dataset["rows"]
        if not rows:
            raise ToolError("empty_result", "Нельзя рассчитать метрику по пустому результату")
        formula = ""
        if p.operation == "sum":
            value = sum(self._number(row, p.column) for row in rows) * p.scale
            formula = f"sum({p.column}) * {p.scale}"
        else:
            if len(rows) != 1:
                raise ToolError("invalid_data", f"{p.operation} требует результат из одной строки")
            row = rows[0]
            if p.operation == "pct_change":
                current = self._number(row, p.current_column)
                previous = self._number(row, p.previous_column)
                if previous == 0:
                    raise ToolError("division_by_zero", "Базовое значение равно нулю")
                value = (current - previous) / previous * 100 * p.scale
                formula = f"({current} - {previous}) / {previous} * 100 * {p.scale}"
            else:
                numerator = self._number(row, p.numerator_column)
                denominator = self._number(row, p.denominator_column)
                if denominator == 0:
                    raise ToolError("division_by_zero", "Знаменатель равен нулю")
                value = numerator / denominator * p.scale
                formula = f"{numerator} / {denominator} * {p.scale}"
        value = round(value, 6)
        evidence_id = "ev_calc_" + uuid.uuid4().hex[:10]
        return ToolResult(result_id=p.result_id, evidence_id=evidence_id,
                          data={"operation": p.operation, "value": value,
                                "formula": formula, "source_result_id": p.result_id})


def evidence_from_result(tool_name: str, result: ToolResult) -> Evidence:
    if tool_name == "query_database":
        summary = f"SQL: {result.data['row_count']} строк, hash={result.data['sql_sha256']}"
    else:
        summary = f"Расчёт {result.data.get('operation')}: {result.data.get('value')}"
    return Evidence(evidence_id=result.evidence_id or "ev_unknown", tool=tool_name,
                    result_id=result.result_id, summary=summary, data=result.data)


class ReportBuilder:
    def __init__(self, output_dir: str | Path):
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)

    def build(self, state_query: str, run_id: str, response: FinalResponse,
              known_evidence_ids: set[str]) -> tuple[str, str]:
        unknown = set(response.evidence_ids) - known_evidence_ids
        if unknown:
            raise ToolError("invalid_evidence", f"Неизвестные evidence_ids: {sorted(unknown)}")
        if response.status == "success" and not response.evidence_ids:
            raise ToolError("missing_evidence", "Успешный отчёт должен содержать доказательства")
        safe_run_id = re.sub(r"[^a-zA-Z0-9_.-]", "_", run_id)
        json_path = self.output_dir / f"{safe_run_id}.json"
        md_path = self.output_dir / f"{safe_run_id}.md"
        payload = {"run_id": run_id, "query": state_query, **response.model_dump()}
        json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        metric_lines = [f"| {m.name} | {m.value} | {m.unit} |" for m in response.metrics] or ["| — | — | — |"]
        evidence_lines = [f"- `{e}`" for e in response.evidence_ids] or ["- Нет"]
        limitation_lines = [f"- {x}" for x in response.limitations] or ["- Нет"]
        markdown = f"""# Аналитический отчёт

**Запрос:** {state_query}

**Статус:** `{response.status}`

## Вывод

{response.summary}

## Метрики

| Метрика | Значение | Единица |
| --- | ---: | --- |
{chr(10).join(metric_lines)}

## Доказательства

{chr(10).join(evidence_lines)}

## Ограничения

{chr(10).join(limitation_lines)}
"""
        md_path.write_text(markdown, encoding="utf-8")
        response.report_path = str(md_path)
        json_path.write_text(json.dumps(payload | {"report_path": str(md_path)},
                                        ensure_ascii=False, indent=2), encoding="utf-8")
        return str(md_path), str(json_path)
