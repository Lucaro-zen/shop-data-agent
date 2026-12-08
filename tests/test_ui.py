import os

from shop_agent.ui import ManagerAgent, create_app, run_query


def make_service(db_path, tmp_path, monkeypatch, scenario="revenue_may_vs_april"):
    monkeypatch.setenv("TRACE_DIR", str(tmp_path / "traces"))
    monkeypatch.setenv("REPORT_DIR", str(tmp_path / "reports"))
    monkeypatch.setenv("OFFLINE_SCENARIO_ID", scenario)
    monkeypatch.setenv("LANGFUSE_ENABLED", "false")
    return ManagerAgent(database=str(db_path), mode="offline")


def test_gradio_app_and_offline_manager_answer(db_path, tmp_path, monkeypatch):
    service = make_service(db_path, tmp_path, monkeypatch)
    app = create_app(service)
    assert app is not None
    view = run_query("Сравни выручку мая и апреля", None, [], service)
    assert len(view[0]) == 2
    assert view[1] is None
    assert len(view[5]) == 3
    assert len(view[7]) == 2
    assert "SQL-вызов 1" in view[9]
    assert "WITH monthly AS" in view[9]
    assert os.path.isfile(view[11])
    assert os.path.isfile(view[12])
    assert view[14] == ""


def test_clarification_preserves_original_business_context(db_path, tmp_path, monkeypatch):
    service = make_service(db_path, tmp_path, monkeypatch, "ambiguity_missing_period")
    first = run_query("Как изменилась выручка?", None, [], service)
    assert first[1] == "Как изменилась выручка?"
    assert "Уточнение" in first[4]
    second = run_query("Сравни май и апрель 2025", first[1], first[0], service)
    assert "Исходный вопрос: Как изменилась выручка?" in second[1]
    assert "Сравни май и апрель 2025" in second[1]


def test_empty_manager_query_is_controlled(db_path, tmp_path, monkeypatch):
    service = make_service(db_path, tmp_path, monkeypatch)
    view = run_query("   ", None, [], service)
    assert "Введите вопрос" in view[3]
    assert view[1] is None
    assert view[5] == []
