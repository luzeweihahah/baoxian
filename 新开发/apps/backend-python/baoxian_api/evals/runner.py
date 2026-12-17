from collections.abc import Callable, Iterable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal
from hashlib import file_digest, sha256
import json
from math import isfinite
import os
from pathlib import Path
import subprocess
from time import monotonic
from uuid import uuid4

from .isolation import EvalIsolationConfig, IsolationError, isolation_fingerprint, redact, validate_modes
from .isolation import validate_resume as _validate_resume_selection
from .models import (
    CaseStatus, EvalBudget, EvalCase, EvalResult, EvalRunMeta, EvalSuiteSpec,
    ModelMode, ResourceMode, freeze, json_data,
)
from .report import read_cases, read_meta, render_markdown_report, summarize


DEFAULT_OUTPUT_DIR = Path(__file__).resolve().parents[4] / ".runtime" / "eval-runs"


@dataclass(frozen=True, slots=True)
class EvalContext:
    """Adapters use the stable idempotency key to read back an interrupted write."""

    run_id: str
    suite_id: str
    resource_mode: ResourceMode
    model_mode: ModelMode
    idempotency_key: str
    isolation: EvalIsolationConfig | None = None
    provider_config: Mapping | None = None


@dataclass(frozen=True, slots=True)
class _Suite:
    spec: EvalSuiteSpec
    cases: tuple[EvalCase, ...]
    execute: Callable[[EvalCase, EvalContext], EvalResult]


class _BudgetMeter:
    def __init__(self, limits, completed):
        self.limits = limits
        self.cases = len(completed)
        self.tokens = sum(row["tokens"] for row in completed)
        self.cost = sum((Decimal(str(row["cost"])) for row in completed), Decimal(0))
        self.duration = sum(row["duration_seconds"] for row in completed)

    def _limits_and_usage(self):
        return (
            ("max_cases", self.limits.max_cases, self.cases),
            ("max_tokens", self.limits.max_tokens, self.tokens),
            ("max_cost", Decimal(str(self.limits.max_cost)) if self.limits.max_cost is not None else None,
             self.cost),
            ("max_duration_seconds", self.limits.max_duration_seconds, self.duration),
        )

    def exhausted(self):
        return next((name for name, limit, used in self._limits_and_usage()
                     if limit is not None and used >= limit), None)

    def record(self, result, duration):
        self.cases += 1
        self.tokens += result.tokens
        self.cost += Decimal(str(result.cost))
        self.duration += duration
        return next((name for name, limit, used in self._limits_and_usage()
                     if limit is not None and used > limit), None)


def _json(value):
    return json.dumps(json_data(value), ensure_ascii=False, sort_keys=True, allow_nan=False)


def _write(path, value):
    temporary = path.with_name(f".{uuid4().hex}.tmp")
    try:
        with temporary.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(value)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


@contextmanager
def _run_lock(run_dir):
    # The OS releases the lock on process exit, including interrupted runs.
    with (run_dir / ".run.lock").open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ValueError("Evaluation run is already active") from exc
        yield


def _git_identity():
    def git(*args, cwd=None):
        return subprocess.check_output(["git", *args], cwd=cwd, stderr=subprocess.DEVNULL)

    try:
        root = Path(git("rev-parse", "--show-toplevel", cwd=Path(__file__).parent).decode().strip())
        sha = git("rev-parse", "HEAD", cwd=root).decode().strip()
    except (OSError, subprocess.CalledProcessError):
        return None, sha256(b"").hexdigest()
    scope = (".", ":(exclude)旧实现", ":(exclude)resume-materials")
    digest = sha256(git("diff", "--binary", "--no-ext-diff", "--no-textconv", "HEAD", "--", *scope, cwd=root))
    names = git("ls-files", "--others", "--exclude-standard", "-z", "--", *scope, cwd=root).split(b"\0")
    for name in sorted(filter(None, names)):
        path = root / name.decode()
        digest.update(name + b"\0")
        if path.is_symlink():
            digest.update(sha256(str(path.readlink()).encode()).digest())
        elif path.is_file():
            with path.open("rb") as stream:
                digest.update(file_digest(stream, "sha256").digest())
    return sha, digest.hexdigest()


def validate_resume(meta, *, suite_ids, resource_mode, model_mode, input_fingerprint, isolation):
    _validate_resume_selection(
        meta, suite_ids=suite_ids, resource_mode=resource_mode, model_mode=model_mode,
        input_fingerprint=input_fingerprint, isolation=isolation,
    )
    git_sha, dirty_fingerprint = _git_identity()
    if "git_sha" not in meta or meta["git_sha"] != git_sha:
        raise IsolationError("Resume git_sha differs from the saved run")
    if meta.get("dirty_fingerprint") != dirty_fingerprint:
        raise IsolationError("Resume dirty_fingerprint differs from the saved run")


