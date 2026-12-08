from types import SimpleNamespace

from shop_agent.models import ClarifyAction, TaskState
from shop_agent.planners import OpenAIPlanner


def make_planner(mode: str, content: str):
    completions = SimpleNamespace()

    def create(**kwargs):
        completions.kwargs = kwargs
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
            usage=SimpleNamespace(prompt_tokens=12, completion_tokens=3),
        )

    planner = OpenAIPlanner.__new__(OpenAIPlanner)
    planner.model = "test-model"
    planner.response_format_mode = mode
    planner.client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create))
    )
    return planner, completions


def test_next_action_uses_lmstudio_json_schema():
    planner, completions = make_planner(
        "json_schema", '{"type":"clarify","question":"Какой период нужен?"}'
    )
    result = planner.next_action(TaskState(run_id="test", query="Выручка?"))
    request_format = completions.kwargs["response_format"]
    assert request_format["type"] == "json_schema"
    assert request_format["json_schema"]["name"] == "agent_action"
    assert "$defs" not in request_format["json_schema"]["schema"]
    argument_properties = request_format["json_schema"]["schema"]["properties"]["arguments"]["properties"]
    assert {"sql", "result_id", "operation"} <= argument_properties.keys()
    assert isinstance(result.action, ClarifyAction)
    assert (result.input_tokens, result.output_tokens) == (12, 3)


def test_initial_sql_has_its_own_schema():
    planner, completions = make_planner("json_schema", '{"sql":"SELECT 1"}')
    sql, input_tokens, output_tokens = planner.initial_sql("test")
    request_format = completions.kwargs["response_format"]
    assert request_format["json_schema"]["name"] == "baseline_sql"
    assert request_format["json_schema"]["schema"]["required"] == ["sql"]
    assert sql == "SELECT 1"
    assert (input_tokens, output_tokens) == (12, 3)


def test_none_omits_response_format_but_keeps_pydantic_validation():
    planner, completions = make_planner(
        "none", '{"type":"clarify","question":"Какой период нужен?"}'
    )
    result = planner.next_action(TaskState(run_id="test", query="Выручка?"))
    assert "response_format" not in completions.kwargs
    assert isinstance(result.action, ClarifyAction)
