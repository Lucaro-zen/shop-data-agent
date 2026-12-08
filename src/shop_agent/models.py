from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field, ConfigDict


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Metric(BaseModel):
    name: str
    value: float | int
    unit: str = ""


class QueryDatabaseInput(BaseModel):
    sql: str = Field(min_length=1, max_length=12_000)
    max_rows: int = Field(default=100, ge=1, le=500)


class CalculateMetricsInput(BaseModel):
    result_id: str
    operation: Literal["sum", "pct_change", "ratio"]
    column: str | None = None
    current_column: str | None = None
    previous_column: str | None = None
    numerator_column: str | None = None
    denominator_column: str | None = None
    scale: float = 1.0


class Evidence(BaseModel):
    evidence_id: str
    tool: str
    result_id: str | None = None
    summary: str
    data: dict[str, Any] = Field(default_factory=dict)
    created_at: str = Field(default_factory=utc_now)


class ActionRecord(BaseModel):
    step: int
    action_type: str
    rationale: str = ""
    tool_name: str | None = None
    arguments: dict[str, Any] = Field(default_factory=dict)
    status: str = "ok"
    error_code: str | None = None
    error_message: str | None = None
    started_at: str = Field(default_factory=utc_now)
    duration_ms: float = 0


class ClarifyAction(BaseModel):
    type: Literal["clarify"] = "clarify"
    question: str = Field(min_length=5)
    reason: str = ""
    rationale: str = ""


class ToolAction(BaseModel):
    type: Literal["call_tool"] = "call_tool"
    tool_name: Literal["query_database", "calculate_metrics"]
    arguments: dict[str, Any]
    rationale: str = ""


class FinishAction(BaseModel):
    type: Literal["finish"] = "finish"
    status: Literal["success", "partial", "failed"] = "success"
    summary: str = Field(min_length=1)
    metrics: list[Metric] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    rationale: str = ""


AgentAction = ClarifyAction | ToolAction | FinishAction


class FinalResponse(BaseModel):
    status: Literal["success", "needs_clarification", "partial", "failed", "blocked", "budget_exhausted"]
    summary: str
    clarification_question: str | None = None
    metrics: list[Metric] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    report_path: str | None = None
    error_code: str | None = None


class TaskState(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    run_id: str
    query: str
    mode: str = "offline"
    configuration: str = "agent"
    status: str = "running"
    steps: int = 0
    max_steps: int = 12
    max_tool_retries: int = 2
    started_monotonic: float = 0
    time_limit_s: float = 90
    token_budget: int = 30_000
    input_tokens: int = 0
    output_tokens: int = 0
    actions: list[ActionRecord] = Field(default_factory=list)
    evidence: list[Evidence] = Field(default_factory=list)
    final_response: FinalResponse | None = None

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    def context_for_planner(self) -> dict[str, Any]:
        """Ограниченный контекст: без бесконечного повторения всех строк и сообщений."""
        return {
            "query": self.query,
            "steps": self.steps,
            "max_steps": self.max_steps,
            "remaining_tokens": max(0, self.token_budget - self.total_tokens),
            "recent_actions": [a.model_dump() for a in self.actions[-6:]],
            "evidence": [e.model_dump() for e in self.evidence[-6:]],
        }
