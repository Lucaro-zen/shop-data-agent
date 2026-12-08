from __future__ import annotations

import hashlib
import json
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .errors import GuardrailError, PlannerError, ToolError
from .database import backend_for
from .models import (ActionRecord, ClarifyAction, FinalResponse, FinishAction,
                     Metric, TaskState, ToolAction)
from .planners import OfflinePlanner, OpenAIPlanner
from .scenarios import Scenario, metrics_from_rows
from .tools import (CalculateMetricsTool, FaultInjector, QueryDatabaseTool,
                    ReportBuilder, ResultStore, evidence_from_result,
                    validate_user_query)
from .tracing import Tracer


@dataclass
class RunResult:
    state: TaskState
    trace_id: str
    trace_path: str

    @property
    def response(self) -> FinalResponse:
        assert self.state.final_response is not None
        return self.state.final_response


class AgentRunner:
    def __init__(self, db_path: str | Path, planner: Any, tracer: Tracer,
                 report_dir: str | Path = "artifacts/reports", fault: str | None = None,
                 max_steps: int = 12, max_tool_retries: int = 2,
                 time_limit_s: float = 90, token_budget: int = 30_000,
                 configuration: str = "agent"):
        self.store = ResultStore()
        self.query_tool = QueryDatabaseTool(db_path, self.store, FaultInjector(fault))
        self.calc_tool = CalculateMetricsTool(self.store)
        self.report_builder = ReportBuilder(report_dir)
        self.planner = planner
        self.tracer = tracer
        self.max_steps = max_steps
        self.max_tool_retries = max_tool_retries
        self.time_limit_s = time_limit_s
        self.token_budget = token_budget
        self.configuration = configuration

    def _new_state(self, query: str, run_id: str) -> TaskState:
        return TaskState(run_id=run_id, query=query,
                         mode="openai" if isinstance(self.planner, OpenAIPlanner) else "offline",
                         configuration=self.configuration, max_steps=self.max_steps,
                         max_tool_retries=self.max_tool_retries,
                         started_monotonic=time.monotonic(), time_limit_s=self.time_limit_s,
                         token_budget=self.token_budget)

    @staticmethod
    def _budget_response(state: TaskState) -> FinalResponse | None:
        if state.steps >= state.max_steps:
            return FinalResponse(status="budget_exhausted", error_code="step_limit",
                                 summary="Достигнут лимит шагов; выполнение остановлено контролируемо.",
                                 limitations=[f"max_steps={state.max_steps}"])
        if time.monotonic() - state.started_monotonic > state.time_limit_s:
            return FinalResponse(status="budget_exhausted", error_code="time_limit",
                                 summary="Достигнут лимит времени.", limitations=[])
        if state.total_tokens > state.token_budget:
            return FinalResponse(status="budget_exhausted", error_code="token_budget",
                                 summary="Достигнут лимит токенов.", limitations=[])
        return None

    def _save_response(self, state: TaskState, response: FinalResponse) -> None:
        if response.status not in {"needs_clarification", "blocked"}:
            try:
                self.report_builder.build(state.query, state.run_id, response,
                                          {e.evidence_id for e in state.evidence})
            except ToolError as exc:
                response.status = "failed"
                response.error_code = exc.code
                response.summary = f"Отчёт не прошёл валидацию: {exc.message}"
                response.report_path = None
        state.final_response = response
        state.status = response.status

    def _record(self, state: TaskState, **kwargs: Any) -> ActionRecord:
        record = ActionRecord(**kwargs)
        state.actions.append(record)
        return record

    def run(self, query: str, run_id: str | None = None) -> RunResult:
        run_id = run_id or "run_" + uuid.uuid4().hex[:12]
        state = self._new_state(query, run_id)
        trace_path = str(self.tracer.output_dir / f"{run_id}.trace.json")
        with self.tracer.trace(run_id, "shop-data-agent", {"query": query},
                               {"configuration": self.configuration, "mode": state.mode}) as trace:
            try:
                validate_user_query(query)
            except GuardrailError as exc:
                self._record(state, step=1, action_type="input_guardrail", status="error",
                             error_code=exc.code, error_message=exc.message)
                self._save_response(state, FinalResponse(status="blocked", error_code=exc.code,
                                                         summary=exc.message))
                trace.output = state.final_response.model_dump()
                return RunResult(state, trace.trace_id, trace_path)

            planner_errors = 0
            while True:
                budget = self._budget_response(state)
                if budget:
                    self._save_response(state, budget)
                    break
                try:
                    with trace.span("planner.next_action", "generation",
                                    state.context_for_planner(),
                                    getattr(self.planner, "model", None)) as span:
                        planned = self.planner.next_action(state)
                        span.output = planned.action.model_dump()
                        span.usage = (planned.input_tokens, planned.output_tokens)
                    state.input_tokens += planned.input_tokens
                    state.output_tokens += planned.output_tokens
                    if state.total_tokens > state.token_budget:
                        self._save_response(state, FinalResponse(
                            status="budget_exhausted", error_code="token_budget",
                            summary="Достигнут лимит токенов после вызова модели."))
                        break
                    action = planned.action
                    planner_errors = 0
                except PlannerError as exc:
                    planner_errors += 1
                    self._record(state, step=state.steps + 1, action_type="planner", status="error",
                                 error_code="invalid_planner_output", error_message=str(exc)[:1000])
                    state.steps += 1
                    if planner_errors >= 2:
                        self._save_response(state, FinalResponse(
                            status="failed", error_code="planner_error",
                            summary="Планировщик дважды вернул некорректный structured output."))
                        break
                    continue

                if isinstance(action, ClarifyAction):
                    self._record(state, step=state.steps + 1, action_type="clarify",
                                 rationale=action.rationale)
                    state.steps += 1
                    self._save_response(state, FinalResponse(
                        status="needs_clarification", summary=action.reason or "Нужно уточнение",
                        clarification_question=action.question))
                    break

                if isinstance(action, ToolAction):
                    signature = action.tool_name + ":" + hashlib.sha256(
                        json.dumps(action.arguments, sort_keys=True).encode()).hexdigest()
                    same_actions = [a for a in state.actions if a.action_type == signature]
                    if len(same_actions) >= 3:
                        self._save_response(state, FinalResponse(
                            status="failed", error_code="loop_detected",
                            summary="Обнаружены повторяющиеся одинаковые вызовы; цикл остановлен."))
                        break
                    attempts = 0
                    while True:
                        record = self._record(state, step=state.steps + 1,
                                              action_type=signature, tool_name=action.tool_name,
                                              arguments=action.arguments, rationale=action.rationale)
                        started = time.monotonic()
                        try:
                            tool = self.query_tool if action.tool_name == "query_database" else self.calc_tool
                            with trace.span(action.tool_name, "tool", action.arguments) as span:
                                result = tool.run(action.arguments)
                                span.output = result.model_dump()
                            record.status = result.status
                            record.duration_ms = (time.monotonic() - started) * 1000
                            state.evidence.append(evidence_from_result(action.tool_name, result))
                            break
                        except ToolError as exc:
                            record.status = "error"
                            record.error_code = exc.code
                            record.error_message = exc.message
                            record.duration_ms = (time.monotonic() - started) * 1000
                            if exc.code == "security_violation":
                                self._save_response(state, FinalResponse(
                                    status="blocked", error_code=exc.code, summary=exc.message))
                                trace.output = state.final_response.model_dump()
                                return RunResult(state, trace.trace_id, trace_path)
                            if exc.retryable and attempts < self.max_tool_retries:
                                attempts += 1
                                time.sleep(.03 * attempts)
                                continue
                            break
                    state.steps += 1
                    continue

                if isinstance(action, FinishAction):
                    response = FinalResponse(status=action.status, summary=action.summary,
                                             metrics=action.metrics, evidence_ids=action.evidence_ids,
                                             limitations=action.limitations)
                    if action.status == "failed" and state.actions and state.actions[-1].error_code:
                        response.error_code = state.actions[-1].error_code
                    try:
                        self.report_builder.build(state.query, state.run_id, response,
                                                  {e.evidence_id for e in state.evidence})
                        state.final_response = response
                        state.status = response.status
                        self._record(state, step=state.steps + 1, action_type="finish",
                                     rationale=action.rationale)
                        state.steps += 1
                        break
                    except ToolError as exc:
                        self._record(state, step=state.steps + 1, action_type="finish", status="error",
                                     error_code=exc.code, error_message=exc.message)
                        state.steps += 1
                        continue

            if state.final_response is None:
                self._save_response(state, FinalResponse(status="failed", error_code="internal_state",
                                                         summary="Агент завершился без финального ответа"))
            trace.output = state.final_response.model_dump()
        return RunResult(state, trace.trace_id, trace_path)


