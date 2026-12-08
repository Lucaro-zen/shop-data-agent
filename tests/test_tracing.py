import json

import pytest

from shop_agent.tracing import Tracer


def test_local_trace_keeps_failed_tool_event(tmp_path):
    tracer = Tracer(tmp_path, enabled=False)
    with pytest.raises(RuntimeError):
        with tracer.trace("failed_trace", "test", {"x": 1}) as trace:
            with trace.span("query_database", "tool", {"sql": "SELECT 1"}):
                raise RuntimeError("simulated failure")
    payload = json.loads((tmp_path / "failed_trace.trace.json").read_text())
    assert payload["observations"][0]["level"] == "ERROR"
    assert "simulated failure" in payload["observations"][0]["error"]
