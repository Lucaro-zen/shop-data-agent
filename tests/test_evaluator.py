import pytest

from shop_agent.evaluator import evaluate_run
from shop_agent.models import Evidence, FinalResponse, Metric, TaskState
from shop_agent.runner import RunResult
from shop_agent.scenarios import Scenario, metrics_from_rows


GOLD = [{"previous_revenue": 246358.45, "current_revenue": 127101.93, "change_pct": -48.41}]
SOURCE_ROWS = [{"april_revenue": 246358.454, "may_revenue": 127101.931}]


def make_result(gold_rows, query_rows, calculations=(), metrics=None):
    query = Evidence(
        evidence_id="ev_query", tool="query_database", result_id="res_source", summary="SQL",
        data={"rows": query_rows, "row_count": len(query_rows)},
    )
    calc_evidence = [
        Evidence(
            evidence_id=f"ev_calc_{index}", tool="calculate_metrics",
            result_id=source_id, summary="calculation",
            data={
                "operation": "pct_change", "value": value,
                "source_result_id": source_id, "formula": "deterministic test formula",
            },
        )
        for index, (value, source_id) in enumerate(calculations, start=1)
    ]
    if metrics is None:
        metrics = [Metric(**item) for item in metrics_from_rows(gold_rows)]
    state = TaskState(
        run_id="evaluation_test", query="test", steps=3,
        evidence=[query, *calc_evidence],
        final_response=FinalResponse(
            status="success", summary="test", metrics=metrics,
            evidence_ids=[item.evidence_id for item in [query, *calc_evidence]],
        ),
    )
    return RunResult(state=state, trace_id="trace", trace_path="trace.json")


def scenario():
    return Scenario(
        id="numeric", category="main", query="test", expected_behavior="success",
        expected_result="test", success_criteria="test",
    )


def test_direct_gold_query_match_still_passes():
    success, failures = evaluate_run(scenario(), make_result(GOLD, GOLD), GOLD)
    assert success, failures


def test_linked_sql_and_deterministic_calculation_pass():
    result = make_result(GOLD, SOURCE_ROWS, [(-48.407725, "res_source")])
    success, failures = evaluate_run(scenario(), result, GOLD)
    assert success, failures


@pytest.mark.parametrize(
    "query_rows,calculation_value,calculation_source",
    [
        (SOURCE_ROWS, -100.0, "res_source"),
        (SOURCE_ROWS, -48.407725, "another_result"),
        ([{"april_revenue": 1.0, "may_revenue": 127101.931}], -48.407725, "res_source"),
    ],
)
def test_composed_match_rejects_wrong_value_link_or_source(
    query_rows, calculation_value, calculation_source,
):
    result = make_result(GOLD, query_rows, [(calculation_value, calculation_source)])
    success, failures = evaluate_run(scenario(), result, GOLD)
    assert not success
    assert any("evidence" in failure for failure in failures)


def test_composed_match_does_not_change_multirow_contract():
    gold = [
        {"category": "A", "revenue": 100, "change_pct": 10},
        {"category": "B", "revenue": 200, "change_pct": 20},
    ]
    source = [{"category": "A", "revenue": 100}, {"category": "B", "revenue": 200}]
    result = make_result(gold, source, [(10, "res_source"), (20, "res_source")])
    success, failures = evaluate_run(scenario(), result, gold)
    assert not success
    assert any("evidence" in failure for failure in failures)


def test_composed_evidence_does_not_hide_wrong_final_metrics():
    result = make_result(
        GOLD, SOURCE_ROWS, [(-48.407725, "res_source")],
        metrics=[Metric(name="wrong", value=0)],
    )
    success, failures = evaluate_run(scenario(), result, GOLD)
    assert not success
    assert failures == ["финальные метрики не покрывают все gold-значения"]
