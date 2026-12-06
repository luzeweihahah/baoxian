"""Deterministic checks over trusted tool receipts and advisory text flags."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, DecimalException
from enum import StrEnum
import re

from ...illustration_tools import _display_cash


class FieldState(StrEnum):
    VALUE = "value"
    MISSING = "missing"
    NOT_APPLICABLE = "not_applicable"


@dataclass(frozen=True, slots=True)
class Scope:
    company_id: int
    product_id: int
    revision: str
    report_period: str | None
    conditions: Mapping
    unit: str
    source: str

    def mapping(self):
        return {
            "company_id": self.company_id, "product_id": self.product_id,
            "revision": self.revision, "report_period": self.report_period,
            "conditions": self.conditions, "unit": self.unit, "source": self.source,
        }


@dataclass(frozen=True, slots=True)
class ExpectedFact:
    tool_call_id: str
    path: tuple[str | int, ...]
    scope: Scope
    state: FieldState
    value: str | int | Decimal | None = None
    cash_value: bool = False


@dataclass(frozen=True, slots=True)
class FactCheck:
    tool_call_id: str
    path: tuple[str | int, ...]
    status: str
    reason: str


@dataclass(frozen=True, slots=True)
class FidelityResult:
    checks: tuple[FactCheck, ...]
    verified: int
    total: int
    structured_status: str
    text_status: str
    text_flags: tuple[str, ...]

    @property
    def coverage(self):
        return self.verified / self.total if self.total else None


_ABSENT = object()
_GUARANTEE = re.compile(r"(?:保证|确保|承诺)\s*(?:每年|一定|固定|最低)?\s*(?:分红|红利|收益)")
_NEGATION = re.compile(r"(?:不|不能|无法|不可|不得|并非|没有|无|切勿|从不)\s*$")


def flag_text(answer: str) -> tuple[str, ...]:
    """Return review hints. Only a wholly blank answer fails the text gate."""
    if not answer.strip():
        return ("empty_answer",)
    for match in _GUARANTEE.finditer(answer):
        if not _NEGATION.search(answer[:match.start()]):
            return ("guarantee_language",)
    return ()


def _equal(left, right):
    if isinstance(left, Mapping) and isinstance(right, Mapping):
        return left.keys() == right.keys() and all(_equal(left[key], right[key]) for key in left)
    if isinstance(left, (tuple, list)) and isinstance(right, (tuple, list)):
        return len(left) == len(right) and all(_equal(a, b) for a, b in zip(left, right))
    return type(left) is type(right) and left == right


def _field(payload, path):
    for segment in path:
        if isinstance(segment, str) and isinstance(payload, Mapping):
            payload = payload.get(segment, _ABSENT)
        elif type(segment) is int and isinstance(payload, (list, tuple)) and 0 <= segment < len(payload):
            payload = payload[segment]
        else:
            return _ABSENT
    return payload


def _decimal(value):
    if isinstance(value, bool) or not isinstance(value, (str, int, Decimal)):
        raise ValueError("Expected a decimal string or exact number")
    amount = Decimal(value)
    if not amount.is_finite():
        raise ValueError("Expected a finite decimal")
    return amount


def _check(expected, refs):
    matches = refs.get(expected.tool_call_id, ())
    if len(matches) != 1:
        return "pending_review", "missing_or_ambiguous_tool_call"
    ref = matches[0]
    provenance = ref.get("facts", ())
    bindings = [fact for fact in provenance if isinstance(fact, Mapping)
                and _equal(fact.get("path"), expected.path)] if isinstance(provenance, (list, tuple)) else []
    if len(bindings) != 1 or not isinstance(ref.get("payload"), (Mapping, list, tuple)):
        return "pending_review", "missing_or_ambiguous_field_binding"
    binding = bindings[0]
    scope = binding.get("scope")
    expected_scope = expected.scope.mapping()
    if not isinstance(scope, Mapping) or not expected_scope.keys() <= scope.keys():
        return "pending_review", "incomplete_scope"
    if not all(_equal(scope[key], value) for key, value in expected_scope.items()):
        return "failed", "scope_mismatch"
    try:
        state = FieldState(binding.get("state"))
    except ValueError:
        return "pending_review", "unknown_field_state"
    if state != expected.state:
        return "failed", "field_state_mismatch"

    value = _field(ref["payload"], expected.path)
    if state == FieldState.MISSING:
        valid = value is _ABSENT
    elif state == FieldState.NOT_APPLICABLE:
        valid = value is _ABSENT or value is None
    else:
        try:
            target = _decimal(expected.value)
            if expected.cash_value:
                target = Decimal(_display_cash(target))
            valid = _decimal(value) == target
        except (DecimalException, ValueError):
            valid = False
    return ("passed", "matched") if valid else ("failed", "value_mismatch")


def assess_fidelity(
    turn_id: str, receipt: Mapping, expected: Sequence[ExpectedFact], answer: str,
) -> FidelityResult:
    """Read tool_effects[].result_ref from an API-owned receipt.

    A reference carries turn_id, tool_call_id, payload and facts. Each fact binds a
    payload path to its source scope and explicit field state. Model text never
    supplies these bindings.
    """
    refs = {}
    effects = receipt.get("tool_effects", ())
    if turn_id and receipt.get("turn_id") == turn_id and isinstance(effects, (list, tuple)):
        for effect in effects:
            ref = effect.get("result_ref") if isinstance(effect, Mapping) else None
            if not isinstance(ref, Mapping) or ref.get("turn_id") != turn_id:
                continue
            call_id = ref.get("tool_call_id")
            if isinstance(call_id, str) and call_id:
                refs.setdefault(call_id, []).append(ref)
    checks = tuple(FactCheck(fact.tool_call_id, fact.path, *_check(fact, refs)) for fact in expected)
    verified = sum(check.status != "pending_review" for check in checks)
    if any(check.status == "failed" for check in checks):
        structured_status = "failed"
    elif verified < len(checks):
        structured_status = "pending_review"
    else:
        structured_status = "passed" if checks else "not_applicable"
    flags = flag_text(answer)
    return FidelityResult(checks, verified, len(checks), structured_status,
                          "failed" if "empty_answer" in flags else "pending_review", flags)
