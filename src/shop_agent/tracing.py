from __future__ import annotations

import json
import os
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from .models import utc_now


class SpanHandle:
    def __init__(self):
        self.output: Any = None
        self.usage: tuple[int, int] = (0, 0)


class TraceHandle:
    def __init__(self, tracer: "Tracer", run_id: str):
        self.tracer = tracer
        self.run_id = run_id
        self.trace_id = uuid.uuid4().hex
        self.output: Any = None
        self.events: list[dict[str, Any]] = []

    @contextmanager
    def span(self, name: str, kind: str = "span", input_data: Any = None,
             model: str | None = None) -> Iterator[SpanHandle]:
        handle = SpanHandle()
        event = {"observation_id": "obs_" + uuid.uuid4().hex[:12], "name": name,
                 "type": kind, "input": input_data, "started_at": utc_now()}
        started = time.monotonic()
        try:
            if self.tracer.langfuse_enabled:
                from langfuse import get_client
                client = get_client()
                kwargs = {"as_type": kind, "name": name, "input": input_data}
                if model:
                    kwargs["model"] = model
                with client.start_as_current_observation(**kwargs) as observation:
                    try:
                        yield handle
                        update = {"output": handle.output}
                        if handle.usage != (0, 0):
                            update["usage_details"] = {"input": handle.usage[0], "output": handle.usage[1]}
                        observation.update(**update)
                    except Exception as exc:
                        observation.update(level="ERROR", status_message=str(exc))
                        raise
            else:
                yield handle
        except Exception as exc:
            event["level"] = "ERROR"
            event["error"] = str(exc)
            raise
        finally:
            event.update({"output": handle.output,
                          "duration_ms": round((time.monotonic() - started) * 1000, 3),
                          "input_tokens": handle.usage[0], "output_tokens": handle.usage[1]})
            self.events.append(event)


class Tracer:
    def __init__(self, output_dir: str | Path = "artifacts/traces", enabled: bool | None = None):
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.langfuse_enabled = enabled if enabled is not None else os.getenv("LANGFUSE_ENABLED", "false").lower() == "true"
        if self.langfuse_enabled:
            # Создание клиента здесь даёт быструю ошибку конфигурации, а не потерю трейсов молча.
            from langfuse import get_client
            get_client()

    @contextmanager
    def trace(self, run_id: str, name: str, input_data: Any,
              metadata: dict[str, Any] | None = None) -> Iterator[TraceHandle]:
        handle = TraceHandle(self, run_id)
        metadata = metadata or {}
        started = time.monotonic()
        try:
            if self.langfuse_enabled:
                from langfuse import get_client, propagate_attributes
                client = get_client()
                with client.start_as_current_observation(as_type="agent", name=name, input=input_data) as root:
                    with propagate_attributes(session_id=run_id,
                                              metadata={k: str(v)[:190] for k, v in metadata.items()},
                                              tags=[str(metadata.get("configuration", "agent")),
                                                    str(metadata.get("mode", "unknown"))]):
                        handle.trace_id = client.get_current_trace_id()
                        try:
                            yield handle
                            root.update(output=handle.output)
                        except Exception as exc:
                            root.update(level="ERROR", status_message=str(exc))
                            raise
            else:
                yield handle
        finally:
            if self.langfuse_enabled:
                from langfuse import get_client
                get_client().flush()
            payload = {"run_id": run_id, "trace_id": handle.trace_id, "name": name,
                       "input": input_data, "metadata": metadata, "output": handle.output,
                       "duration_ms": round((time.monotonic() - started) * 1000, 3),
                       "langfuse_enabled": self.langfuse_enabled,
                       "observations": handle.events}
            path = self.output_dir / f"{run_id}.trace.json"
            path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
