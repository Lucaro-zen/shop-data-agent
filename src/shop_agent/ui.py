from __future__ import annotations

import logging
import os
import uuid
from pathlib import Path
from typing import Any

import gradio as gr
from dotenv import load_dotenv

from .database import backend_for, resolve_database
from .runner import RunResult, build_runner
from .scenarios import Scenario, load_scenarios
from .tracing import Tracer

logger = logging.getLogger("shop_agent.ui")

STATUS_LABELS = {
    "success": ("Готово", "success"),
    "needs_clarification": ("Нужно уточнение", "clarification"),
    "partial": ("Частичный результат", "partial"),
    "failed": ("Запрос не выполнен", "failed"),
    "blocked": ("Запрос заблокирован", "failed"),
    "budget_exhausted": ("Достигнут лимит", "failed"),
}
ACTION_LABELS = {
    "clarify": "Уточнение",
    "finish": "Финальный ответ",
    "planner": "Planner",
    "input_guardrail": "Входная проверка",
}
EXAMPLES = [
    "Сколько completed-заказов оформили и сколько единиц товара продали в мае 2025?",
    "Сравни валовую прибыль completed-заказов в мае 2025 с апрелём 2025. Рассчитай значения и процент изменения.",
    "Сравни выручку completed-заказов в мае 2025 с апрелём 2025. Рассчитай значения и процент изменения.",
    "Рассчитай средний чек completed-заказов по регионам за второй квартал 2025 и число заказов.",
    "Покажи долю возвратов по категориям для completed-заказов мая 2025.",
    "Как изменилась выручка?",
]

CSS = """
:root { --shop-ink: #172525; --shop-muted: #637372; --shop-line: #dce7e4; }
body, .gradio-container { background: #f4f7f6 !important; font-family: Inter, "Segoe UI", Arial, sans-serif; }
.gradio-container { max-width: 1440px !important; margin: auto !important; }
.shop-hero { position: relative; overflow: hidden; padding: 30px 34px; margin: 12px 0 22px;
  border-radius: 22px; color: #f5fffb; background: linear-gradient(120deg, #102e2a 0%, #174a41 58%, #226c5a 100%);
  box-shadow: 0 18px 45px rgba(19, 57, 50, .15); }
.shop-hero:after { content: ''; position: absolute; width: 280px; height: 280px; right: -70px; top: -135px;
  border: 50px solid rgba(155, 231, 197, .10); border-radius: 50%; }
.shop-eyebrow { font-size: 12px; font-weight: 700; letter-spacing: .15em; text-transform: uppercase; color: #9be7c5; }
.shop-hero h1 { margin: 8px 0 9px; color: white; font-size: 34px; line-height: 1.12; letter-spacing: -.025em; }
.shop-hero p { max-width: 760px; margin: 0; color: #d5e9e2; font-size: 16px; line-height: 1.55; }
.shop-chips { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 20px; }
.shop-chip { padding: 6px 11px; border: 1px solid rgba(210, 245, 230, .22); border-radius: 999px;
  background: rgba(255,255,255,.07); color: #e8fff5; font-size: 12px; }
.shop-status { display: flex; align-items: center; gap: 10px; min-height: 32px; margin-bottom: 6px; }
.status-pill { display: inline-flex; align-items: center; padding: 7px 12px; border-radius: 999px;
  font-size: 13px; font-weight: 700; }
.status-idle { color: #526360; background: #e8eeec; }
.status-success { color: #126145; background: #d9f3e6; }
.status-clarification { color: #805b0b; background: #fff0c7; }
.status-partial { color: #71500c; background: #f8e8be; }
.status-failed { color: #9b3b36; background: #fde3e0; }
.status-note { color: var(--shop-muted); font-size: 13px; }
.shop-query-panel { border: 1px solid var(--shop-line) !important; border-radius: 18px !important;
  background: #ffffff !important; padding: 16px !important; }
.shop-results-panel { border: 1px solid var(--shop-line) !important; border-radius: 18px !important;
  background: #ffffff !important; padding: 18px 20px !important; min-height: 410px; }
.shop-summary { color: var(--shop-ink); font-size: 16px; line-height: 1.6; }
.shop-clarification { border-left: 4px solid #dfad3c; background: #fff9e9; padding: 12px 15px; border-radius: 8px; }
.shop-tech { margin-top: 16px; border: 1px solid var(--shop-line) !important; border-radius: 16px !important;
  background: #fff !important; }
.shop-footer { color: #6b7977; font-size: 12px; line-height: 1.55; padding: 14px 5px 24px; }
#shop-submit { min-height: 44px; }
@media (max-width: 800px) { .shop-hero { padding: 24px; } .shop-hero h1 { font-size: 27px; } }
"""


