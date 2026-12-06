from collections.abc import Mapping
from dataclasses import dataclass, fields, is_dataclass
from enum import StrEnum
from math import isfinite
from pathlib import Path
import re
from types import MappingProxyType


def validate_id(value: str) -> None:
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", value):
        raise ValueError("Evaluation IDs must contain only letters, digits, _, . or -")


def freeze(value):
    """Copy JSON-shaped inputs into immutable containers."""
    if isinstance(value, Mapping):
        if any(not isinstance(key, str) for key in value):
            raise ValueError("Evaluation mapping keys must be strings")
        return MappingProxyType({key: freeze(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(freeze(item) for item in value)
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float) and isfinite(value):
        return value
    raise ValueError("Evaluation data must contain finite JSON values")


def json_data(value):
    if is_dataclass(value):
        return {field.name: json_data(getattr(value, field.name)) for field in fields(value)}
    if isinstance(value, Mapping):
        return {key: json_data(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_data(item) for item in value]
    if isinstance(value, Path):
        return str(value)
    return value


class ResourceMode(StrEnum):
    FROZEN = "frozen"
    READONLY_SNAPSHOT = "readonly_snapshot"
    ISOLATED_WRITE = "isolated_write"


class ModelMode(StrEnum):
    REPLAY = "replay"
    LOOPBACK = "loopback"
    PROVIDER = "provider"


@dataclass(frozen=True, slots=True)
class SideEffectDeclaration:
    reads: tuple[str, ...] = ()
    writes: tuple[str, ...] = ()

    def __post_init__(self):
        for name in ("reads", "writes"):
            object.__setattr__(self, name, tuple(getattr(self, name)))


@dataclass(frozen=True, slots=True)
class EvalSuiteSpec:
    suite_id: str
    allowed_resource_modes: tuple[ResourceMode, ...]
    allowed_model_modes: tuple[ModelMode, ...]
    external_deps: tuple[str, ...] = ()
    side_effects: SideEffectDeclaration = SideEffectDeclaration()
    tags: tuple[str, ...] = ()
    deterministic_status: bool = True

    def __post_init__(self):
        validate_id(self.suite_id)
        for name in ("allowed_resource_modes", "allowed_model_modes", "external_deps", "tags"):
            object.__setattr__(self, name, tuple(getattr(self, name)))
        for tag in self.tags:
            validate_id(tag)


class CaseStatus(StrEnum):
    PASSED = "passed"
    FAILED = "failed"
    INFRA_ERROR = "infra_error"
    SKIPPED = "skipped"
    PENDING_REVIEW = "pending_review"
    BUDGET_EXCEEDED = "budget_exceeded"
    NOT_EXECUTED = "not_executed"


@dataclass(frozen=True, slots=True)
class EvalCase:
    case_id: str
    inputs: object = None
    tags: tuple[str, ...] = ()
    input_files: tuple[Path, ...] = ()

    def __post_init__(self):
        validate_id(self.case_id)
        object.__setattr__(self, "inputs", freeze(self.inputs))
        object.__setattr__(self, "tags", tuple(self.tags))
        object.__setattr__(self, "input_files", tuple(Path(path) for path in self.input_files))
        for tag in self.tags:
            validate_id(tag)


@dataclass(frozen=True, slots=True)
class EvalResult:
    """Case outcome. Explicit deterministic metrics are higher-is-better scores."""

    status: CaseStatus
    message: str = ""
    tokens: int = 0
    cost: float = 0.0
    deterministic_metrics: Mapping[str, float] | None = None
    trace: object = None

    def __post_init__(self):
        object.__setattr__(self, "status", CaseStatus(self.status))
        if not isinstance(self.message, str):
            raise ValueError("Case message must be text")
        if type(self.tokens) is not int or self.tokens < 0 or not isfinite(self.cost) or self.cost < 0:
            raise ValueError("Case usage must be finite and nonnegative")
        metrics = freeze(self.deterministic_metrics or {})
        for key, score in metrics.items():
            validate_id(key)
            if key == "pass_rate":
                raise ValueError("pass_rate is reserved for the runner's paired status metric")
            if not isinstance(score, (int, float)):
                raise ValueError("Deterministic scores must be numeric")
        object.__setattr__(self, "deterministic_metrics", metrics)
        object.__setattr__(self, "trace", freeze(self.trace))


@dataclass(frozen=True, slots=True)
class EvalBudget:
    max_cases: int | None = None
    max_tokens: int | None = None
    max_cost: float | None = None
    max_duration_seconds: float | None = None

    def __post_init__(self):
        for field in fields(self):
            value = getattr(self, field.name)
            if value is None:
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"{field.name} must be numeric")
            if not isfinite(value) or value < 0:
                raise ValueError(f"{field.name} must be finite and nonnegative")
            if field.name in ("max_cases", "max_tokens") and type(value) is not int:
                raise ValueError(f"{field.name} must be an integer")


@dataclass(frozen=True, slots=True)
class EvalRunMeta:
    run_id: str
    git_sha: str | None
    dirty_fingerprint: str
    suite_ids: tuple[str, ...]
    resource_mode: ResourceMode
    model_mode: ModelMode
    input_fingerprint: str
    budget: EvalBudget
    created_at: str
    isolation_fingerprint: str | None = None
    case_ids: tuple[tuple[str, str], ...] = ()

    def __post_init__(self):
        object.__setattr__(self, "suite_ids", tuple(self.suite_ids))
        object.__setattr__(self, "case_ids", tuple(tuple(key) for key in self.case_ids))


@dataclass(frozen=True, slots=True)
class EvalRunSummary:
    total_cases: int
    statuses: Mapping[str, int]
    by_suite: Mapping
    by_tag: Mapping
    tokens: int
    cost: float
    duration_seconds: float

    def __post_init__(self):
        for name in ("statuses", "by_suite", "by_tag"):
            object.__setattr__(self, name, freeze(getattr(self, name)))


@dataclass(frozen=True, slots=True)
class ComparisonReport:
    comparable: bool
    status: str
    reasons: tuple[str, ...] = ()
    regressions: tuple[str, ...] = ()
    fixes: tuple[str, ...] = ()
    excluded_from_pass_rate: tuple[str, ...] = ()
    metrics: Mapping | None = None
    usage: Mapping | None = None
    status_counts: Mapping | None = None

    def __post_init__(self):
        for name in ("reasons", "regressions", "fixes", "excluded_from_pass_rate"):
            object.__setattr__(self, name, tuple(getattr(self, name)))
        for name in ("metrics", "usage", "status_counts"):
            object.__setattr__(self, name, freeze(getattr(self, name) or {}))