def _inputs_fingerprint(selected, provider_config):
    manifest = []
    for suite, case in selected:
        files = []
        for path in case.input_files:
            with path.open("rb") as stream:
                files.append((str(path.resolve()), file_digest(stream, "sha256").hexdigest()))
        manifest.append((
            suite.spec.suite_id, case.case_id, case.inputs, sorted(set(case.tags + suite.spec.tags)),
            suite.spec.deterministic_status, files,
        ))
    manifest.sort(key=lambda entry: entry[:2])
    return sha256(_json((manifest, provider_config)).encode()).hexdigest()


class SuiteRegistry:
    def __init__(self):
        self._suites = {}

    def register(
        self, spec: EvalSuiteSpec, cases: Iterable[EvalCase],
        execute: Callable[[EvalCase, EvalContext], EvalResult],
    ):
        if spec.suite_id in self._suites:
            raise ValueError(f"Duplicate suite: {spec.suite_id}")
        cases = tuple(cases)
        if len({case.case_id for case in cases}) != len(cases):
            raise ValueError(f"Duplicate case in suite: {spec.suite_id}")
        self._suites[spec.suite_id] = _Suite(spec, cases, execute)

    def specs(self):
        return tuple(self._suites[key].spec for key in sorted(self._suites))

    def select(self, suite_ids, tags):
        keys = set(suite_ids) - {"all"}
        if unknown := keys - self._suites.keys():
            raise ValueError(f"Unknown suite: {', '.join(sorted(unknown))}")
        selected = []
        tags = set(tags)
        for key in sorted(keys or self._suites.keys()):
            suite = self._suites[key]
            selected.extend(
                (suite, case) for case in suite.cases
                if not tags or tags.intersection(suite.spec.tags + case.tags)
            )
        if not selected:
            raise ValueError("No evaluation cases matched the selection")
        return selected


