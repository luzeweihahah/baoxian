import argparse
import json
from pathlib import Path
import sys

from .compare import compare_runs
from .isolation import EvalIsolationConfig, redact
from .models import EvalBudget, ModelMode, ResourceMode, json_data
from .report import read_cases, read_meta, render_markdown_report
from .runner import DEFAULT_OUTPUT_DIR, EvalRunner, default_registry


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m baoxian_api.evals")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="List registered evaluation suites")
    run = commands.add_parser("run", help="Execute evaluation cases")
    run.add_argument("--suite", action="append", default=[])
    run.add_argument("--tag", action="append", default=[])
    run.add_argument("--resource-mode", choices=list(ResourceMode), default=ResourceMode.FROZEN)
    run.add_argument("--model-mode", choices=list(ModelMode), default=ModelMode.REPLAY)
    run.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    run.add_argument("--isolation-config", type=Path, help="JSON file with explicit write targets")
    run.add_argument("--provider-config", type=Path, help="JSON file with explicit model settings")
    run.add_argument("--completeness-snapshot", type=Path, help="Frozen company material coverage snapshot")
    run.add_argument("--resume", type=Path, help="Resume a saved run directory with the same selection")
    run.add_argument("--max-cases", type=int)
    run.add_argument("--max-tokens", type=int)
    run.add_argument("--max-cost", type=float)
    run.add_argument("--max-duration-seconds", type=float, help="Cumulative case execution time")
    run.add_argument("--trace", action="store_true", help="Save redacted traces of all executed cases")
    run.add_argument("--trace-sample", type=float, default=0, help="Fraction of cases to sample from 0 to 1")
    run.add_argument("--judge", action="store_true", help="Enable evidence-constrained Judge for --suite l4_agent")
    run.add_argument("--judge-config", type=Path, help="Explicit JSON Judge endpoint, model and pricing config")
    run.add_argument("--l4-budget", type=Path, help="L4 JSON per-case and batch model-call budget")
    run.add_argument("--l4-adapter-config", type=Path, help="Explicit L4 loopback answer adapter config")
    report = commands.add_parser("report", help="Render a saved evaluation run")
    report.add_argument("run_dir", type=Path)
    compare = commands.add_parser("compare", help="Compare two saved evaluation runs")
    compare.add_argument("baseline_dir", type=Path)
    compare.add_argument("candidate_dir", type=Path)
    compare.add_argument("--fail-on-regression", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.command == "list":
            registry = default_registry()
            from .suites.l4_cli import SUITE
            print(json.dumps(json_data(registry.specs() + (SUITE,)), indent=2))
        elif args.command == "run":
            if "l4_agent" in args.suite:
                from .suites import l4_cli

                if set(args.suite) != {"l4_agent"} or args.resume or args.trace or args.trace_sample:
                    raise ValueError("Run l4_agent separately. L4 records each arm and does not accept resume or trace options.")
                if any(value is not None for value in (args.max_tokens, args.max_cost, args.max_duration_seconds)):
                    raise ValueError("Use --l4-budget for L4 token, cost and duration limits")
                isolation = _config(args.isolation_config)
                print(l4_cli.execute(
                    output_dir=args.output_dir, resource_mode=args.resource_mode, model_mode=args.model_mode,
                    isolation=EvalIsolationConfig(**isolation) if isolation is not None else None,
                    provider_config=_config(args.provider_config), adapter_config=_config(args.l4_adapter_config),
                    judge_enabled=args.judge, judge_config=_config(args.judge_config),
                    budget_config=_config(args.l4_budget), tags=args.tag, max_cases=args.max_cases,
                ))
                return 0
            if args.judge or args.judge_config or args.l4_budget or args.l4_adapter_config:
                raise ValueError("Judge and L4 configuration require --suite l4_agent")
            registry = default_registry(completeness_snapshot=args.completeness_snapshot)
            runner = EvalRunner(registry, args.output_dir)
            isolation = _config(args.isolation_config)
            print(runner.run(
                suite_ids=args.suite, tags=args.tag,
                resource_mode=args.resource_mode, model_mode=args.model_mode,
                isolation=EvalIsolationConfig(**isolation) if isolation is not None else None,
                provider_config=_config(args.provider_config),
                resume=args.resume,
                budget=EvalBudget(args.max_cases, args.max_tokens, args.max_cost, args.max_duration_seconds),
                trace=args.trace, trace_sample=args.trace_sample,
            ))
        elif args.command == "report":
            meta = read_meta(args.run_dir)
            if meta["suite_ids"] == ["l4_agent"]:
                from .suites.l4_cli import render_report
                summary = json.loads((args.run_dir / "summary.json").read_text(encoding="utf-8"))
                print(render_report(meta, summary), end="")
            else:
                print(render_markdown_report(meta, read_cases(args.run_dir)), end="")
        elif args.command == "compare":
            if any(read_meta(path)["suite_ids"] == ["l4_agent"]
                   for path in (args.baseline_dir, args.candidate_dir)):
                raise ValueError("L4 arm comparisons are recorded in summary.json for each paired run")
            comparison = compare_runs(args.baseline_dir, args.candidate_dir)
            print(json.dumps(json_data(comparison), indent=2))
            if not comparison.comparable:
                print("Evaluation runs are incomparable", file=sys.stderr)
                return 2
            if args.fail_on_regression and comparison.status == "regression":
                return 1
    except (KeyError, ValueError, OSError, TypeError) as exc:
        print(f"Evaluation error: {redact(str(exc))}", file=sys.stderr)
        return 2
    return 0


def _config(path):
    if path is None:
        return None
    config = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(config, dict):
        raise ValueError("Evaluation configuration must be a JSON object")
    return config
