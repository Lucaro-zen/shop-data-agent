from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from dotenv import load_dotenv

from .database import database_healthcheck, init_db, resolve_database
from .evaluator import run_evaluation
from .runner import build_runner
from .scenarios import Scenario, load_scenarios
from .tracing import Tracer

DEFAULT_SCENARIOS = Path("evaluation/scenarios.yaml")


def _scenario(args: argparse.Namespace) -> Scenario:
    if args.scenario_id:
        matches = [s for s in load_scenarios(args.scenarios) if s.id == args.scenario_id]
        if not matches:
            raise SystemExit(f"Сценарий {args.scenario_id!r} не найден")
        scenario = matches[0]
        if args.query:
            scenario = scenario.model_copy(update={"query": args.query})
        return scenario
    if args.mode == "offline":
        raise SystemExit("В offline-режиме укажите --scenario-id: он нужен сценарному planner")
    return Scenario(id="interactive", category="main", query=args.query,
                    expected_behavior="success", expected_result="Пользовательский ответ",
                    success_criteria="Ручная проверка", max_steps=args.max_steps)


def cmd_init_db(args: argparse.Namespace) -> None:
    manifest = init_db(args.db, seed=args.seed, force=args.force)
    print(json.dumps(manifest, ensure_ascii=False, indent=2))


def cmd_check_db(args: argparse.Namespace) -> None:
    result = database_healthcheck(resolve_database(args.db))
    print(json.dumps(result, ensure_ascii=False, indent=2))


def cmd_run(args: argparse.Namespace) -> None:
    scenario = _scenario(args)
    tracer = Tracer(args.trace_dir, enabled=args.langfuse)
    runner = build_runner(resolve_database(args.db), args.mode, args.configuration, scenario, tracer, args.report_dir)
    result = runner.run(scenario.query, args.run_id)
    print(json.dumps({"response": result.response.model_dump(), "steps": result.state.steps,
                      "input_tokens": result.state.input_tokens,
                      "output_tokens": result.state.output_tokens,
                      "trace_id": result.trace_id, "trace_path": result.trace_path},
                     ensure_ascii=False, indent=2))


def cmd_evaluate(args: argparse.Namespace) -> None:
    result = run_evaluation(resolve_database(args.db), args.scenarios, args.output, mode=args.mode,
                            runs=args.runs, configurations=tuple(args.configurations),
                            only=set(args.only) if args.only else None,
                            langfuse_enabled=args.langfuse)
    print(json.dumps(result, ensure_ascii=False, indent=2))


def cmd_trace_examples(args: argparse.Namespace) -> None:
    scenarios = {s.id: s for s in load_scenarios(args.scenarios)}
    selected = [("success", "revenue_may_vs_april"),
                ("clarification", "ambiguity_missing_period"),
                ("failure", "failure_persistent_timeout")]
    index = []
    for label, scenario_id in selected:
        scenario = scenarios[scenario_id]
        run_id = f"example_{label}"
        tracer = Tracer(args.trace_dir, enabled=args.langfuse)
        runner = build_runner(resolve_database(args.db), args.mode, "agent", scenario, tracer, args.report_dir)
        result = runner.run(scenario.query, run_id)
        index.append({"label": label, "scenario_id": scenario_id, "run_id": run_id,
                      "trace_id": result.trace_id, "trace_path": result.trace_path,
                      "status": result.response.status, "mode": args.mode,
                      "langfuse_enabled": args.langfuse})
        print(f"{label}: {result.response.status}, trace_id={result.trace_id}")
    trace_dir = Path(args.trace_dir)
    payload = {"examples": index,
               "note": "Offline examples validate tracing mechanics, not LLM quality." if args.mode == "offline" else ""}
    (trace_dir / "index.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = ["# Примеры трасс", "",
             f"Режим: `{args.mode}`. Langfuse включён: `{args.langfuse}`.",
             "", "| Пример | Сценарий | Статус | Trace ID | Файл |", "|---|---|---|---|---|"]
    for item in index:
        lines.append(f"| {item['label']} | {item['scenario_id']} | {item['status']} | `{item['trace_id']}` | `{item['trace_path']}` |")
    lines += ["", "При запущенном langfuse-lite: `langfuse-lite tree <trace_id>`.",
              "Offline-режим подтверждает механику трассировки, но не качество LLM.", ""]
    (trace_dir / "README.md").write_text("\n".join(lines), encoding="utf-8")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Shop Data Agent")
    parser.add_argument("--db", default=None,
                        help="SQLite path или PostgreSQL DATABASE_URL; по умолчанию из env")
    sub = parser.add_subparsers(dest="command", required=True)

    init = sub.add_parser("init-db")
    init.add_argument("--seed", type=int, default=int(os.getenv("DATASET_SEED", "42")))
    init.add_argument("--force", action="store_true")
    init.set_defaults(func=cmd_init_db)

    check = sub.add_parser("check-db")
    check.set_defaults(func=cmd_check_db)

    def add_run_options(p: argparse.ArgumentParser):
        p.add_argument("--mode", choices=["offline", "openai"], default="offline")
        p.add_argument("--configuration", choices=["agent", "baseline"], default="agent")
        p.add_argument("--scenarios", default=str(DEFAULT_SCENARIOS))
        p.add_argument("--scenario-id")
        p.add_argument("--query")
        p.add_argument("--run-id")
        p.add_argument("--max-steps", type=int, default=12)
        p.add_argument("--trace-dir", default="artifacts/traces")
        p.add_argument("--report-dir", default="artifacts/reports")
        p.add_argument("--langfuse", action="store_true", default=os.getenv("LANGFUSE_ENABLED", "false").lower() == "true")
        p.set_defaults(func=cmd_run)

    run = sub.add_parser("run")
    add_run_options(run)

    evaluate = sub.add_parser("evaluate")
    evaluate.add_argument("--mode", choices=["offline", "openai"], default="offline")
    evaluate.add_argument("--scenarios", default=str(DEFAULT_SCENARIOS))
    evaluate.add_argument("--output", default="reports/smoke")
    evaluate.add_argument("--runs", type=int, default=3)
    evaluate.add_argument("--configurations", nargs="+", choices=["agent", "baseline"], default=["agent", "baseline"])
    evaluate.add_argument("--only", nargs="*")
    evaluate.add_argument("--langfuse", action="store_true", default=os.getenv("LANGFUSE_ENABLED", "false").lower() == "true")
    evaluate.set_defaults(func=cmd_evaluate)

    traces = sub.add_parser("trace-examples")
    traces.add_argument("--mode", choices=["offline", "openai"], default="offline")
    traces.add_argument("--scenarios", default=str(DEFAULT_SCENARIOS))
    traces.add_argument("--trace-dir", default="artifacts/traces")
    traces.add_argument("--report-dir", default="artifacts/reports")
    traces.add_argument("--langfuse", action="store_true", default=os.getenv("LANGFUSE_ENABLED", "false").lower() == "true")
    traces.set_defaults(func=cmd_trace_examples)
    return parser


def main() -> None:
    load_dotenv()
    args = build_parser().parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