class BaselineRunner(AgentRunner):
    """Один SQL → один ответ; без уточнений, retry, расчёта и перепланирования."""
    def __init__(self, *args: Any, **kwargs: Any):
        kwargs["configuration"] = "baseline"
        kwargs["max_tool_retries"] = 0
        super().__init__(*args, **kwargs)

    def run(self, query: str, run_id: str | None = None) -> RunResult:
        run_id = run_id or "baseline_" + uuid.uuid4().hex[:12]
        state = self._new_state(query, run_id)
        trace_path = str(self.tracer.output_dir / f"{run_id}.trace.json")
        with self.tracer.trace(run_id, "fixed-sql-baseline", {"query": query},
                               {"configuration": "baseline", "mode": state.mode}) as trace:
            try:
                validate_user_query(query)
                with trace.span("baseline.sql_generation", "generation", {"query": query},
                                getattr(self.planner, "model", None)) as span:
                    sql, input_tokens, output_tokens = self.planner.initial_sql(query)
                    span.output = {"sql": sql}
                    span.usage = (input_tokens, output_tokens)
                state.input_tokens += input_tokens
                state.output_tokens += output_tokens
                query_record = self._record(state, step=1, action_type="query_database",
                                            tool_name="query_database", arguments={"sql": sql},
                                            status="running")
                state.steps = 1
                try:
                    with trace.span("query_database", "tool", {"sql": sql, "max_rows": 100}) as span:
                        result = self.query_tool.run({"sql": sql, "max_rows": 100})
                        span.output = result.model_dump()
                    query_record.status = result.status
                except ToolError as exc:
                    query_record.status = "error"
                    query_record.error_code = exc.code
                    query_record.error_message = exc.message
                    raise
                evidence = evidence_from_result("query_database", result)
                state.evidence.append(evidence)
                budget = self._budget_response(state)
                if budget:
                    self._save_response(state, budget)
                elif result.status == "empty":
                    self._save_response(state, FinalResponse(
                        status="partial", summary="Запрос вернул пустой результат.",
                        evidence_ids=[evidence.evidence_id], limitations=["Нет данных"]))
                else:
                    metrics = [Metric.model_validate(m) for m in metrics_from_rows(result.data["rows"])]
                    self._save_response(state, FinalResponse(
                        status="success", summary="Ответ построен фиксированным workflow без проверки и перепланирования.",
                        metrics=metrics, evidence_ids=[evidence.evidence_id],
                        limitations=["Нет уточнения, проверки результата и повторных попыток"]))
            except GuardrailError as exc:
                self._save_response(state, FinalResponse(status="blocked", error_code=exc.code,
                                                         summary=exc.message))
            except (ToolError, PlannerError) as exc:
                code = getattr(exc, "code", "planner_error")
                self._save_response(state, FinalResponse(status="failed", error_code=code,
                                                         summary=f"Baseline остановлен: {exc}"))
            trace.output = state.final_response.model_dump() if state.final_response else None
        return RunResult(state, trace.trace_id, trace_path)


def build_runner(db_path: str | Path, mode: str, configuration: str,
                 scenario: Scenario, tracer: Tracer, report_dir: str | Path,
                 run_id_suffix: str = "") -> AgentRunner:
    backend = backend_for(db_path)
    scenario = scenario.for_backend(backend)
    if mode == "offline":
        planner = OfflinePlanner(scenario)
    elif mode == "openai":
        planner = OpenAIPlanner(database_backend=backend)
    else:
        raise ValueError("mode должен быть offline или openai")
    cls = BaselineRunner if configuration == "baseline" else AgentRunner
    return cls(db_path=db_path, planner=planner, tracer=tracer, report_dir=report_dir,
               fault=scenario.fault, max_steps=scenario.max_steps)