class EvalRunner:
    def __init__(self, registry: SuiteRegistry, output_dir: Path = DEFAULT_OUTPUT_DIR):
        self.registry = registry
        self.output_dir = Path(output_dir)

    def run(self, *, suite_ids=(), tags=(), resource_mode=ResourceMode.FROZEN,
            model_mode=ModelMode.REPLAY, isolation=None, provider_config=None, resume=None, budget=None,
            trace=False, trace_sample=0.0):
        if not isfinite(trace_sample) or not 0 <= trace_sample <= 1:
            raise ValueError("trace_sample must be a fraction between 0 and 1")
        selected = self.registry.select(suite_ids, tags)
        resource_mode, model_mode = ResourceMode(resource_mode), ModelMode(model_mode)
        provider_config = freeze(provider_config)
        selected_specs = {suite.spec.suite_id: suite.spec for suite, _ in selected}
        isolation = validate_modes(
            selected_specs.values(), resource_mode, model_mode, isolation, provider_config,
        )
        suite_ids = tuple(sorted(selected_specs))
        input_fingerprint = _inputs_fingerprint(selected, provider_config)
        if resume is None:
            git_sha, dirty_fingerprint = _git_identity()
            meta = json_data(EvalRunMeta(
                uuid4().hex, git_sha, dirty_fingerprint, suite_ids, resource_mode, model_mode,
                input_fingerprint, budget or EvalBudget(), datetime.now(UTC).isoformat(),
                isolation_fingerprint(isolation),
                tuple((suite.spec.suite_id, case.case_id) for suite, case in selected),
            ))
            run_dir = self.output_dir / meta["run_id"]
            run_dir.mkdir(parents=True)
        else:
            run_dir = Path(resume)
            meta = read_meta(run_dir)
            _validate_resume_selection(
                meta, suite_ids=suite_ids, resource_mode=resource_mode, model_mode=model_mode,
                input_fingerprint=input_fingerprint, isolation=isolation,
            )
        with _run_lock(run_dir):
            if resume is not None:
                meta = read_meta(run_dir)
                validate_resume(
                    meta, suite_ids=suite_ids, resource_mode=resource_mode, model_mode=model_mode,
                    input_fingerprint=input_fingerprint, isolation=isolation,
                )
            if resume is None:
                _write(run_dir / "meta.json", _json(meta) + "\n")
            elif budget is not None:
                explicit_limits = {name: value for name, value in json_data(budget).items() if value is not None}
                updated = meta["budget"] | explicit_limits
                if updated != meta["budget"]:
                    meta["budget"] = updated
                    _write(run_dir / "meta.json", _json(meta) + "\n")
            self._execute(run_dir, meta, selected, isolation, provider_config, trace, trace_sample)
        return run_dir

    def _execute(self, run_dir, meta, selected, isolation, provider_config, trace, trace_sample):
        (run_dir / "traces").mkdir(exist_ok=True)
        journal_path = run_dir / "cases.jsonl"
        rows = read_cases(run_dir, allow_partial=True) if journal_path.exists() else []
        recorded = {(row["suite_id"], row["case_id"]) for row in rows}
        expected = {(suite.spec.suite_id, case.case_id) for suite, case in selected}
        if len(recorded) != len(rows) or not recorded <= expected:
            raise ValueError("Saved evaluation cases do not match the run manifest")
        rows = [row for row in rows if row["status"] != CaseStatus.NOT_EXECUTED]
        completed = {(row["suite_id"], row["case_id"]) for row in rows}
        meter = _BudgetMeter(EvalBudget(**meta["budget"]), rows)
        exhausted = meter.exhausted()
        _write(journal_path, "".join(_json(row) + "\n" for row in rows))
        with journal_path.open("a", encoding="utf-8", newline="\n") as journal:
            for suite, case in selected:
                suite_id = suite.spec.suite_id
                if (suite_id, case.case_id) in completed:
                    continue
                key = sha256(_json((meta["run_id"], suite_id, case.case_id)).encode()).hexdigest()
                context = EvalContext(
                    meta["run_id"], suite_id, ResourceMode(meta["resource_mode"]),
                    ModelMode(meta["model_mode"]), key, isolation, provider_config,
                )
                duration = 0.0
                if exhausted:
                    result = EvalResult(CaseStatus.NOT_EXECUTED, f"Budget exhausted ({exhausted})")
                else:
                    started = monotonic()
                    try:
                        result = suite.execute(case, context)
                        if not isinstance(result, EvalResult) or result.status == CaseStatus.NOT_EXECUTED:
                            raise ValueError("Suite must return an executed EvalResult")
                    except Exception as exc:
                        result = EvalResult(CaseStatus.INFRA_ERROR, str(exc))
                    duration = monotonic() - started
                    if exceeded := meter.record(result, duration):
                        result = replace(result, status=CaseStatus.BUDGET_EXCEEDED,
                                         message=f"Budget exceeded ({exceeded})", deterministic_metrics=None)
                    exhausted = meter.exhausted()
                    if result.status == CaseStatus.BUDGET_EXCEEDED:
                        exhausted = exhausted or "suite budget"
                row = {
                    "suite_id": suite.spec.suite_id,
                    "case_id": case.case_id,
                    "tags": sorted(set(suite.spec.tags + case.tags)),
                    "status": result.status,
                    "message": redact(result.message),
                    "tokens": result.tokens,
                    "cost": result.cost,
                    "duration_seconds": duration,
                    "deterministic_metrics": result.deterministic_metrics,
                    "deterministic_status": suite.spec.deterministic_status,
                }
                failure = result.status in (CaseStatus.FAILED, CaseStatus.INFRA_ERROR, CaseStatus.BUDGET_EXCEEDED)
                if result.status != CaseStatus.NOT_EXECUTED and (failure or trace or trace_sample):
                    sample_key = sha256(_json((suite_id, case.case_id)).encode()).hexdigest()
                    if failure or trace or int(sample_key[:8], 16) < trace_sample * 2**32:
                        ref = f"traces/{sample_key}.json"
                        _write(run_dir / ref, _json({**row, "trace": redact(result.trace)}) + "\n")
                        row["trace_ref"] = ref
                journal.write(_json(row) + "\n")
                journal.flush()
                rows.append(row)
        _write(run_dir / "summary.json", _json(summarize(rows)) + "\n")
        _write(run_dir / "report.md", render_markdown_report(meta, rows))


def default_registry(*, completeness_snapshot=None):
    from .suites import l1_layout_completeness, l1_ocr, l2_numeric, l3_tools

    registry = SuiteRegistry()
    registry.register(
        EvalSuiteSpec("synthetic_smoke", (ResourceMode.FROZEN,), (ModelMode.REPLAY,), tags=("smoke",)),
        (EvalCase("addition", inputs={"values": [1, 2], "expected": 3}),),
        _synthetic_case,
    )
    l1_ocr.register(registry)
    l1_layout_completeness.register(registry, snapshot=completeness_snapshot)
    l2_numeric.register(registry)
    l3_tools.register(registry)
    return registry


def _synthetic_case(case, context):
    passed = sum(case.inputs["values"]) == case.inputs["expected"]
    return EvalResult(CaseStatus.PASSED if passed else CaseStatus.FAILED)
