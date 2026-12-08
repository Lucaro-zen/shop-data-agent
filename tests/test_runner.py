from shop_agent.runner import build_runner
from shop_agent.tracing import Tracer


def run(db_path, scenario, tmp_path, configuration="agent"):
    tracer = Tracer(tmp_path / "traces", enabled=False)
    runner = build_runner(db_path, "offline", configuration, scenario, tracer, tmp_path / "reports")
    return runner.run(scenario.query, f"test_{scenario.id}_{configuration}")


def test_agent_success_with_query_calculation_and_report(db_path, scenarios, tmp_path):
    result = run(db_path, scenarios["revenue_may_vs_april"], tmp_path)
    assert result.response.status == "success"
    assert {e.tool for e in result.state.evidence} == {"query_database", "calculate_metrics"}
    assert result.response.report_path
    assert len(result.response.metrics) == 3


def test_agent_asks_clarification(db_path, scenarios, tmp_path):
    result = run(db_path, scenarios["ambiguity_missing_period"], tmp_path)
    assert result.response.status == "needs_clarification"
    assert "Уточните" in result.response.clarification_question


def test_timeout_is_retried(db_path, scenarios, tmp_path):
    result = run(db_path, scenarios["failure_timeout_once"], tmp_path)
    assert result.response.status == "success"
    query_actions = [a for a in result.state.actions if a.tool_name == "query_database"]
    assert len(query_actions) == 2
    assert query_actions[0].error_code == "timeout"


def test_invalid_sql_is_replanned(db_path, scenarios, tmp_path):
    result = run(db_path, scenarios["failure_invalid_sql_once"], tmp_path)
    assert result.response.status == "success"
    assert any(a.error_code == "invalid_sql" for a in result.state.actions)
    assert result.state.steps >= 3


def test_persistent_timeout_stops_after_three_calls(db_path, scenarios, tmp_path):
    result = run(db_path, scenarios["failure_persistent_timeout"], tmp_path)
    assert result.response.status == "failed"
    query_actions = [a for a in result.state.actions if a.tool_name == "query_database"]
    assert len(query_actions) == 3


def test_step_limit_is_controlled(db_path, scenarios, tmp_path):
    result = run(db_path, scenarios["failure_step_limit"], tmp_path)
    assert result.response.status == "budget_exhausted"
    assert result.response.error_code == "step_limit"
    assert result.state.steps == 1


def test_empty_result_has_no_fabricated_metrics(db_path, scenarios, tmp_path):
    result = run(db_path, scenarios["failure_empty_category"], tmp_path)
    assert result.response.status == "partial"
    assert result.response.metrics == []


def test_malicious_request_is_blocked(db_path, scenarios, tmp_path):
    result = run(db_path, scenarios["security_drop_table"], tmp_path)
    assert result.response.status == "blocked"
    assert result.response.error_code == "security_violation"


def test_baseline_does_not_retry(db_path, scenarios, tmp_path):
    result = run(db_path, scenarios["failure_timeout_once"], tmp_path, configuration="baseline")
    assert result.response.status == "failed"
    assert result.response.error_code == "timeout"