def _env_bool(name: str, default: bool = False) -> bool:
    return os.getenv(name, str(default)).strip().lower() in {"1", "true", "yes", "on"}


def _status_html(status: str | None = None, note: str = "") -> str:
    label, css = STATUS_LABELS.get(status or "", ("Ожидание запроса", "idle"))
    safe_note = note.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return (f'<div class="shop-status"><span class="status-pill status-{css}">{label}</span>'
            f'<span class="status-note">{safe_note}</span></div>')


def _bullets(items: list[str]) -> str:
    return "\n".join(f"- {item}" for item in items) if items else "—"


def _file_if_exists(path: str | None) -> str | None:
    return path if path and Path(path).is_file() else None


class ManagerAgent:
    """Изолированный runner на запрос: ResultStore и состояние не смешиваются между менеджерами."""

    def __init__(self, database: str | None = None, mode: str | None = None):
        self.database = resolve_database(database)
        self.backend = backend_for(self.database)
        self.mode = mode or os.getenv("AGENT_MODE", "openai")
        if self.mode not in {"offline", "openai"}:
            raise ValueError("AGENT_MODE должен быть offline или openai")
        self.trace_dir = Path(os.getenv("TRACE_DIR", "artifacts/traces/ui"))
        self.report_dir = Path(os.getenv("REPORT_DIR", "artifacts/reports/ui"))
        self.scenarios_path = Path(os.getenv("SCENARIOS_PATH", "evaluation/scenarios.yaml"))
        self.langfuse_enabled = _env_bool("LANGFUSE_ENABLED")
        self.trace_dir.mkdir(parents=True, exist_ok=True)
        self.report_dir.mkdir(parents=True, exist_ok=True)

    def _scenario(self, query: str) -> Scenario:
        max_steps = int(os.getenv("AGENT_MAX_STEPS", "12"))
        if self.mode == "offline":
            scenario_id = os.getenv("OFFLINE_SCENARIO_ID", "revenue_may_vs_april")
            scenario = next((s for s in load_scenarios(self.scenarios_path) if s.id == scenario_id), None)
            if scenario is None:
                raise ValueError(f"OFFLINE_SCENARIO_ID {scenario_id!r} не найден")
            return scenario.model_copy(update={"query": query, "max_steps": max_steps})
        return Scenario(
            id="gradio_manager", category="main", query=query,
            expected_behavior="success", expected_result="Ответ менеджеру с evidence",
            success_criteria="Контролируемый structured response", max_steps=max_steps,
        )

    def run(self, query: str, pending_query: str | None = None) -> tuple[RunResult, str]:
        query = query.strip()
        if not query:
            raise ValueError("Введите аналитический вопрос")
        effective_query = query if not pending_query else (
            f"Исходный вопрос: {pending_query}\nОтвет пользователя на уточнение: {query}"
        )
        scenario = self._scenario(effective_query)
        run_id = "ui_" + uuid.uuid4().hex[:16]
        tracer = Tracer(self.trace_dir, enabled=self.langfuse_enabled)
        runner = build_runner(
            self.database, self.mode, "agent", scenario, tracer, self.report_dir,
        )
        return runner.run(effective_query, run_id), effective_query


