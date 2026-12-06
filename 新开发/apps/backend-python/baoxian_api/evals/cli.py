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
            print(json.dumps(json_data(registry.specs()), indent=2))
        elif args.command == "run":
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
            print(render_markdown_report(read_meta(args.run_dir), read_cases(args.run_dir)), end="")
        elif args.command == "compare":
            comparison = compare_runs(args.baseline_dir, args.candidate_dir)
            print(json.dumps(json_data(comparison), indent=2))
            if not comparison.comparable:
                print("Evaluation runs are incomparable", file=sys.stderr)
                return 2
            if args.fail_on_regression and comparison.regressions:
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