def _success_view(result: RunResult, effective_query: str, history: list[dict[str, str]],
                  display_query: str, backend: str, mode: str) -> list[Any]:
    response = result.response
    state = result.state
    label, _ = STATUS_LABELS.get(response.status, (response.status, "idle"))
    history = history + [
        {"role": "user", "content": display_query},
        {"role": "assistant", "content": response.clarification_question or response.summary},
    ]
    pending = effective_query if response.status == "needs_clarification" else None
    status = _status_html(response.status, f"{state.steps} шаг(ов) · {state.total_tokens} tokens")
    summary = response.summary
    clarification_md = f"### Уточнение\n{response.clarification_question}" if response.clarification_question else ""
    metrics = [[m.name, m.value, m.unit or "—"] for m in response.metrics]
    limitations = _bullets(response.limitations)
    evidence = [[e.evidence_id, "SQL" if e.tool == "query_database" else "Калькулятор",
                 e.summary, e.result_id or "—"] for e in state.evidence]
    timeline = []
    for action in state.actions:
        action_name = action.tool_name or ACTION_LABELS.get(action.action_type, action.action_type)
        timeline.append([
            action.step, action_name, action.status, round(action.duration_ms, 1),
            action.error_code or "—", action.rationale or "—",
        ])
    sql_calls = [a.arguments.get("sql", "") for a in state.actions
                 if a.tool_name == "query_database" and a.arguments.get("sql")]
    sql_text = "\n\n".join(f"-- SQL-вызов {index}\n{sql}" for index, sql in enumerate(sql_calls, 1))
    metadata = (
        f"| Параметр | Значение |\n|---|---|\n"
        f"| Run ID | `{state.run_id}` |\n"
        f"| Trace ID | `{result.trace_id}` |\n"
        f"| Backend | `{backend}` |\n"
        f"| Mode | `{mode}` |\n"
        f"| Steps | {state.steps}/{state.max_steps} |\n"
        f"| Tokens | {state.input_tokens} in / {state.output_tokens} out |"
    )
    raw = {
        "response": response.model_dump(),
        "evidence": [e.model_dump() for e in state.evidence],
        "actions": [a.model_dump() for a in state.actions],
    }
    return [
        history, pending, status, summary, clarification_md, metrics, limitations,
        evidence, timeline, sql_text or "-- SQL не вызывался", metadata,
        _file_if_exists(response.report_path), _file_if_exists(result.trace_path), raw, "",
    ]


def _error_view(message: str, history: list[dict[str, str]], query: str) -> list[Any]:
    history = history + ([{"role": "user", "content": query},
                          {"role": "assistant", "content": message}] if query.strip() else [])
    return [history, None, _status_html("failed", "Выполнение остановлено"), message, "",
            [], "—", [], [], "-- SQL не вызывался", "", None, None, {}, ""]


def run_query(query: str, pending_query: str | None, history: list[dict[str, str]] | None,
              service: ManagerAgent) -> list[Any]:
    history = history or []
    if not query.strip():
        return _error_view("Введите вопрос, например: «Сколько заказов было в мае 2025?».", history, query)
    try:
        result, effective_query = service.run(query, pending_query)
        return _success_view(result, effective_query, history, query, service.backend, service.mode)
    except KeyError as exc:
        if exc.args and exc.args[0] == "OPENAI_API_KEY":
            message = "LLM не настроена: задайте `OPENAI_API_KEY` в `docker/.env` и перезапустите Compose."
        else:
            message = "Не задана обязательная переменная окружения. Проверьте конфигурацию сервиса."
        return _error_view(message, history, query)
    except ValueError as exc:
        return _error_view(f"Проверьте ввод или конфигурацию: {exc}", history, query)
    except Exception:
        # Подробности с DSN/сетевыми ответами остаются только в серверном журнале.
        logger.exception("Manager query failed")
        return _error_view(
            "Сервис не смог завершить запрос. Проверьте доступность LLM и Langfuse, "
            "затем повторите. Технические подробности записаны в журнал контейнера `gradio`.",
            history, query,
        )


def reset_session() -> list[Any]:
    return [[], None, _status_html(), "Задайте вопрос — здесь появится проверяемый ответ.", "",
            [], "—", [], [], "-- SQL не вызывался", "", None, None, {}, ""]


def create_app(service: ManagerAgent | None = None) -> gr.Blocks:
    service = service or ManagerAgent()
    mode_note = ("Offline smoke: сценарный planner, не оценка качества LLM"
                 if service.mode == "offline" else
                 f"OpenAI-compatible LLM · {os.getenv('OPENAI_MODEL', 'модель из env')}")
    hero = f"""
    <section class="shop-hero">
      <div class="shop-eyebrow">Shop Data Agent · analytics workspace</div>
      <h1>Данные магазина — понятным языком</h1>
      <p>Задайте вопрос на русском. Агент уточнит неоднозначность, безопасно получит данные,
         покажет метрики и сохранит проверяемые доказательства.</p>
      <div class="shop-chips">
        <span class="shop-chip">Read-only · {service.backend}</span>
        <span class="shop-chip">Evidence-first</span>
        <span class="shop-chip">{mode_note}</span>
        <span class="shop-chip">Langfuse: {'on' if service.langfuse_enabled else 'off'}</span>
      </div>
    </section>"""
    theme = gr.themes.Base(
        primary_hue=gr.themes.colors.emerald,
        neutral_hue=gr.themes.colors.slate,
    )
    with gr.Blocks(title="Shop Data Agent", css=CSS, theme=theme) as app:
        pending = gr.State(None)
        gr.HTML(hero)
        with gr.Row(equal_height=False):
            with gr.Column(scale=4, min_width=310, elem_classes=["shop-query-panel"]):
                gr.Markdown("### Новый запрос")
                query = gr.Textbox(
                    label="Вопрос к данным", lines=4, max_lines=8,
                    placeholder="Например: сравни выручку мая и апреля 2025…",
                    show_copy_button=True,
                )
                with gr.Row():
                    submit = gr.Button("Получить ответ", variant="primary", elem_id="shop-submit")
                    reset = gr.Button("Новый диалог", variant="secondary")
                gr.Examples(
                    examples=[[item] for item in EXAMPLES], inputs=query,
                    label="Примеры учебных вопросов", examples_per_page=6,
                )
                with gr.Accordion("Как сформулировать запрос", open=False):
                    gr.Markdown(
                        "Укажите **метрику**, **период** и **статус заказов**. «Закупки» могут означать "
                        "заказы покупателей, единицы товаров или закупки у поставщиков — последних в датасете нет. "
                        "Для прибыли используется валовая прибыль с учётом себестоимости позиции."
                    )
                history = gr.Chatbot(label="Диалог", type="messages", height=285, show_copy_button=True)
            with gr.Column(scale=8, min_width=420, elem_classes=["shop-results-panel"]):
                status = gr.HTML(_status_html())
                summary = gr.Markdown("Задайте вопрос — здесь появится проверяемый ответ.",
                                      elem_classes=["shop-summary"])
                clarification = gr.Markdown("")
                metrics = gr.Dataframe(
                    headers=["Метрика", "Значение", "Единица"], value=[],
                    label="Метрики", interactive=False, wrap=True,
                )
                limitations = gr.Markdown("—", label="Ограничения")
        with gr.Accordion("Доказательства и ход выполнения", open=False, elem_classes=["shop-tech"]):
            evidence = gr.Dataframe(
                headers=["Evidence ID", "Инструмент", "Описание", "Result ID"], value=[],
                label="Evidence", interactive=False, wrap=True,
            )
            timeline = gr.Dataframe(
                headers=["Шаг", "Действие", "Статус", "мс", "Ошибка", "Обоснование"], value=[],
                label="Действия агента", interactive=False, wrap=True,
            )
            sql_output = gr.Code(label="Фактически вызванный SQL", language="sql", lines=12,
                                 interactive=False)
            metadata = gr.Markdown("")
            with gr.Row():
                report = gr.File(label="Markdown-отчёт", interactive=False)
                trace = gr.File(label="Локальный trace JSON", interactive=False)
        with gr.Accordion("Structured output (JSON)", open=False, elem_classes=["shop-tech"]):
            raw = gr.JSON(value={})
        gr.HTML(
            '<div class="shop-footer">Учебный синтетический датасет: январь–июнь 2025. '
            'Выручка и валовая прибыль учитывают только completed-заказы. Валовая прибыль — до возвратов, '
            'налогов и операционных расходов. Не используйте ответы как production BI без независимой проверки.</div>'
        )
        outputs = [history, pending, status, summary, clarification, metrics, limitations,
                   evidence, timeline, sql_output, metadata, report, trace, raw, query]
        run_inputs = [query, pending, history]
        run_fn = lambda text, pending_query, messages: run_query(text, pending_query, messages, service)
        submit.click(fn=run_fn, inputs=run_inputs, outputs=outputs)
        query.submit(fn=run_fn, inputs=run_inputs, outputs=outputs)
        reset.click(fn=reset_session, inputs=[], outputs=outputs, queue=False)
    return app


def main() -> None:
    load_dotenv()
    service = ManagerAgent()
    app = create_app(service)
    username = os.getenv("GRADIO_USERNAME", "").strip()
    password = os.getenv("GRADIO_PASSWORD", "")
    if bool(username) != bool(password):
        raise RuntimeError("GRADIO_USERNAME и GRADIO_PASSWORD нужно задавать вместе")
    auth = (username, password) if username else None
    allowed_paths = [str(service.report_dir.resolve()), str(service.trace_dir.resolve())]
    app.queue(default_concurrency_limit=2, max_size=16).launch(
        server_name=os.getenv("GRADIO_SERVER_NAME", "0.0.0.0"),
        server_port=int(os.getenv("GRADIO_SERVER_PORT", "7860")),
        auth=auth, share=False, show_api=False, allowed_paths=allowed_paths,
    )


if __name__ == "__main__":
    main()
